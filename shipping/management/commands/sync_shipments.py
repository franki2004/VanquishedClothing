from django.core.management.base import BaseCommand, CommandError

from shipping import econt
from shipping.shipments import retry_missing_shipments, sync_statuses


class Command(BaseCommand):
    help = "Create missing Econt shipments and mark delivered orders as completed. Run every hour."

    def handle(self, *args, **options):
        if not econt.shipments_enabled():
            self.stdout.write("Econt shipments are off (set ECONT_USERNAME/ECONT_PASSWORD or ECONT_USE_DEMO=true).")
            return
        created, failed = retry_missing_shipments()
        if created or failed:
            self.stdout.write(f"Missing shipments: {created} created, {failed} still failing")
        try:
            checked, delivered = sync_statuses()
        except econt.EcontError as exc:
            raise CommandError(f"Status check failed: {exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"Checked {checked} shipments, {delivered} delivered"))
