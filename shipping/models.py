from decimal import Decimal

from django.db import models

FREE_DELIVERY_FROM = Decimal("100")

ECONT = "econt"
BOXNOW = "boxnow"
PROVIDER_CHOICES = [(ECONT, "Econt"), (BOXNOW, "BOX NOW")]

_TRANSLIT = dict(zip(
    "абвгдежзийклмнопрстуфхцчшщъьюя",
    ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r",
     "s", "t", "u", "f", "h", "ts", "ch", "sh", "sht", "a", "y", "yu", "ya"],
))


def search_key(text):
    """Lowercased text plus its Latin transliteration, so "sofia" finds "София".

    Done in Python because SQLite's LIKE only ignores case for ASCII letters.
    """
    text = (text or "").lower()
    latin = "".join(_TRANSLIT.get(ch, ch) for ch in text)
    return text if latin == text else f"{text} {latin}"


class DeliveryOption(models.Model):
    ECONT_OFFICE = "econt_office"
    ECONT_ADDRESS = "econt_address"
    BOXNOW_LOCKER = "boxnow"
    CODE_CHOICES = [
        (ECONT_OFFICE, "Econt office / Econtomat"),
        (ECONT_ADDRESS, "Econt to address"),
        (BOXNOW_LOCKER, "BOX NOW locker"),
    ]
    LOCKERS = (BOXNOW_LOCKER,)
    # Options where the customer picks from the synced PickupPoint list
    LISTED = {ECONT_OFFICE: ECONT, BOXNOW_LOCKER: BOXNOW}

    code = models.CharField(max_length=20, choices=CODE_CHOICES, unique=True)
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=160, blank=True)
    price = models.DecimalField(max_digits=6, decimal_places=2)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.name} (€{self.price})"

    @property
    def is_locker(self):
        return self.code in self.LOCKERS

    @property
    def is_address(self):
        return self.code == self.ECONT_ADDRESS

    @property
    def allows_cod(self):
        return not self.is_locker

    @property
    def point_provider(self):
        return self.LISTED.get(self.code)

    def fee_for(self, amount):
        """Delivery fee for an order of `amount` (after promo discounts)."""
        return self.price if 0 < amount < FREE_DELIVERY_FROM else Decimal("0.00")


class PickupPoint(models.Model):
    OFFICE = "office"
    LOCKER = "locker"

    provider = models.CharField(max_length=10, choices=PROVIDER_CHOICES)
    external_id = models.CharField(max_length=50)
    kind = models.CharField(max_length=10, choices=[(OFFICE, "Office"), (LOCKER, "Locker")])
    name = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    postal_code = models.CharField(max_length=20, blank=True)
    address = models.CharField(max_length=255, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    search_text = models.TextField(blank=True, editable=False)
    # Points that disappear from the courier's list are deactivated, not deleted
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["city", "name"]
        constraints = [
            models.UniqueConstraint(fields=["provider", "external_id"], name="unique_pickup_point"),
        ]
        indexes = [models.Index(fields=["provider", "is_active"])]

    def __str__(self):
        return f"{self.get_provider_display()}: {self.name}"

    def save(self, *args, **kwargs):
        self.search_text = search_key(" ".join([self.name, self.city, self.address, self.postal_code]))
        super().save(*args, **kwargs)

    @property
    def full_address(self):
        return ", ".join(p for p in [self.address, self.city] if p)
