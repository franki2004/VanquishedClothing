from django.urls import reverse
from django.views.decorators.http import require_POST
from django.shortcuts import get_object_or_404, render, redirect
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.http import HttpResponse
from django.core.paginator import Paginator
from decimal import Decimal, InvalidOperation
from datetime import timedelta
import stripe
from django.contrib import messages
from .models import CartItem, Cart, Order, OrderItem
from store.models import ProductVariant, ProductVariantReservation
from accounts.forms import AddressForm
from .forms import CustomerForm
from django.conf import settings
from accounts.permissions import moderator_required, is_moderator
from django.contrib.auth import get_user_model
from django.db.models import Q, Count, Sum, Exists, OuterRef
from django.utils.dateparse import parse_date
from .emails import send_order_email, send_return_email
from .promo import PromoError, check_code, cart_pricing, find_code, price_items
from store.models import PromoCode
import logging
from shipping.models import BOXNOW, DeliveryOption, PickupPoint
from shipping.shipments import create_shipment
from django_ratelimit.decorators import ratelimit
import json
from types import SimpleNamespace

User = get_user_model()
logger = logging.getLogger(__name__)
stripe.api_key = settings.STRIPE_SECRET_KEY

RESERVATION_MINUTES = 10


# ---------------------------
# CART HELPERS
# ---------------------------
def get_or_create_cart(request=None, user=None):
    if user:
        cart, _ = Cart.objects.get_or_create(user=user)
        return cart

    if request.user.is_authenticated:
        cart, _ = Cart.objects.get_or_create(user=request.user)
        return cart

    if not request.session.session_key:
        request.session.create()

    cart, _ = Cart.objects.get_or_create(session_key=request.session.session_key)
    return cart

def _owner_q(user, session_key):
    if user:
        return Q(user=user)
    if session_key:
        return Q(session_key=session_key, user__isnull=True)
    return Q(pk__in=[])  

# ---------------------------
# CART
# ---------------------------
def cart_view(request):
    cart = get_or_create_cart(request)
    items = list(cart.items.select_related("variant__product__category"))
    user = request.user if request.user.is_authenticated else None

    pricing, promo_error = cart_pricing(cart, items, user=user)
    if promo_error:
        messages.warning(request, promo_error)

    cheapest = DeliveryOption.objects.filter(is_active=True).order_by("price").first()
    if cheapest:
        pricing.delivery_price = cheapest.price

    discounted = pricing.discounted_subtotal
    return render(request, "orders/cart.html", {
        "cart": cart,
        "items": items,
        "lines": pricing.lines,
        "pricing": pricing,
        "promo": pricing.promo,
        "subtotal": pricing.subtotal,
        "promo_discount": pricing.promo_discount,
        "delivery_fee": pricing.delivery_fee,
        "total": pricing.total,
        "free_delivery_threshold": 100,
        "remaining_for_free_delivery": max(0, 100 - discounted),
        "free_delivery_progress": min(100, int(discounted)),
    })


@require_POST
@ratelimit(key="user_or_ip", rate="10/m", block=True)
def apply_promo(request):
    cart = get_or_create_cart(request)
    items = list(cart.items.select_related("variant__product__category"))
    user = request.user if request.user.is_authenticated else None
    text = request.POST.get("code", "").strip()

    if not items:
        return redirect("cart")

    promo = find_code(text)
    if not promo:
        messages.error(request, f"The code “{text}” doesn't exist." if text else "Please enter a promo code.")
        return redirect("cart")

    try:
        pricing = check_code(promo, items, user=user)
    except PromoError as exc:
        messages.error(request, str(exc))
        return redirect("cart")

    cart.promo_code = promo
    cart.save(update_fields=["promo_code"])
    messages.success(
        request,
        f"Code {promo.code} applied to {pricing.eligible_count} item{'s' if pricing.eligible_count != 1 else ''}: "
        f"you save €{pricing.promo_discount:.2f}.",
    )
    return redirect("cart")


@require_POST
def remove_promo(request):
    cart = get_or_create_cart(request)
    if cart.promo_code_id:
        cart.promo_code = None
        cart.save(update_fields=["promo_code"])
        messages.success(request, "Promo code removed.")
    return redirect("cart")


@require_POST
@ratelimit(key="user_or_ip", rate="60/m", block=True)
def update_cart_item(request, item_id):
    cart = get_or_create_cart(request)

    try:
        item = cart.items.select_related("variant").get(id=item_id)
    except CartItem.DoesNotExist:
        return redirect("cart")

    action = request.POST.get("action")

    if action == "increase":
        item.quantity = min(item.quantity + 1, item.variant.available_quantity())
    elif action == "decrease":
        item.quantity -= 1
    elif action == "remove":
        item.quantity = 0

    if item.quantity <= 0:
        item.delete()
    else:
        item.save()

    return redirect("cart")


# ---------------------------
# CHECKOUT
# ---------------------------
def _delivery_destination(post, option, user, addresses):
    """Work out where the order goes. Returns (address, pickup_point_id, error)."""
    if option.is_address:
        if user:
            address_id = post.get("address_id", "")
            chosen = addresses.filter(id=int(address_id)).first() if address_id.isdigit() else None
            if not chosen:
                return None, "", "Please select a delivery address."
            return chosen, "", None

        street = post.get("street", "").strip()
        city = post.get("city", "").strip()
        postal_code = post.get("postal_code", "").strip()
        country = post.get("country", "").strip()
        if not all([street, city, postal_code, country]):
            return None, "", "Please fill in your full delivery address."
        return SimpleNamespace(id=None, city=city, postal_code=postal_code,
                               address_line=street, country=country), "", None

    point = PickupPoint.objects.filter(
        provider=option.point_provider,
        external_id=post.get("pickup_point_id", "").strip(),
        is_active=True,
    ).first()
    if not point:
        what = "locker" if option.is_locker else "Econt office"
        return None, "", f"Please choose a {what} from the list."
    # BOX NOW names already contain the street, Econt names are just the office name
    line = point.name if point.provider == BOXNOW else ", ".join(filter(None, [point.name, point.address]))
    return SimpleNamespace(id=None, city=point.city, postal_code=point.postal_code,
                           address_line=line[:255], country="Bulgaria"), point.external_id, None


@ratelimit(key="user_or_ip", rate="10/m", method="POST", block=True)
def checkout(request):
    cart = get_or_create_cart(request)
    items = cart.items.select_related("variant__product__category")

    if not items.exists():
        return redirect("cart")

    user = request.user if request.user.is_authenticated else None

    pricing, promo_error = cart_pricing(cart, list(items), user=user)
    if promo_error:
        messages.warning(request, promo_error)

    delivery_options = list(DeliveryOption.objects.filter(is_active=True))
    if not delivery_options:
        logger.error("No active delivery options - checkout is unavailable")
        messages.error(request, "Checkout is temporarily unavailable. Please try again later.")
        return redirect("cart")
    posted_code = request.POST.get("delivery_method", "")
    selected_option = next((o for o in delivery_options if o.code == posted_code), None)
    shown_option = selected_option or delivery_options[0]
    pricing.delivery_price = shown_option.price

    subtotal = pricing.subtotal
    delivery_fee = pricing.delivery_fee
    total = pricing.total

    if not request.session.session_key:
        request.session.create()

    session_key = request.session.session_key
    owner_q = _owner_q(user, session_key)
    
    addresses = user.addresses.all() if user else []
    selected_address = (
        addresses.filter(is_default=True).first() or addresses.first()
        if user else None
    )

    customer_initial = {
        "first_name": getattr(user, "first_name", ""),
        "last_name": getattr(user, "last_name", ""),
        "phone": getattr(user, "phone_number", ""),
        "email": getattr(user, "email", ""),
    } if user else None

    def render_checkout(customer_form, address_form=None, chosen=None):
        shown = shown_option
        point = None
        if shown.point_provider and request.method == "POST":
            point = PickupPoint.objects.filter(
                provider=shown.point_provider,
                external_id=request.POST.get("pickup_point_id", ""),
                is_active=True,
            ).first()
        return render(request, "orders/checkout.html", {
            "delivery_options": [
                {"option": o, "fee": o.fee_for(pricing.discounted_subtotal)} for o in delivery_options
            ],
            "selected_delivery": shown.code,
            "selected_point": point,
            "items": items,
            "lines": pricing.lines,
            "promo": pricing.promo,
            "promo_discount": pricing.promo_discount,
            "discounted_subtotal": pricing.discounted_subtotal,
            "subtotal": subtotal,
            "delivery_fee": delivery_fee,
            "total": total,
            "addresses": addresses,
            "selected_address": chosen or selected_address,
            "customer_form": customer_form,
            "address_form": address_form,
        })

    if request.method == "POST":
        payment_method = request.POST.get("payment_method")
        customer_form = CustomerForm(request.POST)
        chosen_address = None

        if user:
            address_id = request.POST.get("address_id", "")
            chosen_address = addresses.filter(id=int(address_id)).first() if address_id.isdigit() else None
            action = request.POST.get("address_action", "order")

            # --- address modal actions ---
            if action == "save":
                address_form = AddressForm(request.POST, instance=chosen_address)
                if address_form.is_valid():
                    addr = address_form.save(commit=False)
                    addr.user = user
                    try:
                        addr.save()
                    except ValueError as exc:  # e.g. max 5 addresses
                        messages.error(request, str(exc))
                        return render_checkout(CustomerForm(initial=customer_initial))
                    return redirect("checkout")
                messages.error(request, "Please check the address details and try again.")
                return render_checkout(CustomerForm(initial=customer_initial), address_form)

            if action == "delete":
                if chosen_address:
                    chosen_address.delete()
                return redirect("checkout")

        # --- placing the order ---
        if not customer_form.is_valid():
            messages.error(request, "Please fix the errors in your contact details.")
            return render_checkout(customer_form, chosen=chosen_address)

        option = selected_option
        if not option:
            messages.error(request, "Please choose how you'd like to receive your order.")
            return render_checkout(customer_form, chosen=chosen_address)

        addr_info, pickup_point_id, error = _delivery_destination(request.POST, option, user, addresses)
        if error:
            messages.error(request, error)
            return render_checkout(customer_form, chosen=chosen_address)

        if payment_method not in ("card", "cod"):
            messages.error(request, "Please choose a payment method.")
            return render_checkout(customer_form, chosen=chosen_address)

        if payment_method == "cod" and not option.allows_cod:
            messages.error(request, "Cash on delivery isn't available for lockers. Please pay by card.")
            return render_checkout(customer_form, chosen=chosen_address)

        delivery_fields = {
            "delivery_method": option.code,
            "delivery_method_name": option.name,
            "pickup_point_id": pickup_point_id,
        }

        first_name = customer_form.cleaned_data["first_name"]
        last_name = customer_form.cleaned_data["last_name"]
        phone = customer_form.cleaned_data["phone"]
        email = customer_form.cleaned_data["email"]
        full_name = f"{first_name} {last_name}"

        # the code may have expired / been used up since the bag page
        if cart.promo_code_id:
            pricing, promo_error = cart_pricing(cart, list(items), user=user, email=email)
            if promo_error:
                messages.error(request, promo_error + " Please check your new total.")
                return redirect("checkout")
        promo = pricing.promo
        pricing.delivery_price = option.price
        delivery_fee = pricing.delivery_fee

        cod_fee = pricing.cod_fee() if payment_method == "cod" else Decimal("0.00")
        total_with_fees = (pricing.discounted_subtotal + delivery_fee + cod_fee).quantize(Decimal("0.01"))
        promo_fields = {
            "promo_code": promo,
            "promo_code_text": promo.code if promo else "",
            "promo_percent": promo.percent if promo else 0,
            "promo_discount": pricing.promo_discount,
        }



        # ---------------------------
        # CARD (STRIPE)
        # ---------------------------
        if payment_method == "card":
            with transaction.atomic():
                # drop this customer's old holds so retries don't block themselves
                ProductVariantReservation.objects.filter(owner_q).delete()

                locked_items = list(items.select_for_update())
                for item in locked_items:
                    if item.variant.available_quantity() < item.quantity:
                        return redirect("cart")

                for item in locked_items:
                    ProductVariantReservation.objects.create(
                        variant=item.variant,
                        user=user,
                        session_key=session_key if not user else None,
                        quantity=item.quantity,
                        reserved_until=timezone.now() + timedelta(minutes=RESERVATION_MINUTES),
                    )

            line_items = [
                {
                    "price_data": {
                        "currency": "eur",
                        "product_data": {
                            "name": f"{line.item.variant.product.name} - {line.item.variant.size}"
                            + (f" ({promo.code} -{promo.percent}%)" if line.promo_applied else ""),
                        },
                        "unit_amount": int(line.final_unit_price * 100),
                    },
                    "quantity": line.item.quantity,
                } for line in pricing.lines
            ]

            if delivery_fee > 0:
                line_items.append({
                    "price_data": {
                        "currency": "eur",
                        "product_data": {"name": f"Delivery - {option.name}"},
                        "unit_amount": int(delivery_fee * 100),
                    },
                    "quantity": 1,
                })

            metadata = {
                "cart_id": str(cart.id),
                "user_id": str(user.id) if user else "",
                "session_key": session_key if not user else "",
                "first_name": first_name,
                "last_name": last_name,
                "phone": phone,
                "email": email,
                "city": addr_info.city,
                "postal_code": addr_info.postal_code,
                "street": addr_info.address_line,
                "country": addr_info.country,
                "delivery_fee": str(delivery_fee),
                **delivery_fields,
                "promo_code_id": str(promo.id) if promo else "",
                "promo_code": promo.code if promo else "",
            }

            try:
                session = stripe.checkout.Session.create(
                    payment_method_types=["card"],
                    line_items=line_items,
                    mode="payment",
                    success_url=request.build_absolute_uri(reverse("checkout_success_page"))
                    + "?session_id={CHECKOUT_SESSION_ID}",
                    cancel_url=request.build_absolute_uri(reverse("checkout")),
                    metadata=metadata,
                    customer_email=email
                )
            except Exception:
                logger.exception("Stripe session creation failed for cart %s", cart.id)
                ProductVariantReservation.objects.filter(owner_q).delete()
                messages.error(
                    request,
                    "We couldn't start the card payment. Please try again or choose cash on delivery.",
                )
                return render_checkout(customer_form, chosen=chosen_address)

            return redirect(session.url)

        # ---------------------------
        # COD
        # ---------------------------
        with transaction.atomic():
            ProductVariantReservation.objects.filter(owner_q).delete()

            locked_items = list(items.select_for_update())

            for item in locked_items:
                if item.variant.available_quantity() < item.quantity:
                    return redirect("cart")

            if promo:
                # lock the code so two orders can't both take the last use
                promo = PromoCode.objects.select_for_update().get(pk=promo.pk)
                try:
                    check_code(promo, locked_items, user=user, email=email)
                except PromoError as exc:
                    cart.promo_code = None
                    cart.save(update_fields=["promo_code"])
                    messages.error(request, f"Promo code {promo.code} was removed: {exc} Please check your new total.")
                    return redirect("checkout")

            order = Order.objects.create(
                user=user,
                full_name=full_name,
                phone=phone,
                email=email,
                city=addr_info.city,
                postal_code=addr_info.postal_code,
                street=addr_info.address_line,
                country=addr_info.country,
                subtotal=pricing.subtotal,
                delivery_fee=delivery_fee,
                cod_fee=cod_fee,
                total=total_with_fees,
                payment_method="cod",
                status="pending",
                **delivery_fields,
                **promo_fields,
            )

            for line in pricing.lines:
                OrderItem.objects.create(
                    order=order,
                    variant=line.item.variant,
                    quantity=line.item.quantity,
                    price_snapshot=line.final_unit_price,
                    promo_discount=line.promo_discount,
                )

            cart.items.all().delete()
            cart.promo_code = None
            cart.save(update_fields=["promo_code"])
            transaction.on_commit(lambda: send_order_email(order))

        request.session["last_order_id"] = order.id
        return redirect("checkout_success_page")

    # ---------------------------
    # GET
    # ---------------------------
    ProductVariantReservation.objects.filter(owner_q).delete()
    return render_checkout(
        CustomerForm(initial=customer_initial),
        AddressForm() if user else None,
    )

# ---------------------------
# STRIPE WEBHOOK
# ---------------------------
def _fulfil_card_order(session):
    """Create the order for a paid Stripe Checkout session."""
    session_id = session["id"]
    metadata = session.get("metadata") or {}

    # already processed (Stripe retries deliveries)
    if Order.objects.filter(stripe_session_id=session_id).exists():
        return

    cart_id = str(metadata.get("cart_id") or "")
    cart = Cart.objects.filter(id=int(cart_id)).first() if cart_id.isdigit() else None
    if not cart:
        logger.error("Stripe session %s PAID but cart %r was not found - needs manual review",
                     session_id, cart_id)
        return

    user_id = metadata.get("user_id")
    user = User.objects.filter(id=user_id).first() if user_id else None
    session_key = metadata.get("session_key") or None

    try:
        delivery_fee = Decimal(metadata.get("delivery_fee") or "0.00")
    except InvalidOperation:
        delivery_fee = Decimal("0.00")

    amount_total = (Decimal(session.get("amount_total") or 0) / 100).quantize(Decimal("0.01"))

    with transaction.atomic():
        items = list(cart.items.select_related("variant__product").select_for_update())
        if not items:
            logger.error("Stripe session %s PAID but cart %s is empty - needs manual review",
                         session_id, cart.id)
            return

        # already checked when the payment started - don't re-check, the customer paid this price
        promo_id = str(metadata.get("promo_code_id") or "")
        promo = PromoCode.objects.filter(id=int(promo_id)).first() if promo_id.isdigit() else None
        if promo_id and not promo:
            logger.error("Stripe session %s used promo code %s which no longer exists",
                         session_id, metadata.get("promo_code"))
        pricing = price_items(items, promo)
        promo = pricing.promo

        # The customer already paid. If real stock is short, don't touch stock;
        # create the order as "pending" so an admin can review/refund it.
        short = [i for i in items if i.variant.stock < i.quantity]
        if short:
            status = "pending"
            comment = (
                "PAID BY CARD - stock problem: "
                + ", ".join(str(i.variant) for i in short)
                + f". Check/refund in Stripe ({session_id})."
            )
            logger.error("Stripe session %s paid but stock is short: %s", session_id, comment)
        else:
            status = "accepted"
            comment = ""
            for item in items:
                variant = item.variant
                variant.stock -= item.quantity
                variant.save(update_fields=["stock"])

        # .get(key, "") because Stripe drops empty metadata values
        order = Order.objects.create(
            user=user,
            full_name=f"{metadata.get('first_name', '')} {metadata.get('last_name', '')}".strip(),
            phone=metadata.get("phone", ""),
            email=metadata.get("email", ""),
            street=metadata.get("street", ""),
            city=metadata.get("city", ""),
            postal_code=metadata.get("postal_code", ""),
            country=metadata.get("country", ""),
            delivery_method=metadata.get("delivery_method", ""),
            delivery_method_name=metadata.get("delivery_method_name", ""),
            pickup_point_id=metadata.get("pickup_point_id", ""),
            subtotal=pricing.subtotal,
            delivery_fee=delivery_fee,
            total=amount_total,
            payment_method="card",
            status=status,
            comment=comment,
            stripe_session_id=session_id,
            promo_code=promo,
            promo_code_text=promo.code if promo else (metadata.get("promo_code") or ""),
            promo_percent=promo.percent if promo else 0,
            promo_discount=pricing.promo_discount,
        )

        for line in pricing.lines:
            OrderItem.objects.create(
                order=order,
                variant=line.item.variant,
                quantity=line.item.quantity,
                price_snapshot=line.final_unit_price,
                promo_discount=line.promo_discount,
            )

        ProductVariantReservation.objects.filter(_owner_q(user, session_key)).delete()
        cart.items.all().delete()
        cart.promo_code = None
        cart.save(update_fields=["promo_code"])
        transaction.on_commit(lambda: send_order_email(order))
        if status == "accepted":
            transaction.on_commit(lambda: _create_shipment_quietly(order))


def _create_shipment_quietly(order):
    # Runs inside the Stripe webhook: never let a courier problem fail it.
    # A failed shipment is saved on the order and retried by the hourly job.
    try:
        create_shipment(order)
    except Exception:
        logger.exception("Creating the shipment for order %s crashed", order.pk)


@csrf_exempt
@require_POST
def stripe_webhook(request):
    if not settings.STRIPE_WEBHOOK_SECRET:
        logger.error("STRIPE_WEBHOOK_SECRET is not set")
        return HttpResponse(status=500)

    payload = request.body
    sig_header = request.META.get("HTTP_STRIPE_SIGNATURE")
    if not sig_header:
        logger.warning("Stripe webhook called without a signature header")
        return HttpResponse(status=400)

    try:
        stripe.Webhook.construct_event(payload, sig_header, settings.STRIPE_WEBHOOK_SECRET)
        event = json.loads(payload)
    except Exception as exc:
        logger.warning("Stripe webhook rejected (signature/payload): %s", exc)
        return HttpResponse(status=400)

    if event.get("type") == "checkout.session.expired":
        meta = event["data"]["object"].get("metadata") or {}
        uid = meta.get("user_id")
        user = User.objects.filter(id=uid).first() if uid else None
        ProductVariantReservation.objects.filter(
            _owner_q(user, meta.get("session_key") or None)
        ).delete()
        return HttpResponse(status=200)

    if event.get("type") != "checkout.session.completed":
        return HttpResponse(status=200)

    session = event["data"]["object"]
    session_id = session.get("id")

    if session.get("payment_status") != "paid":
        logger.warning("Stripe session %s completed but payment_status=%s",
                       session_id, session.get("payment_status"))
        return HttpResponse(status=200)

    try:
        _fulfil_card_order(session)
    except Exception:
        # a concurrent duplicate delivery already created it
        if Order.objects.filter(stripe_session_id=session_id).exists():
            return HttpResponse(status=200)
        logger.exception("Failed to create order for Stripe session %s", session_id)
        return HttpResponse(status=500)

    return HttpResponse(status=200)

def checkout_success_page(request):
    order = None
    waiting_for_payment = False

    session_id = request.GET.get("session_id", "")
    if session_id:
        # card payment: the webhook may not have created the order yet
        order = Order.objects.filter(stripe_session_id=session_id).first()
        waiting_for_payment = order is None
    else:
        # cash on delivery: order id was stored in the session at checkout
        order_id = request.session.get("last_order_id")
        if order_id:
            order = Order.objects.filter(id=order_id).first()

    items = (
        order.items.select_related("variant__product").prefetch_related("variant__product__images")
        if order else []
    )

    return render(request, "orders/checkout_success.html", {
        "order": order,
        "items": items,
        "waiting_for_payment": waiting_for_payment,
    })

# ---------------------------
# RETURNS (customer)
# ---------------------------
@login_required
@require_POST
@ratelimit(key="user", rate="10/h", block=True)
def request_return(request, order_id):
    order = get_object_or_404(Order, id=order_id, user=request.user)
    back = f"{reverse('account_dashboard')}#orders"

    if not order.can_request_return:
        messages.error(request, "The return window for this order has closed or the order isn't delivered yet.")
        return redirect(back)

    item_ids = [i for i in request.POST.getlist("item_ids") if i.isdigit()]
    reason = request.POST.get("reason", "").strip()

    if not item_ids:
        messages.error(request, "Select at least one item to return.")
        return redirect(back)
    if len(reason) < 5:
        messages.error(request, "Please tell us why you're returning the item(s).")
        return redirect(back)

    with transaction.atomic():
        items = list(
            order.items.select_for_update()
            .select_related("variant__product")
            .filter(id__in=item_ids, return_requested=False)
        )
        if not items:
            messages.error(request, "Those items were already returned or can't be returned.")
            return redirect(back)

        now = timezone.now()
        for item in items:
            item.return_requested = True
            item.return_status = "requested"
            item.return_reason = reason
            item.return_requested_at = now
            item.save(update_fields=[
                "return_requested", "return_status", "return_reason", "return_requested_at",
            ])

    send_return_email(order, items, "requested")
    messages.success(request, "Your return request was sent. We'll email you soon.")
    return redirect(back)

ORDER_TABS = [
    ("all", "All"),
    ("pending", "Pending"),
    ("accepted", "Accepted"),
    ("completed", "Delivered"),
    ("denied", "Denied"),
    ("returns", "Returns"),
]

ORDER_SORTS = {
    "newest": "-created_at",
    "oldest": "created_at",
    "total_desc": "-total",
    "total_asc": "total",
}


@moderator_required
def admin_orders(request):
    status_filter = request.GET.get("status", "all")
    if status_filter not in dict(ORDER_TABS):
        status_filter = "all"

    query = request.GET.get("q", "").strip()
    payment = request.GET.get("payment", "")
    sort = request.GET.get("sort", "newest")
    if sort not in ORDER_SORTS:
        sort = "newest"
    date_from = parse_date(request.GET.get("from") or "")
    date_to = parse_date(request.GET.get("to") or "")

    returns_exists = Exists(
        OrderItem.objects.filter(order=OuterRef("pk"), return_requested=True)
    )
    pending_returns_exists = Exists(
        OrderItem.objects.filter(order=OuterRef("pk"), return_status="requested")
    )

    orders = Order.objects.annotate(
        item_count=Sum("items__quantity"),
        has_return=returns_exists,
        has_pending_return=pending_returns_exists,
    )

    # --- filters ---
    if status_filter == "returns":
        orders = orders.filter(has_return=True)
    elif status_filter != "all":
        orders = orders.filter(status=status_filter)

    if payment in ("card", "cod"):
        orders = orders.filter(payment_method=payment)

    if date_from:
        orders = orders.filter(created_at__date__gte=date_from)
    if date_to:
        orders = orders.filter(created_at__date__lte=date_to)

    if query:
        cond = (
            Q(full_name__icontains=query)
            | Q(email__icontains=query)
            | Q(phone__icontains=query)
            | Q(Exists(OrderItem.objects.filter(
                order=OuterRef("pk"),
                variant__product__name__icontains=query,
            )))
        )
        order_no = query.lstrip("#")
        if order_no.isdigit():
            cond |= Q(id=int(order_no))
        orders = orders.filter(cond)

    orders = orders.order_by(ORDER_SORTS[sort])

    # --- tab counts ---
    status_counts = {
        row["status"]: row["c"]
        for row in Order.objects.order_by().values("status").annotate(c=Count("id"))
    }
    tab_counts = {
        "all": sum(status_counts.values()),
        "returns": Order.objects.filter(returns_exists).count(),
    }
    tabs = [
        {"key": key, "label": label,
         "count": tab_counts.get(key, status_counts.get(key, 0))}
        for key, label in ORDER_TABS
    ]

    # --- querystrings for links ---
    params = request.GET.copy()
    params.pop("page", None)
    page_qs = params.urlencode()      # keeps status, for pagination
    params.pop("status", None)
    base_qs = params.urlencode()      # without status, for the tabs

    paginator = Paginator(orders, 20)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(request, "orders/admin_orders.html", {
        "orders": page_obj,
        "page_obj": page_obj,
        "tabs": tabs,
        "status_filter": status_filter,
        "query": query,
        "payment": payment,
        "sort": sort,
        "date_from": date_from,
        "date_to": date_to,
        "page_qs": page_qs,
        "base_qs": base_qs,
        "pending_returns_count": OrderItem.objects.filter(return_status="requested").count(),
        "has_filters": bool(query or payment or date_from or date_to),
    })


@moderator_required
def admin_order_detail(request, order_id):
    order = get_object_or_404(
        Order.objects.select_related("user").prefetch_related(
            "items__variant__product__images"
        ),
        id=order_id,
    )
    detail_url = reverse("admin_order_detail", args=[order.id])

    if request.method == "POST":
        action = request.POST.get("action")

        # --- mark as delivered (starts the return window) ---
        if action == "complete":
            if order.status == "accepted":
                order.status = "completed"
                order.delivered_at = timezone.now()
                order.save(update_fields=["status", "delivered_at"])
                messages.success(request, "Order marked as delivered.")
            return redirect(detail_url)

        # --- create the courier shipment again after an error ---
        if action == "create_shipment":
            error = create_shipment(order)
            order.refresh_from_db()
            if error:
                messages.error(request, f"Econt shipment couldn't be created: {error}")
            elif order.shipment_number:
                messages.success(request, f"Econt shipment {order.shipment_number} created.")
            return redirect(detail_url)

        # --- return decisions ---
        if action in ("approve_return", "reject_return"):
            item = get_object_or_404(
                OrderItem.objects.select_related("variant__product"),
                id=request.POST.get("item_id"),
                order=order,
                return_status="requested",
            )
            if action == "approve_return":
                item.return_status = "approved"
            else:
                item.return_status = "rejected"
                item.return_admin_comment = request.POST.get("comment", "").strip()
            item.save(update_fields=["return_status", "return_admin_comment"])
            send_return_email(order, [item], item.return_status)
            messages.success(request, f"Return for {item.variant} {item.return_status}.")
            return redirect(detail_url)

        # --- accept / deny a pending order ---
        if order.status != "pending":
            return redirect(detail_url)

        if action == "accept":
            with transaction.atomic():
                items = list(order.items.select_related("variant"))
                variants = {
                    v.id: v
                    for v in ProductVariant.objects.select_for_update().filter(
                        id__in=[i.variant_id for i in items]
                    )
                }

                short = [
                    variants[i.variant_id] for i in items
                    if variants[i.variant_id].available_quantity() < i.quantity
                ]
                if short:
                    messages.error(
                        request,
                        "Not enough stock for: " + ", ".join(str(v) for v in short),
                    )
                    return redirect(detail_url)

                for item in items:
                    variant = variants[item.variant_id]
                    variant.stock -= item.quantity
                    variant.save(update_fields=["stock"])

                order.status = "accepted"
                order.save(update_fields=["status"])
                transaction.on_commit(lambda: send_order_email(order))

            error = create_shipment(order)
            order.refresh_from_db()
            if error:
                messages.warning(
                    request,
                    f"Order accepted, but the Econt shipment couldn't be created: {error} "
                    "Fix the problem and press \"Create Econt shipment\".",
                )
            elif order.shipment_number:
                messages.success(request, f"Order accepted. Econt shipment {order.shipment_number} created.")
            else:
                messages.success(request, "Order accepted.")

        elif action == "deny":
            order.status = "denied"
            order.comment = request.POST.get("comment", "").strip()
            order.save(update_fields=["status", "comment"])
            send_order_email(order)
            messages.success(request, "Order declined.")

        return redirect(detail_url)

    return render(request, "orders/admin_order_detail.html", {
        "order": order,
        "items": order.items.all(),
    })
