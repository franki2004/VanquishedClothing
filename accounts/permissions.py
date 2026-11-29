from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

MODERATORS_GROUP = "Moderators"

MODERATOR_APPS = ("store", "orders")

MODERATOR_EXTRA_PERMS = (
    ("accounts", "view_review"),
    ("accounts", "delete_review"),
)

MODERATOR_EXCLUDED_PERMS = (
    ("orders", "delete_order"),
    ("orders", "delete_orderitem"),
)


def is_moderator(user):
    """True for moderators and superusers (admins can do everything)."""
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    # Cache on the user object so templates/views don't hit the DB repeatedly.
    if not hasattr(user, "_is_moderator_cache"):
        user._is_moderator_cache = user.groups.filter(name=MODERATORS_GROUP).exists()
    return user._is_moderator_cache


def is_admin(user):
    return bool(user and user.is_authenticated and user.is_active and user.is_superuser)


def can_edit_review(user, review):
    return user.is_authenticated and review.user_id == user.id


def can_delete_review(user, review):
    return can_edit_review(user, review) or is_moderator(user)


def moderator_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not is_moderator(request.user):
            raise PermissionDenied
        return view_func(request, *args, **kwargs)

    return _wrapped


def admin_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not is_admin(request.user):
            raise PermissionDenied
        return view_func(request, *args, **kwargs)

    return _wrapped
