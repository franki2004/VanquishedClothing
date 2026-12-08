from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from orders.models import Cart, CartItem, Order, OrderItem
from orders.views import _fulfil_card_order
from store.models import Product, ProductVariant

from . import econt
from .shipments import create_shipment, retry_missing_shipments, sync_statuses

User = get_user_model()
DEMO = {"ECONT_USE_DEMO": "true"}
ECONT_OFF = {"ECONT_USE_DEMO": "", "ECONT_USERNAME": "", "ECONT_PASSWORD": ""}


def reply(payload, status=200):
    resp = mock.Mock(status_code=status)
    resp.json.return_value = payload
    return resp


class FakeEcont:
    """Stands in for requests.post and records what the site sent to Econt."""

    def __init__(self, statuses=None, fail_create=None):
        self.calls = []
        self.statuses = statuses or {}
        self.fail_create = fail_create
        self.next_number = 1000000001

    def __call__(self, url, json=None, auth=None, timeout=None):
        self.calls.append((url, json, auth))
        if url.endswith("LabelService.createLabel.json"):
            if self.fail_create:
                return reply({"type": "ExInvalidParam", "message": self.fail_create, "innerErrors": []}, 400)
            number = str(self.next_number)
            self.next_number += 1
            return reply({"label": {"shipmentNumber": number, "pdfURL": f"https://demo.econt.com/label/{number}",
                                    "shortDeliveryStatus": "Подготвена в eEcont"}})
        if url.endswith("getShipmentStatuses.json"):
            return reply({"shipmentStatuses": [
                {"status": {"shipmentNumber": n, **self.statuses[n]}} for n in json["shipmentNumbers"]
                if n in self.statuses
            ]})
        if url.endswith("deleteLabels.json"):
            return reply({"results": []})
        raise AssertionError(f"unexpected call {url}")

    def created(self):
        return [c for c in self.calls if c[0].endswith("createLabel.json")]


def make_order(**kw):
    data = dict(full_name="Иван Петров", phone="0888123456", email="ivan@mail.bg", city="София",
                postal_code="1000", street="ул. Витоша 1", country="Bulgaria", subtotal=Decimal("40"),
                delivery_fee=Decimal("3"), total=Decimal("43.00"), payment_method="cod", status="pending",
                delivery_method="econt_office", delivery_method_name="Econt office or Econtomat",
                pickup_point_id="1000")
    data.update(kw)
    return Order.objects.create(**data)


class LabelTests(TestCase):
    @mock.patch.dict("os.environ", DEMO)
    def test_office_cod_label(self):
        label = econt.build_label(make_order())
        self.assertEqual(label["receiverOfficeCode"], "1000")
        self.assertNotIn("receiverAddress", label)
        self.assertEqual(label["services"], {"cdAmount": 43.0, "cdType": "get", "cdCurrency": "EUR"})
        self.assertEqual(label["receiverClient"]["phones"], ["0888123456"])

    @mock.patch.dict("os.environ", DEMO)
    def test_address_card_label(self):
        label = econt.build_label(make_order(delivery_method="econt_address", payment_method="card",
                                             pickup_point_id=""))
        self.assertEqual(label["receiverAddress"],
                         {"city": {"name": "София", "postCode": "1000"}, "fullAddress": "ул. Витоша 1"})
        self.assertNotIn("services", label)

    @mock.patch.dict("os.environ", {"ECONT_USERNAME": "shop", "ECONT_PASSWORD": "pw"}, clear=False)
    def test_live_account_needs_sender_details(self):
        with mock.patch.dict("os.environ", {"ECONT_SENDER_PHONE": "", "ECONT_SENDER_OFFICE_CODE": ""}):
            with self.assertRaisesMessage(econt.EcontError, "ECONT_SENDER_PHONE"):
                econt.build_label(make_order())

    @mock.patch.dict("os.environ", DEMO)
    @mock.patch("shipping.econt.requests.post")
    def test_errors_are_readable(self, post):
        post.return_value = reply({"message": "Невалиден офис", "innerErrors": [{"message": "код 9999"}]}, 400)
        with self.assertRaisesMessage(econt.EcontError, "Невалиден офис код 9999"):
            econt.create_label(make_order())
        post.return_value = reply({}, 401)
        with self.assertRaisesMessage(econt.EcontError, "username or password"):
            econt.create_label(make_order())

    def test_time_parsing(self):
        self.assertEqual(econt.parse_time(1634824369000),
                         datetime(2021, 10, 21, 13, 52, 49, tzinfo=dt_timezone.utc))
        self.assertIsNone(econt.parse_time(None))


class ShipmentTests(TestCase):
    def setUp(self):
        cache.clear()
        product = Product.objects.create(name="Tee", slug="tee", price=Decimal("40.00"), status="active")
        self.variant = ProductVariant.objects.create(product=product, size="M", stock=5)
        self.admin = User.objects.create_superuser("admin@test.com", "Parola123")
        self.client.force_login(self.admin)

    def pending_order(self, **kw):
        order = make_order(**kw)
        OrderItem.objects.create(order=order, variant=self.variant, quantity=1, price_snapshot=Decimal("40"))
        return order

    def accept(self, order):
        return self.client.post(reverse("admin_order_detail", args=[order.id]), {"action": "accept"}, follow=True)

    @mock.patch.dict("os.environ", ECONT_OFF)
    @mock.patch("shipping.econt.requests.post")
    def test_off_by_default(self, post):
        order = self.pending_order()
        r = self.accept(order)
        self.assertContains(r, "Order accepted.")
        post.assert_not_called()
        order.refresh_from_db()
        self.assertEqual((order.status, order.shipment_number), ("accepted", ""))

    @mock.patch.dict("os.environ", DEMO)
    def test_accept_creates_shipment(self):
        fake = FakeEcont()
        with mock.patch("shipping.econt.requests.post", fake):
            r = self.accept(self.pending_order())
        self.assertContains(r, "Econt shipment 1000000001 created.")
        self.assertContains(r, "https://demo.econt.com/label/1000000001")
        order = Order.objects.get()
        self.assertEqual(order.status, "accepted")
        self.assertEqual(order.shipment_label_url, "https://demo.econt.com/label/1000000001")
        url, payload, auth = fake.created()[0]
        self.assertTrue(url.startswith(econt.DEMO_URL))
        self.assertEqual(auth, econt.DEMO_LOGIN)
        self.assertEqual(payload["mode"], "create")

    @mock.patch.dict("os.environ", DEMO)
    def test_failed_shipment_keeps_order_accepted_and_can_be_retried(self):
        order = self.pending_order()
        with mock.patch("shipping.econt.requests.post", FakeEcont(fail_create="Невалиден телефон")):
            r = self.accept(order)
        self.assertContains(r, "Order accepted, but the Econt shipment couldn")
        self.assertContains(r, "Create Econt shipment")
        order.refresh_from_db()
        self.assertEqual((order.status, order.shipment_error), ("accepted", "Невалиден телефон"))

        with mock.patch("shipping.econt.requests.post", FakeEcont()):
            r = self.client.post(reverse("admin_order_detail", args=[order.id]),
                                 {"action": "create_shipment"}, follow=True)
        self.assertContains(r, "Econt shipment 1000000001 created.")
        order.refresh_from_db()
        self.assertEqual((order.shipment_number, order.shipment_error), ("1000000001", ""))

    @mock.patch.dict("os.environ", DEMO)
    def test_never_two_shipments_for_one_order(self):
        order = self.pending_order(status="accepted")
        fake = FakeEcont()
        with mock.patch("shipping.econt.requests.post", fake):
            create_shipment(order)
            create_shipment(order)
            self.client.post(reverse("admin_order_detail", args=[order.id]), {"action": "create_shipment"})
        self.assertEqual(len(fake.created()), 1)

    @mock.patch.dict("os.environ", DEMO)
    def test_box_now_orders_are_not_sent_to_econt(self):
        fake = FakeEcont()
        with mock.patch("shipping.econt.requests.post", fake):
            self.accept(self.pending_order(delivery_method="boxnow", pickup_point_id="1840", payment_method="card"))
        self.assertEqual(fake.calls, [])

    @mock.patch.dict("os.environ", DEMO)
    def test_paid_card_order_gets_shipment(self):
        cart = Cart.objects.create(session_key="s1")
        CartItem.objects.create(cart=cart, variant=self.variant, quantity=1)
        fake = FakeEcont()
        with mock.patch("shipping.econt.requests.post", fake), self.captureOnCommitCallbacks(execute=True):
            _fulfil_card_order({"id": "cs_1", "amount_total": 4300, "metadata": {
                "cart_id": str(cart.id), "delivery_fee": "3.00", "first_name": "Иван", "last_name": "Петров",
                "phone": "0888123456", "email": "ivan@mail.bg", "street": "София Възраждане", "city": "София",
                "delivery_method": "econt_office", "pickup_point_id": "1000"}})
        order = Order.objects.get()
        self.assertEqual((order.status, order.shipment_number), ("accepted", "1000000001"))
        self.assertNotIn("services", fake.created()[0][1]["label"])

    @mock.patch.dict("os.environ", DEMO)
    def test_hourly_job_retries_and_marks_delivered(self):
        failed = self.pending_order(status="accepted", shipment_error="Econt was down")
        shipped = self.pending_order(status="accepted", shipment_number="111")
        travelling = self.pending_order(status="accepted", shipment_number="222")
        fake = FakeEcont(statuses={
            "111": {"shortDeliveryStatus": "Доставена", "deliveryTime": 1764500000000},
            "222": {"shortDeliveryStatus": "Пътува по линия"},
        })
        with mock.patch("shipping.econt.requests.post", fake):
            call_command("sync_shipments", stdout=mock.Mock())

        failed.refresh_from_db()
        self.assertEqual(failed.shipment_number, "1000000001")
        shipped.refresh_from_db()
        self.assertEqual(shipped.status, "completed")
        self.assertEqual(shipped.delivered_at, econt.parse_time(1764500000000))
        self.assertTrue(shipped.can_request_return or shipped.return_deadline)
        travelling.refresh_from_db()
        self.assertEqual((travelling.status, travelling.shipment_status), ("accepted", "Пътува по линия"))

    @mock.patch.dict("os.environ", DEMO)
    def test_completed_orders_are_not_checked_again(self):
        self.pending_order(status="completed", shipment_number="111")
        with mock.patch("shipping.econt.requests.post", FakeEcont()) as fake:
            self.assertEqual(sync_statuses(), (0, 0))
            self.assertEqual(retry_missing_shipments(), (0, 0))

    def test_customer_sees_tracking(self):
        customer = User.objects.create_user("c@test.com", "Parola123", is_active=True)
        make_order(user=customer, status="accepted", shipment_number="1050000123")
        self.client.force_login(customer)
        r = self.client.get(reverse("account_dashboard"))
        self.assertContains(r, "https://www.econt.com/services/track-shipment/1050000123")
