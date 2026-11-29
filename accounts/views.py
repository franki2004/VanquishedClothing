from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from .permissions import admin_required, can_delete_review, can_edit_review
from django.contrib.auth import get_user_model
from .models import ActivityLog, Review
from django.utils.dateparse import parse_date
from store.models import Product
from .forms import UserFieldUpdateForm, AddressForm, LoginForm, RegisterForm, ReviewForm
from django.core.paginator import Paginator
from .utils import send_activation_email, can_send_activation
from django.utils.http import urlsafe_base64_decode
from .tokens import account_activation_token
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.http import HttpResponseForbidden
from django.urls import reverse
import logging
from django.db.models import Count, Q
from django.views.decorators.http import require_http_methods
from django_ratelimit.decorators import ratelimit

User = get_user_model()
logger = logging.getLogger(__name__)

ORDER_FILTERS = [
    ("all", "All"),
    ("active", "In progress"),
    ("completed", "Delivered"),
    ("denied", "Declined"),
    ("returns", "Returns"),
]

def ratelimited(request, exception):
    """Shown when a visitor hits a rate limit (RATELIMIT_VIEW in settings.py)."""
    return render(request, "429.html", status=429)


@ratelimit(key="ip", rate="5/h", method="POST", block=True)
def register_view(request):
    if request.method == "POST":
        email = request.POST.get("email", "").strip().lower()

        pending_user = User.objects.filter(
            email__iexact=email,
            is_active=False,
        ).first() if email else None

        if pending_user:
            if can_send_activation(pending_user):
                try:
                    send_activation_email(request, pending_user)
                except Exception:
                    logger.exception("Failed to resend activation email for pending registration.")
            messages.success(
                request,
                "If this account is awaiting activation, an activation email has been sent."
            )
            return redirect("activation_sent")

        form = RegisterForm(request.POST)

        if form.is_valid():
            user = form.save(commit=False)
            user.is_active = False
            user.save()

            request.session["pending_activation_email"] = user.email

            if can_send_activation(user):
                try:
                    send_activation_email(request, user)
                except Exception:
                    logger.exception("Failed to send activation email.")
                    messages.warning(
                        request,
                        "Your account was created, but we couldn't send the "
                        "activation email. Try again using the button below."
                    )

            return redirect("activation_sent")
    else:
        form = RegisterForm()

    return render(request, "accounts/register.html", {"form": form})

@ratelimit(key="ip", rate="5/h", method="POST", block=True)
def resend_activation_view(request):
    if request.method != "POST":
        return redirect("login")

    email = request.session.get("pending_activation_email")
    user = (
        User.objects.filter(email__iexact=email, is_active=False).first()
        if email else None
    )

    if not user:
        return redirect("login")

    if not can_send_activation(user):
        messages.warning(
            request,
            "An activation email was sent a moment ago. "
            "Please wait a minute before requesting another."
        )
        return redirect("activation_sent")

    try:
        send_activation_email(request, user)
        messages.success(request, "A new activation email is on its way.")
    except Exception:
        logger.exception("Failed to send a resent activation email.")
        messages.error(request, "We couldn't send the email right now. Please try again later.")

    return redirect("activation_sent")


def activation_sent_view(request):
    return render(request, "accounts/activation_sent.html", {
        "can_resend": bool(request.session.get("pending_activation_email")),
    })


@ratelimit(key="ip", rate="10/m", method="POST", block=True)
@ratelimit(key=lambda group, request: request.POST.get("email", "").strip().lower(),
           rate="5/10m", method="POST", block=True)
def login_view(request):
    show_resend_activation = False

    if request.method == "POST":
        form = LoginForm(request.POST)

        if form.is_valid():
            login(request, form.cleaned_data["user"])
            return redirect("home")

        errors = form.errors.as_data().get("__all__", [])
        if any(error.code == "account_inactive" for error in errors):
            show_resend_activation = True
            request.session["pending_activation_email"] = (
                form.cleaned_data.get("email", "").strip().lower()
            )
    else:
        form = LoginForm()

    return render(
        request,
        "accounts/login.html",
        {
            "form": form,
            "show_resend_activation": show_resend_activation,
        },
    )


def logout_view(request):
    logout(request)
    return redirect("home")

def activate(request, uidb64, token):
    try:
        uid = urlsafe_base64_decode(uidb64).decode()
        user = User.objects.get(pk=uid)
    except:
        user = None

    if user and account_activation_token.check_token(user, token):
        user.is_active = True
        user.save()

        login(request, user)
        request.session.pop("pending_activation_email", None)
        return redirect("home")

    return redirect("login")


@login_required
def account_dashboard(request):
    user = request.user
    form_errors = {}
    active_field = None
    active_error = None
    address_form = AddressForm()
    address_action = None
    active_address = None

    if request.method == "POST":

        # USER FIELD UPDATE
        field = request.POST.get("field")
        allowed_fields = ["email", "first_name", "last_name", "phone_number"]

        if field in allowed_fields:
            form = UserFieldUpdateForm(request.POST, instance=user, field_name=field)
            if form.is_valid():
                form.save()
                return redirect("account_dashboard")
            else:
                active_field = field
                active_error = form.errors.get(field, ["Invalid value"])[0]

        # ADDRESS LOGIC
        action = request.POST.get("address_action")

        if action == "save":
            address_id = request.POST.get("address_id")
            instance = user.addresses.filter(id=address_id).first() if address_id else None
            form = AddressForm(request.POST, instance=instance)
            if form.is_valid():
                address = form.save(commit=False)
                address.user = user
                address.save()
                return redirect("account_dashboard")

        elif action == "delete":
            address_id = request.POST.get("address_id")
            address = user.addresses.filter(id=address_id).first()
            if address:
                address.delete()
                return redirect("account_dashboard")

    # ORDERS (status filter + pagination)
    order_filter = request.GET.get("status", "all")
    if order_filter not in dict(ORDER_FILTERS):
        order_filter = "all"

    base_orders = user.orders.all()

    agg = base_orders.aggregate(
        n_all=Count("id"),
        n_active=Count("id", filter=Q(status__in=["pending", "accepted"])),
        n_completed=Count("id", filter=Q(status="completed")),
        n_denied=Count("id", filter=Q(status="denied")),
    )
    counts = {
        "all": agg["n_all"],
        "active": agg["n_active"],
        "completed": agg["n_completed"],
        "denied": agg["n_denied"],
        "returns": base_orders.filter(items__return_requested=True).distinct().count(),
    }
    order_tabs = [
        {"key": key, "label": label, "count": counts[key]}
        for key, label in ORDER_FILTERS
    ]

    orders_qs = (
        base_orders
        .prefetch_related("items__variant__product__images")
        .order_by("-created_at")
    )
    if order_filter == "active":
        orders_qs = orders_qs.filter(status__in=["pending", "accepted"])
    elif order_filter in ("completed", "denied"):
        orders_qs = orders_qs.filter(status=order_filter)
    elif order_filter == "returns":
        orders_qs = orders_qs.filter(items__return_requested=True).distinct()

    paginator = Paginator(orders_qs, 10)
    page_number = request.GET.get("page")
    orders_page = paginator.get_page(page_number)

    addresses = user.addresses.all()

    return render(request, "accounts/dashboard.html", {
        "orders": orders_page,
        "form_errors": form_errors,
        "active_field": active_field,
        "active_error": active_error,
        "addresses": addresses,
        "address_form": address_form,
        "address_action": address_action,
        "active_address": active_address,
        "order_tabs": order_tabs,
        "order_filter": order_filter,
    })

@login_required
@require_POST
@ratelimit(key="user", rate="10/h", block=True)
def add_review(request, product_id):
    product = get_object_or_404(Product, id=product_id)
    redirect_url = f"{reverse('product', args=[product.id])}#reviews"

    if not product.user_has_purchased(request.user):
        messages.error(request, "Only customers who have purchased this product can leave a review.")
        return redirect(redirect_url)

    if product.reviews.filter(user=request.user).exists():
        messages.error(request, "You've already reviewed this product.")
        return redirect(redirect_url)

    form = ReviewForm(request.POST)
    if form.is_valid():
        review = form.save(commit=False)
        review.product = product
        review.user = request.user
        review.save()
        messages.success(request, "Thanks! Your review has been posted.")
    else:
        messages.error(request, "Please choose a rating and write a comment.")

    return redirect(redirect_url)


@login_required
@require_POST
@ratelimit(key="user", rate="20/h", block=True)
def edit_review(request, review_id):
    review = get_object_or_404(Review, id=review_id)

    if not can_edit_review(request.user, review):
        return HttpResponseForbidden("You can't edit this review.")

    form = ReviewForm(request.POST, instance=review)
    if form.is_valid():
        form.save()
        messages.success(request, "Your review has been updated.")

    return redirect(f"{reverse('product', args=[review.product_id])}#reviews")


@login_required
@require_POST
def delete_review(request, review_id):
    review = get_object_or_404(Review, id=review_id)

    if not can_delete_review(request.user, review):
        return HttpResponseForbidden("You can't delete this review.")

    product_id = review.product_id
    review.delete()
    messages.success(request, "Review deleted.")
    return redirect(f"{reverse('product', args=[product_id])}#reviews")

@admin_required
def activity_log(request):
    logs = ActivityLog.objects.select_related("user")

    moderator = request.GET.get("user", "")
    action = request.GET.get("action", "")
    model_name = request.GET.get("model", "")
    query = request.GET.get("q", "").strip()
    date_from = parse_date(request.GET.get("from", "") or "")
    date_to = parse_date(request.GET.get("to", "") or "")

    if moderator:
        logs = logs.filter(user_email=moderator)
    if action:
        logs = logs.filter(action=action)
    if model_name:
        logs = logs.filter(model_name=model_name)
    if query:
        logs = logs.filter(Q(object_repr__icontains=query) | Q(object_id=query))
    if date_from:
        logs = logs.filter(created_at__date__gte=date_from)
    if date_to:
        logs = logs.filter(created_at__date__lte=date_to)

    params = request.GET.copy()
    params.pop("page", None)

    page_obj = Paginator(logs, 25).get_page(request.GET.get("page"))
    return render(request, "accounts/activity_log.html", {
        "page_obj": page_obj,
        "logs": page_obj.object_list,
        "moderators": ActivityLog.objects.order_by("user_email").values_list("user_email", flat=True).distinct(),
        "model_names": ActivityLog.objects.order_by("model_name").values_list("model_name", flat=True).distinct(),
        "actions": ActivityLog.ACTION_CHOICES,
        "selected_user": moderator,
        "selected_action": action,
        "selected_model": model_name,
        "query": query,
        "date_from": date_from,
        "date_to": date_to,
        "has_filters": any([moderator, action, model_name, query, date_from, date_to]),
        "page_qs": params.urlencode(),
    })
