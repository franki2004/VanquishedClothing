from decimal import Decimal

from django.db import migrations

DEFAULT_OPTIONS = [
    ("econt_office", "Econt office or Econtomat", "Pick up from the Econt office or Econtomat you choose", "3.00", 1),
    ("econt_address", "Econt to your address", "An Econt courier delivers to your door", "5.00", 2),
    ("boxnow", "BOX NOW locker", "Pick up 24/7 from a BOX NOW locker. Card payment only", "2.50", 3),
]


def add_options(apps, schema_editor):
    DeliveryOption = apps.get_model("shipping", "DeliveryOption")
    for code, name, description, price, order in DEFAULT_OPTIONS:
        DeliveryOption.objects.get_or_create(code=code, defaults={
            "name": name, "description": description, "price": Decimal(price), "sort_order": order,
        })


class Migration(migrations.Migration):
    dependencies = [("shipping", "0001_initial")]

    operations = [migrations.RunPython(add_options, migrations.RunPython.noop)]
