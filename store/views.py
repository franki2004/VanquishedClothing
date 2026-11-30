from django.shortcuts import render, get_object_or_404, redirect
from .models import Category, Color, Product, ProductImage, ProductVariant, Tag
from django.views.decorators.http import require_POST
from django.http import JsonResponse
from django.db.models import (
    Q,
    Case,
    When,
    Value,
    IntegerField,
    Exists,
    OuterRef,
    F,
    Count
)
from accounts.permissions import moderator_required, is_moderator
from accounts.activity import log_bulk_update
from django.db import transaction 
from orders.forms import AddToCartForm
from orders.views import get_or_create_cart
from orders.models import CartItem, OrderItem
from django.core.paginator import Paginator
from django.db.models import Prefetch
from urllib.parse import urlencode
from django.utils import timezone
import json
from django_ratelimit.decorators import ratelimit
from django.urls import reverse
from django.contrib import messages
from django.views.decorators.http import require_GET
from .forms import DiscountForm, PromoCodeForm
from .models import PromoCode

SIZES = ["XS", "S", "M", "L", "XL", "2XL"]
def active_discount_q():
    """Products whose discount is running right now."""
    now = timezone.now()
    return (
        Q(discount_percent__gt=0)
        & (Q(discount_start__isnull=True) | Q(discount_start__lte=now))
        & (Q(discount_end__isnull=True) | Q(discount_end__gte=now))
    )


def listing_context(request, page_obj):
    """Shared extras for collection.html (collection + search views)."""
    params = request.GET.copy()
    params.pop("page", None)

    def remove(key, value=None):
        p = params.copy()
        if value is None:
            p.pop(key, None)
        else:
            p.setlist(key, [v for v in p.getlist(key) if v != value])
        qs = p.urlencode()
        return f"{request.path}?{qs}" if qs else request.path

    chips = []
    if params.get("min_price"):
        chips.append({"label": f"From €{params['min_price']}", "url": remove("min_price")})
    if params.get("max_price"):
        chips.append({"label": f"Up to €{params['max_price']}", "url": remove("max_price")})
    for size in params.getlist("size"):
        chips.append({"label": f"Size {size}", "url": remove("size", size)})
    selected_colors = params.getlist("color")
    if selected_colors:
        color_names = dict(
            Color.objects.filter(slug__in=selected_colors).values_list("slug", "name")
        )
        for slug in selected_colors:
            chips.append({"label": color_names.get(slug, slug.title()), "url": remove("color", slug)})
    if params.get("limited") == "true":
        chips.append({"label": "Limited only", "url": remove("limited")})
    if params.get("discount"):
        chips.append({"label": f"{params['discount']}%+ off", "url": remove("discount")})

    keep = {k: params[k] for k in ("q", "sort") if params.get(k)}
    clear_url = request.path + (f"?{urlencode(keep)}" if keep else "")

    hidden_params = [
        (key, value)
        for key in params
        if key != "sort"
        for value in params.getlist(key)
    ]

    return {
        "querystring": params.urlencode(),
        "hidden_params": hidden_params,
        "active_filters": chips,
        "clear_url": clear_url,
        # only colors that live products actually have; Black/White first via Color.order
        "color_options": Color.objects.filter(products__status="active").distinct(),
        "selected_colors": selected_colors,
    }
def apply_filters(request, products):
    min_price = request.GET.get("min_price")
    max_price = request.GET.get("max_price")

    if min_price:
        products = products.filter(price__gte=min_price)
    if max_price:
        products = products.filter(price__lte=max_price)

    sizes = request.GET.getlist("size")
    if sizes:
        products = products.filter(
            variants__size__in=sizes,
            variants__stock__gt=0
        ).distinct()

    selected_sizes = sizes

    colors = request.GET.getlist("color")
    if colors:
        products = products.filter(colors__slug__in=colors).distinct()

    limited = request.GET.get("limited")
    if limited == "true":
        products = products.filter(is_limited=True)

    discount = request.GET.get("discount")
    if discount and discount.isdigit():
        products = products.filter(active_discount_q(), discount_percent__gte=int(discount))

    sort = request.GET.get("sort")
    if sort == "price_asc":
        products = products.order_by("price")
    elif sort == "price_desc":
        products = products.order_by("-price")
    elif sort == "az":
        products = products.order_by("name")
    elif sort == "za":
        products = products.order_by("-name")
    elif sort == "newest":
        products = products.order_by("-created_at")
    elif sort == "oldest":
        products = products.order_by("created_at")

    return products, selected_sizes


def home(request):
    base = Product.objects.filter(status="active").prefetch_related("images", "variants")

    new_arrivals = list(base.order_by("-created_at")[:8])
    sale_items = list(base.filter(active_discount_q()).order_by("-discount_percent")[:4])

    return render(request, "store/home.html", {
        "categories": Category.objects.all(),
        "new_arrivals": new_arrivals,
        "sale_items": sale_items,
    })


def returns(request):
    return render(request, 'store/returns.html')

def collection(request, slug=None, filter_type=None):
    category = None
    products = Product.objects.filter(status="active").prefetch_related("images", "variants")

    if filter_type == "new":
        products = products.order_by("-created_at")
        active_filter = "new"
        title = "New"

    elif filter_type == "sale":
        products = products.filter(active_discount_q())
        active_filter = "sale"
        title = "Sale"

    elif slug:
        category = get_object_or_404(Category, slug=slug)
        products = products.filter(category=category)
        active_filter = "category"
        title = category.name
    else:
        active_filter = "category"
        title = "All"

    products, selected_sizes = apply_filters(request, products)

    paginator = Paginator(products, 42)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(request, "store/collection.html", {
        "category": category,
        "title": title,
        "products": page_obj,
        "page_obj": page_obj,
        "categories": Category.objects.all(),
        "active_filter": active_filter,
        "selected_sizes": selected_sizes,
        "sizes": SIZES,
        **listing_context(request, page_obj),
    })

def search_products(query):
    query = " ".join(query.split())[:100]

    qs = (
        Product.objects
        .filter(status="active")
        .select_related("category")
        .prefetch_related("images", "variants", "tags", "colors")
    )

    if not query:
        return qs.none()
    
    tag_phrase_qs = Product.objects.filter(
        pk=OuterRef("pk"),
        tags__name__icontains=query,
    )

    color_phrase_qs = Product.objects.filter(
        pk=OuterRef("pk"),
        colors__name__iexact=query,
    )

    qs = qs.annotate(
        tag_phrase_match=Exists(tag_phrase_qs),
        color_phrase_match=Exists(color_phrase_qs),
    )

    qs = qs.annotate(
        score_sku_exact=Case(
            When(sku__iexact=query, then=Value(2000)),
            default=Value(0),
            output_field=IntegerField(),
        ),

        score_sku_contains=Case(
            When(sku__icontains=query, then=Value(150)),
            default=Value(0),
            output_field=IntegerField(),
        ),

        score_name_exact=Case(
            When(name__iexact=query, then=Value(1200)),
            default=Value(0),
            output_field=IntegerField(),
        ),

        score_name_starts=Case(
            When(name__istartswith=query, then=Value(850)),
            default=Value(0),
            output_field=IntegerField(),
        ),

        score_name_contains=Case(
            When(name__icontains=query, then=Value(600)),
            default=Value(0),
            output_field=IntegerField(),
        ),

        score_category_exact=Case(
            When(category__name__iexact=query, then=Value(280)),
            default=Value(0),
            output_field=IntegerField(),
        ),

        score_category_contains=Case(
            When(category__name__icontains=query, then=Value(180)),
            default=Value(0),
            output_field=IntegerField(),
        ),

        score_tag_phrase=Case(
            When(tag_phrase_match=True, then=Value(220)),
            default=Value(0),
            output_field=IntegerField(),
        ),

        # "black" -> products whose color is Black
        score_color_phrase=Case(
            When(color_phrase_match=True, then=Value(260)),
            default=Value(0),
            output_field=IntegerField(),
        ),

        # "ocean blue" -> products with that shade name
        score_color_name=Case(
            When(color_name__icontains=query, then=Value(240)),
            default=Value(0),
            output_field=IntegerField(),
        ),
    )

    score_parts = [
        F("score_sku_exact"),
        F("score_sku_contains"),
        F("score_name_exact"),
        F("score_name_starts"),
        F("score_name_contains"),
        F("score_category_exact"),
        F("score_category_contains"),
        F("score_tag_phrase"),
        F("score_color_phrase"),
        F("score_color_name"),
    ]

    words = list(dict.fromkeys(query.casefold().split()))[:6]

    match_q = (
        Q(name__icontains=query)
        | Q(sku__icontains=query)
        | Q(category__name__icontains=query)
        | Q(tag_phrase_match=True)
        | Q(color_phrase_match=True)
        | Q(color_name__icontains=query)
    )

    for index, word in enumerate(words):
        tag_alias = f"tag_token_{index}"
        color_alias = f"color_token_{index}"

        tag_word_qs = Product.objects.filter(
            pk=OuterRef("pk"),
            tags__name__icontains=word,
        )

        color_word_qs = Product.objects.filter(
            pk=OuterRef("pk"),
            colors__name__iexact=word,
        )

        qs = qs.annotate(
            **{
                tag_alias: Exists(tag_word_qs),
                color_alias: Exists(color_word_qs),
            }
        )

        name_score = f"score_name_token_{index}"
        category_score = f"score_category_token_{index}"
        tag_score = f"score_tag_token_{index}"
        color_score = f"score_color_token_{index}"

        qs = qs.annotate(
            **{
                name_score: Case(
                    When(name__icontains=word, then=Value(70)),
                    default=Value(0),
                    output_field=IntegerField(),
                ),

                category_score: Case(
                    When(category__name__icontains=word, then=Value(30)),
                    default=Value(0),
                    output_field=IntegerField(),
                ),

                tag_score: Case(
                    When(
                        **{tag_alias: True},
                        then=Value(40),
                    ),
                    default=Value(0),
                    output_field=IntegerField(),
                ),

                # "black hoodie" -> the word "black" matches the color
                color_score: Case(
                    When(
                        Q(**{color_alias: True}) | Q(color_name__icontains=word),
                        then=Value(60),
                    ),
                    default=Value(0),
                    output_field=IntegerField(),
                ),
            }
        )

        score_parts.extend([
            F(name_score),
            F(category_score),
            F(tag_score),
            F(color_score),
        ])

        match_q |= (
            Q(name__icontains=word)
            | Q(category__name__icontains=word)
            | Q(**{tag_alias: True})
            | Q(**{color_alias: True})
            | Q(color_name__icontains=word)
        )

    score_expression = sum(
        score_parts,
        Value(0, output_field=IntegerField()),
    )

    return (
        qs
        .annotate(search_score=score_expression)
        .filter(match_q)
        .order_by("-search_score", "-created_at")
    )

@require_GET
@ratelimit(key="ip", rate="60/m", block=True)
def search_suggestions(request):
    q = " ".join(request.GET.get("q", "").split())[:100]

    if len(q) < 2:
        return JsonResponse([], safe=False)

    products = search_products(q)[:6]

    results = []

    for product in products:
        image = next(
            iter(product.images.all()),
            None
        )

        image_url = ""

        if image and image.image:
            try:
                image_url = image.image.url
            except ValueError:
                image_url = ""

        results.append({
            "id": product.pk,
            "name": product.name,
            "price": str(product.final_price),
            "image": image_url,
            "url": product.get_absolute_url(),
        })

    return JsonResponse(results, safe=False)

def search(request):
    q = " ".join(request.GET.get("q", "").split())[:100]

    base_qs = search_products(q)

    products, selected_sizes = apply_filters(
        request,
        base_qs,
    )

    if q:
        products = products.order_by(
            "-search_score",
            "-created_at",
        )

    paginator = Paginator(products, 42)

    page_obj = paginator.get_page(
        request.GET.get("page")
    )

    return render(
        request,
        "store/collection.html",
        {
            "products": page_obj,
            "page_obj": page_obj,
            "categories": Category.objects.all(),
            "selected_sizes": selected_sizes,
            "sizes": SIZES,
            "title": f"Search: {q}",
            "active_filter": "search",
            "query": q,
            "category": None,
            **listing_context(request, page_obj),
        }
    )

def product_by_id(request, id):
    product = get_object_or_404(Product, id=id)
    return redirect(product.get_absolute_url(), permanent=True)


@ratelimit(key="user_or_ip", rate="30/m", method="POST", block=True)  # add to cart
def product_detail(request, slug):
    if is_moderator(request.user):
        product = get_object_or_404(Product, slug=slug)
    else:
        product = get_object_or_404(
            Product,
            slug=slug,
            status="active",
        )

    if request.method == "POST":
        form = AddToCartForm(request.POST, product=product)

        if form.is_valid():
            variant = form.cleaned_data["variant"]
            cart = get_or_create_cart(request)

            available = variant.available_quantity()
            item, created = CartItem.objects.get_or_create(cart=cart, variant=variant)

            if not created:
                if item.quantity < available:
                    item.quantity += 1
                    item.save()
            else:
                if available > 0:
                    item.quantity = 1
                    item.save()

            return redirect("cart")
    else:
        form = AddToCartForm(product=product)

    # --- Reviews ---
    reviews_qs = product.reviews.select_related("user").order_by("-created_at")
    paginator = Paginator(reviews_qs, 10)
    page_number = request.GET.get("page", 1)
    reviews_page = paginator.get_page(page_number)

    user_review = None
    if request.user.is_authenticated:
        user_review = product.reviews.filter(user=request.user).first()

    has_purchased = product.user_has_purchased(request.user)

    # Star breakdown (5 -> 1) for the summary bars
    total_reviews = product.reviews.count()
    counts = {
        row["rating"]: row["c"]
        for row in product.reviews.order_by().values("rating").annotate(c=Count("id"))
    }
    rating_breakdown = [
        {
            "star": star,
            "count": counts.get(star, 0),
            "percent": round(counts.get(star, 0) * 100 / total_reviews) if total_reviews else 0,
        }
        for star in range(5, 0, -1)
    ]

    # Which reviewers on this page are verified buyers
    verified_user_ids = set(
        OrderItem.objects.filter(
            variant__product=product,
            order__status__in=["accepted", "completed"],
            order__user_id__in=[r.user_id for r in reviews_page],
        ).values_list("order__user_id", flat=True)
    )

    related_products = product.get_related_products(limit=15)
    return render(
        request,
        "store/product.html",
        {
            "product": product,
            "form": form,
            "reviews_page": reviews_page,
            "user_review": user_review,
            "has_purchased": has_purchased,
            "rating_breakdown": rating_breakdown,
            "verified_user_ids": verified_user_ids,
            "related_products": related_products,
        },
    )


@moderator_required
def add_product(request):
    categories = Category.objects.all()
    tags = Tag.objects.all()
    colors = Color.objects.all()

    if request.method == "POST":
        name = request.POST.get("name")
        price = request.POST.get("price")
        discount = request.POST.get("discount_percent") or 0

        category_id = request.POST.get("category")
        category = (
            Category.objects.get(id=category_id)
            if category_id
            else None
        )

        with transaction.atomic():
            product = Product.objects.create(
                name=name,
                price=price,
                category=category,
                discount_percent=discount,
                status="draft",
                color_name=request.POST.get("color_name", "").strip()[:60],
            )

            product.colors.set(
                Color.objects.filter(id__in=request.POST.getlist("colors"))
            )

            product.tags.set(
                request.POST.getlist("tags")
            )

            product.related_products.set(
                request.POST.getlist("related_products")
            )

            for size in SIZES:
                stock = request.POST.get(
                    f"stock_{size}",
                    "0"
                )

                ProductVariant.objects.create(
                    product=product,
                    size=size,
                    stock=int(stock) if stock else 0
                )

            files = request.FILES.getlist("images")

            for i, image in enumerate(files):
                ProductImage.objects.create(
                    product=product,
                    image=image,
                    order=i
                )

        return redirect("draft_products")

    return render(
        request,
        "store/add_product.html",
        {
            "categories": categories,
            "tags": tags,
            "colors": colors,
            "sizes": SIZES,
        },
    )

@moderator_required
def related_products_search(request):
    q = request.GET.get("q", "").strip()
    page = int(request.GET.get("page", 1))

    qs = Product.objects.order_by("-id")

    if q:
        qs = qs.filter(name__icontains=q)

    qs = qs.prefetch_related(
        Prefetch("images", queryset=ProductImage.objects.order_by("order"))
    )

    paginator = Paginator(qs, 10)
    page_obj = paginator.get_page(page)

    products = [
        {
            "id": p.id,
            "name": p.name,
            "image": (
                p.images.first().image.url
                if p.images.exists()
                else ""
            ),
        }
        for p in page_obj.object_list
    ]

    return JsonResponse({
        "products": products,
        "page": page_obj.number,
        "pages": paginator.num_pages,
        "has_next": page_obj.has_next(),
        "has_previous": page_obj.has_previous(),
    })

@moderator_required
@require_POST
def add_to_draft(request, id):
    product = get_object_or_404(Product, id=id)

    if product.status == "active":
        product.status = "draft"
        product.save(update_fields=["status"])

    return redirect("draft_products")

@moderator_required
def draft_products(request):

    if request.method == "POST":
        ids = request.POST.getlist("selected_products")
        action = request.POST.get("action")

        products = Product.objects.filter(id__in=ids)

        if action == "activate":
            log_bulk_update(request.user, products, status="active")
            products.update(status="active")

        elif action == "archive":
            log_bulk_update(request.user, products, status="archived")
            products.update(status="archived")

        elif action == "delete":
            products.delete()

    context = {
        "active_products": Product.objects.filter(status="active"),
        "drafts": Product.objects.filter(status="draft"),
        "archived_products": Product.objects.filter(status="archived"),
    }

    return render(request, "store/draft_products.html", context)

@moderator_required
def edit_product(request, id):
    product = get_object_or_404(
        Product.objects.prefetch_related("images", "related_products", "tags", "colors", "variants"),
        id=id
    )

    if request.method == "POST":
        with transaction.atomic():

            product.name = request.POST.get("name", product.name)
            product.price = request.POST.get("price", product.price)
            product.discount_percent = request.POST.get("discount_percent") or 0

            category_id = request.POST.get("category")
            product.category_id = category_id or None
            product.color_name = request.POST.get("color_name", "").strip()[:60]
            product.save()

            product.tags.set(request.POST.getlist("tags"))

            product.colors.set(Color.objects.filter(id__in=request.POST.getlist("colors")))

            product.related_products.set(request.POST.getlist("related_products"))

            existing_variants = {v.size: v for v in product.variants.all()}

            for size in SIZES:
                stock_value = request.POST.get(f"stock_{size}", "0")
                stock_value = int(stock_value) if stock_value else 0

                if size in existing_variants:
                    v = existing_variants[size]
                    v.stock = stock_value
                    v.save(update_fields=["stock"])
                elif stock_value > 0:
                    ProductVariant.objects.create(
                        product=product,
                        size=size,
                        stock=stock_value
                    )

            delete_ids = request.POST.get("images_to_delete", "")
            if delete_ids:
                ids = [int(x) for x in delete_ids.split(",") if x.strip().isdigit()]
                # also removes the file from Cloudinary
                for img in ProductImage.objects.filter(product=product, id__in=ids):
                    img.delete()
            try:
                layout = json.loads(request.POST.get("image_layout", "[]"))
            except ValueError:
                layout = []

            files = request.FILES.getlist("images")

            for position, entry in enumerate(layout):
                if entry.get("type") == "existing":
                    ProductImage.objects.filter(
                        id=entry.get("id"),
                        product=product
                    ).update(order=position)

                elif entry.get("type") == "new":
                    idx = entry.get("index")
                    if isinstance(idx, int) and 0 <= idx < len(files):
                        ProductImage.objects.create(
                            product=product,
                            image=files[idx],
                            order=position
                        )

        return redirect("draft_products")

    selected_tag_ids = list(product.tags.values_list("id", flat=True))
    selected_color_ids = list(product.colors.values_list("id", flat=True))
    selected_related_ids = list(product.related_products.values_list("id", flat=True))
    selected_related_products = list(product.related_products.values("id", "name"))

    return render(request, "store/edit_product.html", {
        "product": product,
        "categories": Category.objects.all(),
        "tags": Tag.objects.all(),
        "sizes": SIZES,
        "colors": Color.objects.all(),
        "selected_tag_ids": selected_tag_ids,
        "selected_color_ids": selected_color_ids,
        "selected_related_ids": selected_related_ids,
        "selected_related_products": json.dumps(selected_related_products),
        "variant_stocks": {v.size: v.stock for v in product.variants.all()},
        "images": product.images.all(),
    })



@moderator_required
def product_discount_manage(request):
    paginate_by = 10
    query = request.GET.get("q", "").strip()
    category_id = request.GET.get("category", "")
    querystring = f"?{request.GET.urlencode()}" if request.GET else ""

    qs = Product.objects.select_related("category").prefetch_related("tags")

    if query:
        qs = qs.filter(
            Q(name__icontains=query)
            | Q(tags__name__icontains=query)
            | Q(colors__name__icontains=query)
            | Q(color_name__icontains=query)
            | Q(sku__icontains=query)
        ).distinct()

    if category_id:
        qs = qs.filter(category_id=category_id)

    qs = qs.order_by("name")

    if request.method == "POST":
        product_ids = request.POST.getlist("product_ids")
        action = request.POST.get("action")

        if not product_ids:
            messages.error(request, "Select at least one product first.")
            return redirect(request.path + querystring)

        if action == "clear":
            selected = Product.objects.filter(id__in=product_ids)
            log_bulk_update(request.user, selected, discount_percent=0, discount_start=None, discount_end=None)
            updated = selected.update(
                discount_percent=0, discount_start=None, discount_end=None
            )
            messages.success(request, f"Removed discount from {updated} product(s).")
            return redirect(request.path + querystring)

        form = DiscountForm(request.POST)
        if form.is_valid():
            new_values = {
                "discount_percent": form.cleaned_data["discount_percent"],
                "discount_start": form.cleaned_data["discount_start"],
                "discount_end": form.cleaned_data["discount_end"],
            }
            selected = Product.objects.filter(id__in=product_ids)
            log_bulk_update(request.user, selected, **new_values)
            updated = selected.update(**new_values)
            messages.success(request, f"Discount applied to {updated} product(s).")
            return redirect(request.path + querystring)

        messages.error(request, "Please fix the errors below.")
    else:
        form = DiscountForm()

    paginator = Paginator(qs, paginate_by)
    page_obj = paginator.get_page(request.GET.get("page", 1))

    context = {
        "page_obj": page_obj,
        "categories": Category.objects.all(),
        "query": query,
        "selected_category": category_id,
        "form": form,
    }
    return render(request, "store/discount_manage.html", context)

@moderator_required
@require_POST
def create_tag(request):
    name = request.POST.get("name", "").strip()

    if not name:
        return JsonResponse({"error": "Tag name is required."}, status=400)
    if len(name) > 50:
        return JsonResponse({"error": "Tag name is too long (max 50)."}, status=400)

    tag = Tag.objects.filter(name__iexact=name).first()
    created = False
    if not tag:
        tag = Tag.objects.create(name=name)
        created = True

    return JsonResponse({"id": tag.id, "name": tag.name, "created": created})


PROMO_TABS = [
    ("all", "All"),
    ("active", "Active"),
    ("scheduled", "Scheduled"),
    ("paused", "Paused"),
    ("expired", "Expired"),
    ("used_up", "Used up"),
]


@moderator_required
def promo_codes(request):
    base_url = reverse("promo_codes")
    editing = None
    edit_id = request.GET.get("edit") or request.POST.get("promo_id")
    if edit_id and str(edit_id).isdigit():
        editing = PromoCode.objects.filter(id=int(edit_id)).first()

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "toggle" and editing:
            editing.is_active = not editing.is_active
            editing.save(update_fields=["is_active"])
            messages.success(request, f"{editing.code} is now {'active' if editing.is_active else 'paused'}.")
            return redirect(base_url)

        if action == "delete" and editing:
            code = editing.code
            editing.delete()
            messages.success(request, f"{code} was deleted. Past orders keep the code and discount they used.")
            return redirect(base_url)

        form = PromoCodeForm(request.POST, instance=editing)
        if form.is_valid():
            promo = form.save()
            messages.success(request, f"{promo.code} was {'updated' if editing else 'created'}.")
            return redirect(base_url)
        messages.error(request, "Please fix the errors in the form.")
    else:
        form = PromoCodeForm(instance=editing) if editing else PromoCodeForm(
            initial={"starts_at": timezone.localtime().replace(second=0, microsecond=0), "once_per_customer": True, "is_active": True}
        )

    query = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "all")
    if status_filter not in dict(PROMO_TABS):
        status_filter = "all"

    codes = list(
        PromoCode.objects.prefetch_related("categories")
        .annotate(uses=Count("orders", filter=~Q(orders__status="denied")))
        .order_by("-created_at")
    )
    if query:
        codes = [p for p in codes if query.upper() in p.code]

    counts = {key: 0 for key, _ in PROMO_TABS}
    counts["all"] = len(codes)
    for p in codes:
        counts[p.status] += 1
    if status_filter != "all":
        codes = [p for p in codes if p.status == status_filter]

    return render(request, "store/promo_codes.html", {
        "codes": codes,
        "form": form,
        "editing": editing,
        "query": query,
        "status_filter": status_filter,
        "tabs": [{"key": k, "label": l, "count": counts[k]} for k, l in PROMO_TABS],
        "max_percent": PromoCode.MAX_PERCENT,
    })

