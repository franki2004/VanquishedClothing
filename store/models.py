from decimal import Decimal
from django.db import models
import os
from django.utils.text import slugify
from django.utils import timezone
from django.conf import settings
from django.db.models import Avg, Count, Case, When, Value, F, Q
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.core.exceptions import ValidationError
import uuid
from django.urls import reverse
from .slugs import unique_slug

class Category(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)

    class Meta:
        verbose_name_plural = "categories"

    def __str__(self):
        return self.name

class Tag(models.Model):
    name = models.CharField(max_length=50, unique=True)
    def __str__(self):
        return self.name
    def save(self, *args, **kwargs):
        self.name = self.name.upper()
        super().save(*args, **kwargs)

class Color(models.Model):
    name = models.CharField(max_length=30, unique=True)
    slug = models.SlugField(max_length=30, unique=True)
    hex = models.CharField(
        max_length=7,
        blank=True,
        validators=[RegexValidator(r"^#[0-9A-Fa-f]{6}$", "Use a hex code like #1A1A1A.")],
        help_text="Swatch color, e.g. #000000. Leave empty for multicolor.",
    )
    is_multicolor = models.BooleanField(
        default=False,
        help_text="For colorful / printed products. Shown as a rainbow swatch.",
    )
    order = models.PositiveSmallIntegerField(default=50, help_text="Lower comes first in filters.")

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        return self.name

    def clean(self):
        if not self.is_multicolor and not self.hex:
            raise ValidationError({"hex": "A hex code is required unless the color is multicolor."})

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)


class Product(models.Model):
    STATUS_CHOICES = [("draft", "Draft"), ("active", "Active"), ("archived", "Archived")]
    name = models.CharField(max_length=200)
    slug = models.SlugField(
        unique=True,
        blank=True,
        help_text="Used in the product URL. Leave empty to generate it from the name.",
    )
    sku = models.CharField(max_length=50, unique=True, editable=False)
    price = models.DecimalField(max_digits=8, decimal_places=2)
    discount_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(90)]
    )
    discount_start = models.DateTimeField(null=True, blank=True)
    discount_end = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="draft", db_index=True)
    is_limited = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, related_name="products")
    tags = models.ManyToManyField(Tag, blank=True)
    colors = models.ManyToManyField(Color, blank=True, related_name="products")
    color_name = models.CharField(
        max_length=60,
        blank=True,
        help_text='Exact shade shown on the product page, e.g. "Ocean Blue". Optional.',
    )
    related_products = models.ManyToManyField(
        'self', blank=True
    )

    def get_related_products(self, limit=15):
            manual = list(self.related_products.filter(status="active")[:limit])

            if len(manual) >= limit:
                return manual

            remaining = limit - len(manual)
            exclude_ids = [p.id for p in manual] + [self.id]
            tag_ids = list(self.tags.values_list('id', flat=True))

            if not tag_ids and not self.category:
                return manual

            # Filter: products that share tags OR category with this product
            filter_q = Q()
            if tag_ids:
                filter_q |= Q(tags__in=tag_ids)
            if self.category:
                filter_q |= Q(category=self.category)

            queryset = Product.objects.filter(filter_q).exclude(id__in=exclude_ids).filter(status="active")

            if tag_ids:
                queryset = queryset.annotate(
                    shared_tags=Count('tags', filter=Q(tags__in=tag_ids), distinct=True)
                )
            else:
                queryset = queryset.annotate(shared_tags=Value(0))

            queryset = queryset.annotate(
                category_match=Case(
                    When(category=self.category, then=Value(1)),
                    default=Value(0),
                    output_field=models.IntegerField()
                )
            )
            queryset = queryset.annotate(
                score=F('category_match') * 5 + F('shared_tags')
            )
            auto = (
                queryset
                .filter(score__gt=0)
                .order_by('-score', '-id')
                .distinct()[:remaining]
            )

            return manual + list(auto)    
    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status"]), models.Index(fields=["slug"])]

    def average_rating(self):
        return self.reviews.aggregate(avg=Avg('rating'))['avg'] or 0

    def review_count(self):
        return self.reviews.count()

    def __str__(self):
        return self.name

    def user_has_purchased(self, user):
        """True if this user has an accepted/completed order containing this product."""
        if not user.is_authenticated:
            return False

        from orders.models import OrderItem 

        return OrderItem.objects.filter(
            order__user=user,
            order__status__in=["accepted", "completed"],
            variant__product=self,
        ).exists()

    def get_absolute_url(self):
        return reverse("product", args=[self.slug])

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(Product, self.name, exclude_pk=self.pk)
        super().save(*args, **kwargs)
        if not self.sku:
            self.sku = f"P{self.pk:06d}"
            super().save(update_fields=["sku"])

    @property
    def is_discount_active(self):
        if not self.discount_percent:
            return False
        now = timezone.now()
        if self.discount_start and now < self.discount_start:
            return False
        if self.discount_end and now > self.discount_end:
            return False
        return True

    @property
    def discount_status(self):
        if not self.discount_percent:
            return "none"
        now = timezone.now()
        if self.discount_start and now < self.discount_start:
            return "scheduled"
        if self.discount_end and now < self.discount_end or (self.discount_end is None and self.discount_start):
            return "active" if self.is_discount_active else "expired"
        if self.discount_end and now > self.discount_end:
            return "expired"
        return "active"

    @property
    def final_price(self):
        if self.is_discount_active:
            return (self.price * (100 - self.discount_percent) / 100).quantize(Decimal("0.01"))
        return self.price

    @property
    def color_label(self):
        """Shade name if set, otherwise the base colors joined, e.g. "Grey / Black"."""
        if self.color_name:
            return self.color_name
        return " / ".join(c.name for c in self.colors.all())

    @property
    def is_sold_out(self):
        return not any(v.stock > 0 for v in self.variants.all())

class ProductVariant(models.Model):
    SIZE_CHOICES = [("XS","XS"),("S","S"),("M","M"),("L","L"),("XL","XL"),("2XL","2XL")]
    SIZE_ORDER = {"XS":1,"S":2,"M":3,"L":4,"XL":5,"2XL":6}

    product = models.ForeignKey(Product, related_name="variants", on_delete=models.CASCADE)
    size = models.CharField(max_length=5, choices=SIZE_CHOICES)
    stock = models.PositiveIntegerField(default=0)
    size_order = models.PositiveIntegerField(editable=False)

    class Meta:
        unique_together = ("product", "size")
        ordering = ["size_order"]

    def save(self, *args, **kwargs):
        self.size_order = self.SIZE_ORDER[self.size]
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.product.name} - {self.size}"

    def available_quantity(self):
        active_reservations = self.reservations.filter(reserved_until__gt=timezone.now())
        reserved_sum = sum(r.quantity for r in active_reservations)
        return self.stock - reserved_sum

class ProductVariantReservation(models.Model):
    variant = models.ForeignKey(ProductVariant, on_delete=models.CASCADE, related_name="reservations")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True)
    session_key = models.CharField(max_length=100, null=True, blank=True)
    quantity = models.PositiveIntegerField()
    reserved_at = models.DateTimeField(auto_now_add=True)
    reserved_until = models.DateTimeField()

    def is_expired(self):
        return timezone.now() > self.reserved_until
    
    def expire(self):
        self.reserved_until = timezone.now()
        self.save()

    def __str__(self):
        owner = self.user or self.session_key
        return f"{owner} reserved {self.quantity} of {self.variant} until {self.reserved_until}"

def product_image_path(instance, filename):
    ext = os.path.splitext(filename)[1].lower()
    product_name = slugify(instance.product.name)
    return f"products/{product_name}/vanquished-{uuid.uuid4().hex[:10]}{ext}"


class ProductImage(models.Model):
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="images",
    )
    image = models.ImageField(upload_to=product_image_path)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order"]
    
    def delete(self, *args, **kwargs):
            if self.image:
                self.image.delete(save=False)
            super().delete(*args, **kwargs)

    
    def save(self, *args, **kwargs):
        try:
            old = ProductImage.objects.get(pk=self.pk)
            if old.image and old.image != self.image:
                old.image.delete(save=False)
        except ProductImage.DoesNotExist:
            pass

        super().save(*args, **kwargs)   
    
    def __str__(self):
        return f"{self.product.name} [{self.order}]"


class PromoCode(models.Model):
    MAX_PERCENT = 75

    code = models.CharField(max_length=30, unique=True)
    percent = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(MAX_PERCENT)]
    )
    categories = models.ManyToManyField(Category, blank=True, related_name="promo_codes")
    exclude_sale_items = models.BooleanField(default=False)
    starts_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    is_active = models.BooleanField(default=True)
    usage_limit = models.PositiveIntegerField(null=True, blank=True)
    once_per_customer = models.BooleanField(default=True)
    min_order_amount = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.code

    def save(self, *args, **kwargs):
        self.code = self.code.strip().upper()
        super().save(*args, **kwargs)

    def times_used(self):
        if hasattr(self, "uses"):
            return self.uses
        return self.orders.exclude(status="denied").count()

    @property
    def status(self):
        now = timezone.now()
        if not self.is_active:
            return "paused"
        if now < self.starts_at:
            return "scheduled"
        if now > self.expires_at:
            return "expired"
        if self.usage_limit is not None and self.times_used() >= self.usage_limit:
            return "used_up"
        return "active"

    def category_ids(self):
        if not hasattr(self, "_category_ids"):
            self._category_ids = set(self.categories.values_list("id", flat=True))
        return self._category_ids

    def applies_to(self, product):
        ids = self.category_ids()
        if ids and product.category_id not in ids:
            return False
        if self.exclude_sale_items and product.is_discount_active:
            return False
        return True

    def scope_description(self):
        names = [c.name for c in self.categories.all()]
        text = ", ".join(names) if names else "All products"
        if self.exclude_sale_items:
            text += " (not on sale)"
        return text

