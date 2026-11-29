from django.db.models.signals import post_delete, post_save, pre_save

from .middleware import get_current_user
from .permissions import is_moderator

TRACKED_MODELS = {
    "store.category",
    "store.tag",
    "store.product",
    "store.productvariant",
    "store.productimage",
    "store.promocode",
    "orders.order",
    "orders.orderitem",
    "accounts.review",
}

IGNORED_FIELDS = {"updated_at", "created_at"}


def _label(model):
    return f"{model._meta.app_label}.{model._meta.model_name}"


def _value(instance, field):
    if field.is_relation:
        related = getattr(instance, field.name, None)
        return str(related) if related is not None else None
    value = getattr(instance, field.attname)
    return None if value is None else str(value)


def _diff(old, new, update_fields=None):
    changes = {}
    for field in new._meta.concrete_fields:
        if field.primary_key or field.name in IGNORED_FIELDS:
            continue
        if update_fields and field.name not in update_fields:
            continue
        if getattr(old, field.attname) != getattr(new, field.attname):
            changes[field.verbose_name] = [_value(old, field), _value(new, field)]
    return changes


def _acting_moderator():
    user = get_current_user()
    return user if is_moderator(user) else None


def log_action(user, action, instance, changes=None):
    from .models import ActivityLog

    ActivityLog.objects.create(
        user=user,
        user_email=user.email,
        action=action,
        model_name=instance._meta.verbose_name.title(),
        object_id=str(instance.pk),
        object_repr=str(instance)[:255],
        changes=changes or {},
    )


def log_bulk_update(user, queryset, **new_values):
    """Use before queryset.update(), which doesn't send save signals."""
    if not is_moderator(user):
        return
    for obj in queryset:
        changes = {}
        for name, new in new_values.items():
            old = getattr(obj, name)
            if old != new:
                label = obj._meta.get_field(name).verbose_name
                changes[label] = [None if old is None else str(old), None if new is None else str(new)]
        if changes:
            log_action(user, "update", obj, changes)


def _pre_save(sender, instance, update_fields=None, **kwargs):
    if _label(sender) not in TRACKED_MODELS or not instance.pk or not _acting_moderator():
        return
    instance._activity_old = sender.objects.filter(pk=instance.pk).first()


def _post_save(sender, instance, created, update_fields=None, **kwargs):
    if _label(sender) not in TRACKED_MODELS:
        return
    user = _acting_moderator()
    if not user:
        return
    old = getattr(instance, "_activity_old", None)
    if created or old is None:
        log_action(user, "create", instance)
        return
    changes = _diff(old, instance, update_fields)
    del instance._activity_old
    if changes:
        log_action(user, "update", instance, changes)


def _post_delete(sender, instance, **kwargs):
    if _label(sender) not in TRACKED_MODELS:
        return
    user = _acting_moderator()
    if user:
        log_action(user, "delete", instance)


def connect():
    pre_save.connect(_pre_save, dispatch_uid="activity_pre_save")
    post_save.connect(_post_save, dispatch_uid="activity_post_save")
    post_delete.connect(_post_delete, dispatch_uid="activity_post_delete")
