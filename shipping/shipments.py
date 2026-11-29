"""Ties Econt shipments to orders: create on accept, follow status until delivered."""
import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import econt

logger = logging.getLogger(__name__)

# Accepted orders older than this are left alone by the automatic retry
RETRY_DAYS = 7


def needs_shipment(order):
    return order.is_econt and order.status == "accepted" and not order.shipment_number


def create_shipment(order):
    """Create the Econt shipment for an accepted order.

    Returns None on success or when nothing has to be done, else the error text
    (also saved on the order so the admin page can show it).
    """
    from orders.models import Order

    if not order.is_econt or not econt.shipments_enabled():
        return None

    # Lock the row so a double click, the webhook and the hourly job can't
    # create two shipments for the same order
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if not needs_shipment(order):
            return None
        try:
            label = econt.create_label(order)
        except econt.EcontError as exc:
            order.shipment_error = str(exc)[:1000]
            order.save(update_fields=["shipment_error"])
            logger.warning("Econt shipment for order %s failed: %s", order.pk, exc)
            return order.shipment_error

        order.shipment_number = str(label["shipmentNumber"])
        order.shipment_label_url = (label.get("pdfURL") or "")[:500]
        order.shipment_status = econt.status_text(label)
        order.shipment_error = ""
        order.save(update_fields=["shipment_number", "shipment_label_url", "shipment_status", "shipment_error"])
    return None


def retry_missing_shipments():
    """Create shipments that failed earlier (e.g. Econt was down). Returns (created, failed)."""
    from orders.models import Order

    created = failed = 0
    recent = timezone.now() - timedelta(days=RETRY_DAYS)
    for order in Order.objects.filter(
        status="accepted", shipment_number="", created_at__gte=recent,
        delivery_method__in=econt.ECONT_METHODS,
    ):
        if create_shipment(order):
            failed += 1
        else:
            created += 1
    return created, failed


def sync_statuses():
    """Update Econt statuses; delivered orders become completed. Returns (checked, delivered)."""
    from orders.models import Order

    orders = {
        o.shipment_number: o
        for o in Order.objects.filter(
            status="accepted", delivery_method__in=econt.ECONT_METHODS,
        ).exclude(shipment_number="")
    }
    if not orders:
        return 0, 0

    statuses = econt.get_statuses(orders.keys())
    now = timezone.now()
    delivered = 0
    for number, order in orders.items():
        status = statuses.get(number)
        if not status:
            continue
        order.shipment_status = econt.status_text(status)[:100]
        order.shipment_checked_at = now
        fields = ["shipment_status", "shipment_checked_at"]
        if econt.is_delivered(status):
            # Same as the "Mark as delivered" button: starts the 14-day return window
            order.status = "completed"
            order.delivered_at = econt.parse_time(status.get("deliveryTime")) or now
            fields += ["status", "delivered_at"]
            delivered += 1
        order.save(update_fields=fields)
    return len(statuses), delivered
