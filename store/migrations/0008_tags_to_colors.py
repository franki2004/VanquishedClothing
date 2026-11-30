"""
Seeds the base color palette and converts the old "COLOR: ..." tags into
Product.colors (+ Product.color_name for shades like "Ocean Blue"),
then deletes those tags.

"COLOR: GREY/BLACK"  -> colors Grey + Black, color_name "Grey/Black"
"COLOR: OCEAN BLUE"  -> color Blue,         color_name "Ocean Blue"
"COLOR: BLACK"       -> color Black          (no shade name needed)
"""
from django.db import migrations
from django.utils.text import slugify

# (name, hex, order) - Black and White first, Multicolor last
PALETTE = [
    ("Black", "#000000", 1),
    ("White", "#FFFFFF", 2),
    ("Grey", "#9CA3AF", 10),
    ("Beige", "#D6C7A1", 11),
    ("Brown", "#6B4226", 12),
    ("Green", "#3F6B3A", 13),
    ("Blue", "#2563EB", 14),
    ("Navy", "#1F2A44", 15),
    ("Red", "#B91C1C", 16),
    ("Pink", "#F2A7C3", 17),
    ("Purple", "#6D28D9", 18),
    ("Yellow", "#EAB308", 19),
    ("Orange", "#EA580C", 20),
]
MULTICOLOR = ("Multicolor", 99)

# words that point at a base color
ALIASES = {
    "GRAY": "Grey",
    "MULTI": "Multicolor",
    "MULTICOLOR": "Multicolor",
    "MULTICOLOUR": "Multicolor",
    "COLORFUL": "Multicolor",
    "COLOURFUL": "Multicolor",
    "RAINBOW": "Multicolor",
    "TIE DYE": "Multicolor",
    "CREAM": "Beige",
    "SAND": "Beige",
    "KHAKI": "Beige",
    "OLIVE": "Green",
}


def find_base(Color, part):
    """'OCEAN BLUE' -> Blue, 'GREY MELANGE' -> Grey, unknown -> new Color."""
    upper = part.upper()
    if upper in ALIASES:
        return Color.objects.get(name=ALIASES[upper])
    for word in upper.split():
        name = ALIASES.get(word) or word.title()
        color = Color.objects.filter(name=name).first()
        if color:
            return color
    color, _ = Color.objects.get_or_create(
        slug=slugify(part), defaults={"name": part.title(), "hex": "#CCCCCC", "order": 50}
    )
    return color


def forwards(apps, schema_editor):
    Color = apps.get_model("store", "Color")
    Tag = apps.get_model("store", "Tag")
    Product = apps.get_model("store", "Product")

    for name, hex_code, order in PALETTE:
        Color.objects.get_or_create(
            slug=slugify(name), defaults={"name": name, "hex": hex_code, "order": order}
        )
    Color.objects.get_or_create(
        slug=slugify(MULTICOLOR[0]),
        defaults={"name": MULTICOLOR[0], "hex": "", "is_multicolor": True, "order": MULTICOLOR[1]},
    )

    for tag in Tag.objects.filter(name__istartswith="COLOR"):
        if ":" not in tag.name:
            continue
        raw = " ".join(tag.name.split(":", 1)[1].split())  # "COLOR:  OCEAN BLUE" -> "OCEAN BLUE"
        if not raw:
            tag.delete()
            continue

        parts = [p.strip() for p in raw.split("/") if p.strip()]
        colors = [find_base(Color, p) for p in parts]
        exact = len(parts) == 1 and parts[0].title() == colors[0].name
        shade = "" if exact else raw.title()

        for product in Product.objects.filter(tags=tag):
            product.colors.add(*colors)
            if shade and not product.color_name:
                product.color_name = shade
                product.save(update_fields=["color_name"])
        tag.delete()


def backwards(apps, schema_editor):
    """Rebuild COLOR: tags from colors so nothing is lost on rollback."""
    Tag = apps.get_model("store", "Tag")
    Product = apps.get_model("store", "Product")
    for product in Product.objects.prefetch_related("colors"):
        label = product.color_name or "/".join(c.name for c in product.colors.all())
        if label:
            tag, _ = Tag.objects.get_or_create(name=f"COLOR: {label.upper()}")
            product.tags.add(tag)


class Migration(migrations.Migration):

    dependencies = [
        ("store", "0007_color"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
