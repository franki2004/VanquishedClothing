from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import ActivityLog, CustomUser, Address
from .permissions import MODERATORS_GROUP

class CustomUserAdmin(UserAdmin):
    model = CustomUser
    list_display = ('email', 'first_name', 'last_name', 'phone_number', 'role', 'is_active')
    list_filter = ('is_superuser', 'groups', 'is_active')
    search_fields = ('email', 'first_name', 'last_name', 'phone_number')
    ordering = ('email',)

    @admin.display(description='Role')
    def role(self, obj):
        if obj.is_superuser:
            return 'Admin'
        if obj.groups.filter(name=MODERATORS_GROUP).exists():
            return 'Moderator'
        return 'Customer'
    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Personal Info', {'fields': ('first_name', 'last_name', 'phone_number')}),
        ('Permissions', {'fields': ('is_staff', 'is_active', 'is_superuser', 'groups', 'user_permissions')}),
        ('Important dates', {'fields': ('last_login', 'date_joined')}),
    )
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('email', 'password1', 'password2', 'first_name', 'last_name', 'phone_number', 'is_staff', 'is_active')}
        ),
    )

admin.site.register(CustomUser, CustomUserAdmin)
admin.site.register(Address)


@admin.register(ActivityLog)
class ActivityLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user_email", "action", "model_name", "object_repr")
    list_filter = ("action", "model_name", "user_email")
    search_fields = ("object_repr", "object_id", "user_email")

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
