from django.db import migrations


def remove_easybox(apps, schema_editor):
    # For databases where 0002 already created the easybox option
    apps.get_model("shipping", "DeliveryOption").objects.filter(code="easybox").delete()
    apps.get_model("shipping", "PickupPoint").objects.filter(provider="easybox").delete()


class Migration(migrations.Migration):
    dependencies = [("shipping", "0002_default_delivery_options")]

    operations = [migrations.RunPython(remove_easybox, migrations.RunPython.noop)]
