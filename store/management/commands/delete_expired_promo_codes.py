from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from store.models import PromoCode


class Command(BaseCommand):
    help = "Delete promo codes that expired more than --days days ago (default 30)"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)

    def handle(self, *args, days, **options):
        cutoff = timezone.now() - timedelta(days=days)
        expired = PromoCode.objects.filter(expires_at__lt=cutoff)
        codes = list(expired.values_list("code", flat=True))
        expired.delete()
        self.stdout.write(f"Deleted {len(codes)} expired promo code(s){': ' + ', '.join(codes) if codes else ''}")
