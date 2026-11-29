from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from orders.models import Cart, CartItem, Order
from orders.promo import PromoError, check_code, price_items
from orders.views import _fulfil_card_order
from store.forms import PromoCodeForm
from store.models import Category, Product, ProductVariant, PromoCode

User = get_user_model()


def make_promo(**kw):
    data = dict(code="SAVE20", percent=20, expires_at=timezone.now() + timedelta(days=7),
                starts_at=timezone.now() - timedelta(days=1))
    data.update(kw)
    categories = data.pop("categories", [])
    promo = PromoCode.objects.create(**data)
    promo.categories.set(categories)
    return promo


class PromoBase(TestCase):
    def setUp(self):
        self.tees = Category.objects.create(name="T-Shirts", slug="t-shirts")
        self.pants = Category.objects.create(name="Pants", slug="pants")
        self.tee = Product.objects.create(name="Tee", slug="tee", price=Decimal("40.00"), category=self.tees, status="active")
        self.cargo = Product.objects.create(name="Cargo", slug="cargo", price=Decimal("60.00"), category=self.pants, status="active")
        self.sale = Product.objects.create(
            name="Sale Tee", slug="sale-tee", price=Decimal("50.00"), category=self.tees, status="active",
            discount_percent=10, discount_start=timezone.now() - timedelta(days=1),
            discount_end=timezone.now() + timedelta(days=1),
        )
        self.v_tee = ProductVariant.objects.create(product=self.tee, size="M", stock=10)
        self.v_cargo = ProductVariant.objects.create(product=self.cargo, size="M", stock=10)
        self.v_sale = ProductVariant.objects.create(product=self.sale, size="M", stock=10)
        self.cart = Cart.objects.create()

    def add(self, variant, qty=1, cart=None):
        return CartItem.objects.create(cart=cart or self.cart, variant=variant, quantity=qty)

    def items(self, cart=None):
        return list((cart or self.cart).items.select_related("variant__product"))


class PricingTests(PromoBase):
    def test_whole_shop_code(self):
        self.add(self.v_tee)
        self.add(self.v_cargo)
        pricing = price_items(self.items(), make_promo())
        self.assertEqual(pricing.subtotal, Decimal("100.00"))
        self.assertEqual(pricing.promo_discount, Decimal("20.00"))
        self.assertEqual(pricing.eligible_count, 2)

    def test_category_code_only_hits_that_category(self):
        self.add(self.v_tee)
        self.add(self.v_cargo)
        pricing = price_items(self.items(), make_promo(categories=[self.tees]))
        applied = {line.item.variant.product.name for line in pricing.lines if line.promo_applied}
        self.assertEqual(applied, {"Tee"})
        self.assertEqual(pricing.promo_discount, Decimal("8.00"))

    def test_exclude_sale_items(self):
        self.add(self.v_tee)
        self.add(self.v_sale)
        pricing = price_items(self.items(), make_promo(exclude_sale_items=True))
        applied = {line.item.variant.product.name for line in pricing.lines if line.promo_applied}
        self.assertEqual(applied, {"Tee"})

    def test_promo_on_top_of_sale_uses_sale_price(self):
        self.add(self.v_sale)
        pricing = price_items(self.items(), make_promo())
        # 50 -10% = 45, then -20% = 9.00 off
        self.assertEqual(pricing.promo_discount, Decimal("9.00"))

    def test_free_delivery_is_checked_after_the_discount(self):
        self.add(self.v_tee)
        self.add(self.v_cargo, 1)
        self.add(self.v_sale)  # 40 + 60 + 45 = 145
        self.assertEqual(price_items(self.items()).delivery_fee, Decimal("0.00"))
        pricing = price_items(self.items(), make_promo(percent=50))
        self.assertEqual(pricing.discounted_subtotal, Decimal("72.50"))
        self.assertEqual(pricing.delivery_fee, Decimal("5.00"))

    def test_cod_fee_uses_discounted_subtotal(self):
        self.add(self.v_cargo)
        pricing = price_items(self.items(), make_promo(percent=50))
        self.assertEqual(pricing.cod_fee(), Decimal("0.90"))


class ValidationTests(PromoBase):
    def setUp(self):
        super().setUp()
        self.add(self.v_tee)

    def assertRejected(self, promo, text, **kw):
        with self.assertRaisesMessage(PromoError, text):
            check_code(promo, self.items(), **kw)

    def test_expired(self):
        self.assertRejected(make_promo(expires_at=timezone.now() - timedelta(minutes=1)), "expired")

    def test_not_started(self):
        self.assertRejected(make_promo(starts_at=timezone.now() + timedelta(days=1)), "isn't valid yet")

    def test_paused(self):
        self.assertRejected(make_promo(is_active=False), "not active")

    def test_min_order(self):
        self.assertRejected(make_promo(min_order_amount=Decimal("50")), "at least €50")

    def test_usage_limit_ignores_denied_orders(self):
        promo = make_promo(usage_limit=1, once_per_customer=False)
        Order.objects.create(full_name="A B", phone="0888", city="S", street="x", country="BG", subtotal=1,
                             total=1, payment_method="cod", status="denied", promo_code=promo)
        check_code(promo, self.items())
        Order.objects.create(full_name="A B", phone="0888", city="S", street="x", country="BG", subtotal=1,
                             total=1, payment_method="cod", promo_code=promo)
        self.assertRejected(promo, "usage limit")

    def test_once_per_customer_by_email(self):
        promo = make_promo()
        Order.objects.create(full_name="A B", phone="0888", city="S", street="x", country="BG", subtotal=1,
                             total=1, payment_method="cod", email="ivan@mail.bg", promo_code=promo)
        self.assertRejected(promo, "already used", email="IVAN@mail.bg")
        check_code(promo, self.items(), email="other@mail.bg")

    def test_no_matching_items_explains_why(self):
        self.assertRejected(make_promo(categories=[self.pants]), "only applies to Pants")

    def test_form_caps_percent_at_75(self):
        form = PromoCodeForm(data={
            "code": "big", "percent": 80, "starts_at": "2026-12-01T10:00", "expires_at": "2026-12-31T10:00",
            "once_per_customer": "on", "is_active": "on",
        })
        self.assertFalse(form.is_valid())
        self.assertIn("percent", form.errors)

    def test_form_uppercases_and_rejects_duplicates(self):
        make_promo(code="SUMMER")
        form = PromoCodeForm(data={"code": "summer", "percent": 10,
                                   "starts_at": "2026-12-01T10:00", "expires_at": "2026-12-31T10:00"})
        self.assertFalse(form.is_valid())
        self.assertIn("already exists", str(form.errors["code"]))


class CartAndCheckoutTests(PromoBase):
    def setUp(self):
        super().setUp()
        self.client.get(reverse("cart"))
        self.cart = Cart.objects.get(session_key=self.client.session.session_key)
        self.add(self.v_tee, 2, cart=self.cart)
        self.add(self.v_cargo, 1, cart=self.cart)

    def test_apply_shows_which_items_got_it(self):
        make_promo(code="TEES", percent=25, categories=[self.tees])
        r = self.client.post(reverse("apply_promo"), {"code": "tees"}, follow=True)
        self.cart.refresh_from_db()
        self.assertEqual(self.cart.promo_code.code, "TEES")
        html = r.content.decode()
        self.assertIn("Applied to:", html)
        self.assertIn("Tee (M)", html)
        self.assertIn("you save €20.00", html)

    def test_unknown_code(self):
        r = self.client.post(reverse("apply_promo"), {"code": "NOPE"}, follow=True)
        self.assertIn("The code “NOPE” doesn&#x27;t exist", r.content.decode())

    def test_expired_code_is_dropped_from_cart(self):
        promo = make_promo()
        self.cart.promo_code = promo
        self.cart.save()
        promo.expires_at = timezone.now() - timedelta(minutes=1)
        promo.save()
        r = self.client.get(reverse("cart"))
        self.assertIn("was removed", r.content.decode())
        self.cart.refresh_from_db()
        self.assertIsNone(self.cart.promo_code)

    def test_cod_order_saves_promo_snapshot(self):
        promo = make_promo(code="TEES", percent=25, categories=[self.tees])
        self.client.post(reverse("apply_promo"), {"code": "TEES"})
        self.client.post(reverse("checkout"), {
            "first_name": "Ivan", "last_name": "Petrov", "phone": "0888123456", "email": "ivan@mail.bg",
            "street": "Vitosha 1", "city": "Sofia", "postal_code": "1000", "country": "Bulgaria",
            "delivery_method": "econt_address", "payment_method": "cod",
        })
        order = Order.objects.get()
        self.assertEqual(order.promo_code, promo)
        self.assertEqual(order.promo_code_text, "TEES")
        self.assertEqual(order.promo_percent, 25)
        self.assertEqual(order.subtotal, Decimal("140.00"))
        self.assertEqual(order.promo_discount, Decimal("20.00"))
        self.assertEqual(order.delivery_fee, Decimal("0.00"))
        self.assertEqual(order.cod_fee, Decimal("3.60"))
        self.assertEqual(order.total, Decimal("123.60"))
        tee = order.items.get(variant=self.v_tee)
        self.assertEqual(tee.price_snapshot, Decimal("30.00"))
        self.assertEqual(tee.promo_discount, Decimal("10.00"))
        cargo = order.items.get(variant=self.v_cargo)
        self.assertEqual(cargo.promo_discount, Decimal("0.00"))
        self.cart.refresh_from_db()
        self.assertIsNone(self.cart.promo_code)

    def test_card_webhook_uses_code_from_payment(self):
        promo = make_promo(percent=10)
        _fulfil_card_order({
            "id": "cs_test_1",
            "amount_total": 9000,
            "metadata": {"cart_id": str(self.cart.id), "delivery_fee": "0.00",
                         "promo_code_id": str(promo.id), "promo_code": promo.code,
                         "first_name": "Ivan", "last_name": "Petrov", "email": "ivan@mail.bg"},
        })
        order = Order.objects.get()
        self.assertEqual(order.promo_code_text, "SAVE20")
        self.assertEqual(order.promo_discount, Decimal("14.00"))
        self.assertEqual(order.items.get(variant=self.v_tee).price_snapshot, Decimal("36.00"))


class ManageAndCleanupTests(PromoBase):
    def test_moderator_can_create_code_customer_cannot(self):
        mod = User.objects.create_user("m@test.com", "Parola123")
        mod.groups.add(Group.objects.get(name="Moderators"))
        customer = User.objects.create_user("c@test.com", "Parola123")
        url = reverse("promo_codes")

        self.client.force_login(customer)
        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(mod)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {
            "action": "save", "code": "winter15", "percent": 15, "categories": [self.pants.id],
            "starts_at": "2026-12-01T10:00", "expires_at": "2027-01-31T10:00",
            "once_per_customer": "on", "is_active": "on",
        })
        promo = PromoCode.objects.get()
        self.assertEqual(promo.code, "WINTER15")
        self.assertEqual(list(promo.categories.all()), [self.pants])

    def test_cleanup_deletes_only_codes_expired_over_30_days(self):
        old = make_promo(code="OLD", expires_at=timezone.now() - timedelta(days=31))
        make_promo(code="RECENT", expires_at=timezone.now() - timedelta(days=5))
        make_promo(code="LIVE")
        order = Order.objects.create(full_name="A B", phone="0888", city="S", street="x", country="BG", subtotal=1,
                                     total=1, payment_method="cod", promo_code=old, promo_code_text="OLD",
                                     promo_discount=Decimal("2.00"))
        call_command("delete_expired_promo_codes")
        self.assertEqual(set(PromoCode.objects.values_list("code", flat=True)), {"RECENT", "LIVE"})
        order.refresh_from_db()
        self.assertIsNone(order.promo_code)
        self.assertEqual(order.promo_code_text, "OLD")
        self.assertEqual(order.promo_discount, Decimal("2.00"))
