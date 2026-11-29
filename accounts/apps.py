from django.apps import AppConfig
from django.db.models.signals import post_migrate


class AccountsConfig(AppConfig):
    name = 'accounts'

    def ready(self):
        from . import activity, signals  # registers the m2m_changed receiver
        activity.connect()
        # Runs after each app migrates (idempotent), so permissions of apps
        # migrated after `accounts` (e.g. orders) are included too.
        post_migrate.connect(signals.sync_moderators_group, dispatch_uid="sync_moderators_group")
