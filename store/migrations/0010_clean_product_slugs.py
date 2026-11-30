"""
Regenerates every product slug in the clean format:
"Luda - Карго панталон G" was "luda---карго-панталон-g", becomes "luda-kargo-pantalon-g".
Duplicate names get -2, -3... Safe because product links used the id until now
(and old /product/<id>/ links redirect to the new slug URL).
"""
from django.db import migrations

from store.slugs import base_slug


def forwards(apps, schema_editor):
    Product = apps.get_model("store", "Product")
    taken = set()
    products = list(Product.objects.order_by("id"))

    # free up the old values first so the unique constraint can't clash mid-way
    for p in products:
        Product.objects.filter(pk=p.pk).update(slug=f"tmp-{p.pk}")

    for p in products:
        base = base_slug(p.name)
        slug, n = base, 2
        while slug in taken:
            slug = f"{base}-{n}"
            n += 1
        taken.add(slug)
        Product.objects.filter(pk=p.pk).update(slug=slug)


class Migration(migrations.Migration):

    dependencies = [
        ("store", "0009_product_slug_blank"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
