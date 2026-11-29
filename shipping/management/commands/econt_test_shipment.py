from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError

from orders.models import Order
from shipping import econt
from shipping.models import ECONT, PickupPoint


class Command(BaseCommand):
    help = "Create, check and delete one test shipment on Econt's demo system."

    def handle(self, *args, **options):
        if not econt.connection()[2]:
            raise CommandError("This only runs against Econt's demo. Remove ECONT_USERNAME/ECONT_PASSWORD first.")

        office = PickupPoint.objects.filter(provider=ECONT, kind=PickupPoint.OFFICE, is_active=True).first()
        if not office:
            raise CommandError("No Econt offices yet - run: python manage.py sync_pickup_points --provider econt")

        # Not saved: just enough of an order to build a label
        order = Order(id=999999, full_name="Тест Тестов", phone="0888123456", email="test@example.com",
                      delivery_method="econt_office", pickup_point_id=office.external_id,
                      city=office.city, street=office.name, payment_method="cod", total=Decimal("42.00"))

        try:
            label = econt.create_label(order)
            number = str(label["shipmentNumber"])
            self.stdout.write(self.style.SUCCESS(f"1. Created test shipment {number} to {office.name}"))
            self.stdout.write(f"   Label PDF: {label.get('pdfURL')}")
            status = econt.get_statuses([number]).get(number, {})
            self.stdout.write(self.style.SUCCESS(f"2. Status: {econt.status_text(status) or '(none yet)'}"))
            econt.delete_labels([number])
            self.stdout.write(self.style.SUCCESS("3. Deleted the test shipment"))
        except econt.EcontError as exc:
            raise CommandError(f"Econt said: {exc}") from exc
        self.stdout.write(self.style.SUCCESS("Econt connection works."))
