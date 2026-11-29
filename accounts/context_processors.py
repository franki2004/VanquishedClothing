from .permissions import is_admin, is_moderator


def roles(request):
    """Makes {{ is_moderator }} available in every template."""
    user = getattr(request, "user", None)
    return {"is_moderator": is_moderator(user), "is_admin": is_admin(user)}
