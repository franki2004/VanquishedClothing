"""Slug helpers for products: Latin-only, unique, safe for /product/<slug>/ URLs."""
from django.utils.text import slugify

CYRILLIC = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z",
    "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch",
    "ш": "sh", "щ": "sht", "ъ": "a", "ь": "y", "ю": "yu", "я": "ya",
    "ы": "y", "э": "e", "ё": "yo",
}

RESERVED = {"search", "manage-discounts"}

MAX_LENGTH = 50  


def base_slug(name):
    latin = "".join(CYRILLIC.get(ch.lower(), ch) for ch in name or "")
    slug = slugify(latin)[: MAX_LENGTH - 4].strip("-") or "product"
    # a slug made only of digits would be read as an old /product/<id>/ link
    if slug.isdigit() or slug in RESERVED:
        slug = f"product-{slug}"
    return slug


def unique_slug(model, name, exclude_pk=None):
    base = base_slug(name)
    existing = model.objects.filter(slug__startswith=base)
    if exclude_pk:
        existing = existing.exclude(pk=exclude_pk)
    taken = set(existing.values_list("slug", flat=True))

    slug, n = base, 2
    while slug in taken:
        slug = f"{base}-{n}"
        n += 1
    return slug
