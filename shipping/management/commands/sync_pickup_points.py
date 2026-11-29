from django.core.management.base import BaseCommand, CommandError

from shipping.models import BOXNOW, ECONT
from shipping.providers import ProviderError, econt_connection, ECONT_DEMO_URL, sync


class Command(BaseCommand):
    help = "Download the Econt office and BOX NOW locker lists. Run once a day."

    def add_arguments(self, parser):
        parser.add_argument("--provider", choices=[ECONT, BOXNOW, "all"], default="all")

    def handle(self, *args, **options):
        providers = [ECONT, BOXNOW] if options["provider"] == "all" else [options["provider"]]
        failed = []
        for provider in providers:
            if provider == ECONT and econt_connection()[0] == ECONT_DEMO_URL:
                self.stdout.write(self.style.WARNING(
                    "ECONT_USERNAME/ECONT_PASSWORD not set - using Econt's demo account."
                ))
            try:
                created, updated, deactivated = sync(provider)
            except ProviderError as exc:
                self.stderr.write(self.style.ERROR(str(exc)))
                failed.append(provider)
                continue
            self.stdout.write(self.style.SUCCESS(
                f"{provider}: {created} new, {updated} updated, {deactivated} no longer listed"
            ))
        if failed:
            raise CommandError(f"Sync failed for: {', '.join(failed)}")
