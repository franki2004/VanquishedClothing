from django.contrib.auth.models import Group, Permission
from django.db.models import Q
from django.db.models.signals import m2m_changed, post_migrate
from django.dispatch import receiver

from .models import CustomUser
from .permissions import (
    MODERATOR_APPS,
    MODERATOR_EXCLUDED_PERMS,
    MODERATOR_EXTRA_PERMS,
    MODERATORS_GROUP,
)


def sync_moderators_group(**kwargs):
    group, _ = Group.objects.get_or_create(name=MODERATORS_GROUP)

    query = Q(content_type__app_label__in=MODERATOR_APPS)
    for app_label, codename in MODERATOR_EXTRA_PERMS:
        query |= Q(content_type__app_label=app_label, codename=codename)

    excluded = Q(pk__in=[])
    for app_label, codename in MODERATOR_EXCLUDED_PERMS:
        excluded |= Q(content_type__app_label=app_label, codename=codename)

    group.permissions.set(Permission.objects.filter(query).exclude(excluded))


@receiver(m2m_changed, sender=CustomUser.groups.through)
def sync_staff_flag(sender, instance, action, reverse, pk_set, **kwargs):
    """
    Keep is_staff in line with moderator membership, so a moderator can log in
    to /admin/ (where they only see the models they have permissions for).
    Superusers are never touched.
    """
    if action not in ("post_add", "post_remove", "post_clear"):
        return

    if reverse:
        # Called from the group side: group.user_set.add(...)
        if instance.name != MODERATORS_GROUP:
            return
        users = CustomUser.objects.filter(pk__in=pk_set or [])
        if action == "post_clear":
            users = CustomUser.objects.filter(is_staff=True, is_superuser=False)
    else:
        users = [instance]

    for user in users:
        if user.is_superuser:
            continue
        should_be_staff = user.groups.filter(name=MODERATORS_GROUP).exists()
        if user.is_staff != should_be_staff:
            user.is_staff = should_be_staff
            user.save(update_fields=["is_staff"])
        if hasattr(user, "_is_moderator_cache"):
            del user._is_moderator_cache
