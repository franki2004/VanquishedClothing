from django.contrib import admin

from .models import DeliveryOption, PickupPoint


@admin.register(DeliveryOption)
class DeliveryOptionAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "price", "is_active", "sort_order")
    list_editable = ("price", "is_active", "sort_order")
    readonly_fields = ("code",)

    def has_add_permission(self, request):
        # Checkout only knows these four codes, so options can't be added or removed here
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PickupPoint)
class PickupPointAdmin(admin.ModelAdmin):
    list_display = ("name", "provider", "kind", "city", "external_id", "is_active", "updated_at")
    list_filter = ("provider", "kind", "is_active")
    search_fields = ("name", "city", "address", "external_id")
    readonly_fields = ("updated_at",)
