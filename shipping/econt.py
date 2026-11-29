"""Econt shipments: create labels, cancel them and read their status.

Shipments are only created when ECONT_USERNAME/ECONT_PASSWORD are set (your
account, real parcels) or ECONT_USE_DEMO=true (Econt's demo system, test
parcels). Without either, accepting an order works exactly as before.
"""
import os
from datetime import datetime, timezone as dt_timezone

import requests
from django.utils.dateparse import parse_datetime

LIVE_URL = "https://ee.econt.com/services"
DEMO_URL = "https://demo.econt.com/ee/services"
DEMO_LOGIN = ("iasp-dev", "1Asp-dev")
TRACKING_URL = "https://www.econt.com/services/track-shipment/{}"

ECONT_METHODS = ("econt_office", "econt_address")
# shortDeliveryStatus Econt uses once the customer has the parcel
DELIVERED_STATUSES = {"Доставена", "Delivered"}

CREATE_TIMEOUT = 15
TIMEOUT = 30


class EcontError(Exception):
    pass


def _env_true(name):
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes")


def connection():
    """Returns (base_url, (username, password), is_demo)."""
    username, password = os.getenv("ECONT_USERNAME"), os.getenv("ECONT_PASSWORD")
    if username and password:
        return os.getenv("ECONT_API_URL", LIVE_URL), (username, password), False
    return DEMO_URL, DEMO_LOGIN, True


def shipments_enabled():
    username, password = os.getenv("ECONT_USERNAME"), os.getenv("ECONT_PASSWORD")
    return bool(username and password) or _env_true("ECONT_USE_DEMO")


def tracking_url(shipment_number):
    return TRACKING_URL.format(shipment_number)


def _error_text(error):
    if not isinstance(error, dict):
        return ""
    parts = [error.get("message") or ""]
    parts += [_error_text(inner) for inner in error.get("innerErrors") or []]
    return " ".join(p.strip() for p in parts if p and p.strip())


def call(method, payload, timeout=TIMEOUT):
    base_url, auth, _ = connection()
    try:
        resp = requests.post(f"{base_url}/{method}.json", json=payload, auth=auth, timeout=timeout)
    except requests.RequestException as exc:
        raise EcontError(f"Econt couldn't be reached: {exc}") from exc
    if resp.status_code == 401:
        raise EcontError("Econt rejected the username or password.")
    try:
        data = resp.json()
    except ValueError as exc:
        raise EcontError(f"Econt sent an unexpected answer (HTTP {resp.status_code}).") from exc
    if resp.status_code != 200:
        raise EcontError(_error_text(data) or f"Econt returned HTTP {resp.status_code}.")
    return data


def sender():
    _, _, is_demo = connection()
    name = os.getenv("ECONT_SENDER_NAME", "Vanquished Clothing")
    phone = os.getenv("ECONT_SENDER_PHONE") or ("0888000000" if is_demo else "")
    office = os.getenv("ECONT_SENDER_OFFICE_CODE") or ("1000" if is_demo else "")
    if not phone or not office:
        raise EcontError("Set ECONT_SENDER_PHONE and ECONT_SENDER_OFFICE_CODE (the office you hand parcels to).")
    return {"name": name, "phone": phone, "office": office}


def build_label(order):
    shop = sender()
    receiver = {"name": order.full_name, "phones": [order.phone]}
    if order.email:
        receiver["email"] = order.email

    label = {
        "senderClient": {"name": shop["name"], "phones": [shop["phone"]]},
        "senderOfficeCode": shop["office"],
        "receiverClient": receiver,
        "packCount": 1,
        "shipmentType": "pack",
        "weight": float(os.getenv("ECONT_PARCEL_WEIGHT_KG", "1")),
        "shipmentDescription": f"Дрехи, поръчка #{order.id}",
        "orderNumber": str(order.id),
        # The customer already paid us for delivery, so the shop pays Econt
        "paymentSenderMethod": os.getenv("ECONT_SENDER_PAYMENT_METHOD", "cash"),
    }
    if order.delivery_method == "econt_office":
        label["receiverOfficeCode"] = order.pickup_point_id
    else:
        label["receiverAddress"] = {
            "city": {"name": order.city, "postCode": order.postal_code},
            "fullAddress": order.street,
        }
    if order.payment_method == "cod":
        label["services"] = {"cdAmount": float(order.total), "cdType": "get", "cdCurrency": "EUR"}
    return label


def create_label(order, mode="create"):
    """Returns Econt's label dict (shipmentNumber, pdfURL, ...)."""
    data = call("Shipments/LabelService.createLabel", {"label": build_label(order), "mode": mode},
                timeout=CREATE_TIMEOUT)
    label = data.get("label") or {}
    if mode == "create" and not label.get("shipmentNumber"):
        raise EcontError(_error_text(data) or "Econt didn't return a shipment number.")
    return label


def delete_labels(numbers):
    return call("Shipments/LabelService.deleteLabels", {"shipmentNumbers": list(numbers)})


def get_statuses(numbers):
    """Returns {shipment_number: status dict}. Unknown numbers are left out."""
    result = {}
    numbers = list(numbers)
    for start in range(0, len(numbers), 50):
        data = call("Shipments/ShipmentService.getShipmentStatuses",
                    {"shipmentNumbers": numbers[start:start + 50]})
        for row in data.get("shipmentStatuses") or []:
            status = row.get("status") if isinstance(row, dict) else None
            if isinstance(status, dict) and status.get("shipmentNumber"):
                result[str(status["shipmentNumber"])] = status
    return result


def is_delivered(status):
    return (status.get("shortDeliveryStatus") in DELIVERED_STATUSES
            or status.get("shortDeliveryStatusEn") in DELIVERED_STATUSES)


def status_text(status):
    return status.get("shortDeliveryStatus") or status.get("shortDeliveryStatusEn") or ""


def parse_time(value):
    """Econt sends times as milliseconds since 1970 or as ISO strings."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, tz=dt_timezone.utc)
    return parse_datetime(str(value))
