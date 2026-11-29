from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Q
from django.utils import timezone

from store.models import PromoCode

CENT = Decimal("0.01")
FREE_DELIVERY_FROM = Decimal("100")
DELIVERY_FEE = Decimal("5.00")
COD_PERCENT = Decimal("0.03")


class PromoError(Exception):
    pass


@dataclass
class PricedLine:
    item: object
    unit_price: Decimal
    promo_discount: Decimal = Decimal("0.00")

    @property
    def final_unit_price(self):
        return self.unit_price - self.promo_discount

    @property
    def total(self):
        return self.final_unit_price * self.item.quantity

    @property
    def total_before_promo(self):
        return self.unit_price * self.item.quantity

    @property
    def promo_applied(self):
        return self.promo_discount > 0


@dataclass
class CartPricing:
    lines: list = field(default_factory=list)
    promo: PromoCode = None
    # Set to the chosen delivery option's price at checkout
    delivery_price: Decimal = DELIVERY_FEE

    @property
    def subtotal(self):
        return sum((line.total_before_promo for line in self.lines), Decimal("0.00"))

    @property
    def promo_discount(self):
        return sum((line.promo_discount * line.item.quantity for line in self.lines), Decimal("0.00"))

    @property
    def discounted_subtotal(self):
        return self.subtotal - self.promo_discount

    @property
    def delivery_fee(self):
        return self.delivery_price if 0 < self.discounted_subtotal < FREE_DELIVERY_FROM else Decimal("0.00")

    @property
    def total(self):
        return self.discounted_subtotal + self.delivery_fee

    def cod_fee(self):
        return (self.discounted_subtotal * COD_PERCENT).quantize(CENT)

    @property
    def applied_lines(self):
        return [line for line in self.lines if line.promo_applied]

    @property
    def eligible_count(self):
        return len(self.applied_lines)


def price_items(items, promo=None):
    pricing = CartPricing(promo=promo)
    for item in items:
        product = item.variant.product
        unit = product.final_price
        discount = Decimal("0.00")
        if promo and promo.applies_to(product):
            discount = (unit * promo.percent / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        pricing.lines.append(PricedLine(item=item, unit_price=unit, promo_discount=discount))
    if promo and not pricing.eligible_count:
        pricing.promo = None
    return pricing


def find_code(text):
    text = (text or "").strip()
    if not text:
        return None
    return PromoCode.objects.filter(code__iexact=text).first()


def _customer_used(promo, user, email):
    query = Q()
    if user:
        query |= Q(user=user)
    if email:
        query |= Q(email__iexact=email)
    if not query:
        return False
    return promo.orders.exclude(status="denied").filter(query).exists()


def _scope_message(promo):
    names = [c.name for c in promo.categories.all()]
    if names:
        text = f"This code only applies to {', '.join(names)}"
        if promo.exclude_sale_items:
            text += " items that aren't already on sale"
        return text + "."
    if promo.exclude_sale_items:
        return "This code only applies to items that aren't already on sale."
    return "This code doesn't apply to anything in your bag."


def check_code(promo, items, user=None, email=None):
    """Raise PromoError if the code can't be used. Returns the pricing with the code applied."""
    now = timezone.now()
    if not promo.is_active:
        raise PromoError("This code is not active.")
    if now < promo.starts_at:
        raise PromoError("This code isn't valid yet.")
    if now > promo.expires_at:
        raise PromoError("This code has expired.")
    if promo.usage_limit is not None and promo.times_used() >= promo.usage_limit:
        raise PromoError("This code has reached its usage limit.")
    if promo.once_per_customer and _customer_used(promo, user, email):
        raise PromoError("You've already used this code.")

    pricing = price_items(items, promo)
    if promo.min_order_amount and pricing.subtotal < promo.min_order_amount:
        raise PromoError(f"This code needs an order of at least €{promo.min_order_amount}.")
    if not pricing.eligible_count:
        raise PromoError(_scope_message(promo))
    return pricing


def cart_pricing(cart, items, user=None, email=None):
    """Prices the cart with its saved code. Drops the code if it stopped being valid."""
    promo = cart.promo_code
    if not promo:
        return price_items(items), None
    try:
        return check_code(promo, items, user=user, email=email), None
    except PromoError as exc:
        cart.promo_code = None
        cart.save(update_fields=["promo_code"])
        return price_items(items), f"Promo code {promo.code} was removed: {exc}"
