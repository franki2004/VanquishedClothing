from django.contrib import admin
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
    list_display = ("id", "full_name", "status", "payment_method", "total", "created_at", "delivered_at")
    list_filter = ("status", "payment_method")
    search_fields = ("full_name", "email", "phone")
    inlines = [OrderItemInline]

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
