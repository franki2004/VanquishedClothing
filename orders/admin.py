from django.contrib import admin
from django.utils.html import format_html
from .models import Order, OrderItem

ORDER_LOCKED_FIELDS = (
    "user", "subtotal", "delivery_fee", "cod_fee", "total",
    "payment_method", "stripe_session_id", "created_at",
)
ITEM_LOCKED_FIELDS = ("variant", "quantity", "price_snapshot")


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    fields = ("variant", "quantity", "price_snapshot", "return_requested",
              "return_status", "return_reason", "return_admin_comment")

    def get_readonly_fields(self, request, obj=None):
        return () if request.user.is_superuser else ITEM_LOCKED_FIELDS

    def has_add_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("order_number", "full_name", "status_badge", "payment_method", "total", "created_at")
    list_display_links = ("order_number", "full_name")
    list_filter = ("status", "payment_method", "delivery_method", "created_at")
    search_fields = ("id", "full_name", "email", "phone")
    date_hierarchy = "created_at"
    list_per_page = 25
    inlines = [OrderItemInline]
    fieldsets = (
        ("Customer", {"fields": ("user", "full_name", "email", "phone")}),
        ("Delivery", {"fields": ("delivery_method", "delivery_method_name", "pickup_point_id",
                                 "shipment_number", "shipment_label_url", "shipment_status",
                                 "shipment_error", "shipment_checked_at")}),
        ("Shipping address", {"fields": ("street", "city", "postal_code", "country", "additional_info")}),
        ("Payment", {"fields": ("payment_method", "subtotal", "delivery_fee", "cod_fee", "total", "stripe_session_id")}),
        ("Status", {"fields": ("status", "comment", "delivered_at", "created_at")}),
    )

    @admin.display(description="Order", ordering="id")
    def order_number(self, obj):
        return f"#{obj.id}"

    @admin.display(description="Status", ordering="status")
    def status_badge(self, obj):
        return format_html('<span class="vq-status {}">{}</span>', obj.status, obj.get_status_display())

    def get_readonly_fields(self, request, obj=None):
        if request.user.is_superuser:
            return ("created_at",)
        return ORDER_LOCKED_FIELDS

    def has_add_permission(self, request):
        return request.user.is_superuser


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    list_display = ("order", "variant", "quantity", "price_snapshot", "return_status")

    def get_readonly_fields(self, request, obj=None):
        return () if request.user.is_superuser else ITEM_LOCKED_FIELDS

    def has_add_permission(self, request):
        return request.user.is_superuser
