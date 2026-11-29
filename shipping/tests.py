from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from accounts.models import Address
from orders.models import Cart, CartItem, Order
from orders.views import _fulfil_card_order
from store.models import Product, ProductVariant

from .models import BOXNOW, ECONT, DeliveryOption, PickupPoint, search_key
from .providers import ProviderError, sync

User = get_user_model()

GUEST = {
    "first_name": "Ivan", "last_name": "Petrov", "phone": "0888123456", "email": "ivan@mail.bg",
}


def boxnow_payload(*rows):
    return {"data": [
        {"id": i, "type": "apm", "lat": "42.6", "lng": "23.3", "addressLine1": street,
         "addressLine2": city, "postalCode": "1700", "name": f"BOX NOW - {street}, {city}",
         "state": state}
        for i, street, city, state in rows
    ]}


def fake_response(payload):
    resp = mock.Mock()
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


class DeliveryOptionTests(TestCase):
    def test_default_options_are_created(self):
        prices = dict(DeliveryOption.objects.values_list("code", "price"))
        self.assertEqual(prices, {
            "econt_office": Decimal("3.00"), "econt_address": Decimal("5.00"),
            "boxnow": Decimal("2.50"),
        })

    def test_lockers_do_not_allow_cod(self):
        self.assertFalse(DeliveryOption.objects.get(code="boxnow").allows_cod)
        self.assertTrue(DeliveryOption.objects.get(code="econt_office").allows_cod)

    def test_free_over_100(self):
        office = DeliveryOption.objects.get(code="econt_office")
        self.assertEqual(office.fee_for(Decimal("99.99")), Decimal("3.00"))
        self.assertEqual(office.fee_for(Decimal("100.00")), Decimal("0.00"))


class SearchTests(TestCase):
    def setUp(self):
        cache.clear()
        PickupPoint.objects.create(provider=ECONT, external_id="1000", kind="office",
                                   name="София Възраждане", city="София", address="ул. Опълченска 46")
        PickupPoint.objects.create(provider=ECONT, external_id="9000", kind="office",
                                   name="Варна Център", city="Варна", address="бул. Владислав 1")
        PickupPoint.objects.create(provider=BOXNOW, external_id="1840", kind="locker",
                                   name="BOX NOW - New Avenue", city="София")
        PickupPoint.objects.create(provider=ECONT, external_id="old", kind="office",
                                   name="София Стар", city="София", is_active=False)

    def search(self, provider, q):
        r = self.client.get(reverse("search_pickup_points"), {"provider": provider, "q": q})
        return [p["id"] for p in r.json()["results"]]

    def test_transliteration(self):
        self.assertEqual(search_key("София"), "софия sofiya")

    def test_cyrillic_any_case(self):
        self.assertEqual(self.search(ECONT, "СОФИЯ"), ["1000"])

    def test_latin(self):
        self.assertEqual(self.search(ECONT, "sofiya vazrazhdane"), ["1000"])
        self.assertEqual(self.search(ECONT, "varna"), ["9000"])

    def test_only_that_provider_and_active(self):
        self.assertEqual(self.search(BOXNOW, "софия"), ["1840"])

    def test_bad_provider(self):
        self.assertEqual(self.search("dhl", "sofia"), [])


class SyncTests(TestCase):
    @mock.patch("shipping.providers.requests.get")
    def test_boxnow_create_update_deactivate(self, get):
        get.return_value = fake_response(boxnow_payload(
            ("1", "ул. А 1", "София", "boxnow-ready"),
            ("2", "ул. Б 2", "Варна", "only-delivery"),
            ("3", "ул. В 3", "Русе", "inactive"),
        ))
        self.assertEqual(sync(BOXNOW), (2, 0, 0))
        self.assertFalse(PickupPoint.objects.filter(external_id="3").exists())

        get.return_value = fake_response(boxnow_payload(("1", "ул. А 10", "София", "boxnow-ready")))
        self.assertEqual(sync(BOXNOW), (0, 1, 1))
        self.assertEqual(PickupPoint.objects.get(external_id="1").address, "ул. А 10")
        self.assertFalse(PickupPoint.objects.get(external_id="2").is_active)

    @mock.patch("shipping.providers.requests.get")
    def test_empty_list_keeps_current_points(self, get):
        PickupPoint.objects.create(provider=BOXNOW, external_id="1", kind="locker", name="x", city="y")
        get.return_value = fake_response({"data": []})
        with self.assertRaises(ProviderError):
            sync(BOXNOW)
        self.assertTrue(PickupPoint.objects.get(external_id="1").is_active)

    @mock.patch("shipping.providers.requests.post")
    def test_econt_offices_and_econtomats(self, post):
        post.return_value = fake_response({"offices": [
            {"id": 1, "code": "1000", "name": "София Възраждане", "isAPS": False,
             "address": {"city": {"name": "София", "postCode": "1000"}, "fullAddress": "ул. Опълченска 46",
                         "location": {"latitude": 42.69, "longitude": 23.31}}},
            {"id": 2, "code": "1999", "name": "Еконтомат Мол", "isAPS": True,
             "address": {"city": {"name": "София", "postCode": "1000"}, "fullAddress": "Мол Сердика"}},
            {"id": 3, "code": "", "name": "broken", "address": {}},
        ]})
        self.assertEqual(sync(ECONT), (2, 0, 0))
        self.assertEqual(PickupPoint.objects.get(external_id="1999").kind, PickupPoint.LOCKER)
        self.assertEqual(PickupPoint.objects.get(external_id="1000").kind, PickupPoint.OFFICE)
        # demo account is used when no credentials are configured
        self.assertEqual(post.call_args.kwargs["auth"], ("iasp-dev", "1Asp-dev"))
        self.assertIn("demo.econt.com", post.call_args.args[0])


class CheckoutDeliveryTests(TestCase):
    def setUp(self):
        cache.clear()
        product = Product.objects.create(name="Tee", slug="tee", price=Decimal("40.00"), status="active")
        self.variant = ProductVariant.objects.create(product=product, size="M", stock=10)
        self.client.get(reverse("cart"))
        self.cart = Cart.objects.get(session_key=self.client.session.session_key)
        CartItem.objects.create(cart=self.cart, variant=self.variant, quantity=1)
        self.office = PickupPoint.objects.create(
            provider=ECONT, external_id="1000", kind="office", name="София Възраждане",
            city="София", postal_code="1000", address="ул. Опълченска 46")
        self.locker = PickupPoint.objects.create(
            provider=BOXNOW, external_id="1840", kind="locker",
            name="BOX NOW - New Avenue, ул. Попов 14, София", city="София", postal_code="1700")

    def checkout(self, **data):
        return self.client.post(reverse("checkout"), {**GUEST, **data}, follow=True)

    def test_page_lists_options_with_prices(self):
        html = self.client.get(reverse("checkout")).content.decode()
        for name in ["Econt office or Econtomat", "Econt to your address", "BOX NOW locker"]:
            self.assertIn(name, html)
        self.assertIn("€2.50", html)
        self.assertNotIn("easybox", html)

    def test_inactive_option_is_hidden_and_rejected(self):
        DeliveryOption.objects.filter(code="boxnow").update(is_active=False)
        self.assertNotIn('value="boxnow"', self.client.get(reverse("checkout")).content.decode())
        r = self.checkout(delivery_method="boxnow", pickup_point_id="1840", payment_method="card")
        self.assertContains(r, "Please choose how you")
        self.assertFalse(Order.objects.exists())

    def test_address_delivery(self):
        self.checkout(delivery_method="econt_address", street="Витоша 1", city="София",
                      postal_code="1000", country="Bulgaria", payment_method="cod")
        order = Order.objects.get()
        self.assertEqual(order.delivery_method, "econt_address")
        self.assertEqual(order.delivery_fee, Decimal("5.00"))
        self.assertEqual(order.street, "Витоша 1")
        self.assertFalse(order.is_pickup)

    def test_econt_office_with_cod(self):
        self.checkout(delivery_method="econt_office", pickup_point_id="1000", payment_method="cod")
        order = Order.objects.get()
        self.assertEqual(order.delivery_fee, Decimal("3.00"))
        self.assertEqual(order.cod_fee, Decimal("1.20"))
        self.assertEqual(order.total, Decimal("44.20"))
        self.assertEqual(order.pickup_point_id, "1000")
        self.assertEqual(order.street, "София Възраждане, ул. Опълченска 46")
        self.assertEqual(order.city, "София")
        self.assertEqual(order.delivery_method_name, "Econt office or Econtomat")

    def test_office_must_be_from_the_list(self):
        r = self.checkout(delivery_method="econt_office", pickup_point_id="9999", payment_method="cod")
        self.assertContains(r, "Please choose a Econt office from the list.")
        # a BOX NOW locker id is not an Econt office
        self.checkout(delivery_method="econt_office", pickup_point_id="1840", payment_method="cod")
        self.assertFalse(Order.objects.exists())

    def test_locker_rejects_cod(self):
        r = self.checkout(delivery_method="boxnow", pickup_point_id="1840", payment_method="cod")
        self.assertContains(r, "Cash on delivery isn&#x27;t available for lockers")
        self.assertFalse(Order.objects.exists())

    @mock.patch("orders.views.stripe.checkout.Session.create")
    def test_locker_card_payment_sends_delivery_to_stripe(self, create):
        create.return_value = mock.Mock(url="https://stripe.test/pay")
        r = self.client.post(reverse("checkout"), {
            **GUEST, "delivery_method": "boxnow", "pickup_point_id": "1840", "payment_method": "card"})
        self.assertRedirects(r, "https://stripe.test/pay", fetch_redirect_response=False)
        kwargs = create.call_args.kwargs
        delivery_line = kwargs["line_items"][-1]
        self.assertEqual(delivery_line["price_data"]["unit_amount"], 250)
        self.assertIn("BOX NOW locker", delivery_line["price_data"]["product_data"]["name"])
        meta = kwargs["metadata"]
        self.assertEqual(meta["delivery_method"], "boxnow")
        self.assertEqual(meta["pickup_point_id"], "1840")
        self.assertEqual(meta["street"], self.locker.name)

    def test_webhook_keeps_delivery(self):
        _fulfil_card_order({"id": "cs_1", "amount_total": 4250, "metadata": {
            "cart_id": str(self.cart.id), "delivery_fee": "2.50", "first_name": "Ivan", "last_name": "P",
            "email": "ivan@mail.bg", "street": "BOX NOW - New Avenue", "city": "София",
            "delivery_method": "boxnow", "delivery_method_name": "BOX NOW locker", "pickup_point_id": "1840",
        }})
        order = Order.objects.get()
        self.assertEqual(order.pickup_point_id, "1840")
        self.assertEqual(order.delivery_label, "BOX NOW locker")
        self.assertTrue(order.is_pickup)

    def test_free_delivery_over_100(self):
        CartItem.objects.filter(cart=self.cart).update(quantity=3)
        self.checkout(delivery_method="econt_office", pickup_point_id="1000", payment_method="cod")
        self.assertEqual(Order.objects.get().delivery_fee, Decimal("0.00"))

    def test_logged_in_saved_address(self):
        user = User.objects.create_user("a@test.com", "Parola123", is_active=True)
        address = Address.objects.create(user=user, address_line="Витоша 1", city="София",
                                         postal_code="1000", country="Bulgaria")
        self.client.force_login(user)
        CartItem.objects.create(cart=Cart.objects.create(user=user), variant=self.variant, quantity=1)
        self.checkout(delivery_method="econt_address", address_id=str(address.id), payment_method="cod")
        self.assertEqual(Order.objects.get().street, "Витоша 1")

    def test_unknown_method_is_rejected(self):
        r = self.checkout(delivery_method="easybox", pickup_point_id="1840", payment_method="card")
        self.assertContains(r, "Please choose how you")
        self.assertFalse(Order.objects.exists())

    def test_old_orders_still_display(self):
        order = Order.objects.create(full_name="x", phone="1", city="c", street="s", country="BG",
                                     subtotal=Decimal("1"), total=Decimal("1"), payment_method="cod")
        self.assertEqual(order.delivery_label, "Delivery to address")
        self.assertFalse(order.is_pickup)
