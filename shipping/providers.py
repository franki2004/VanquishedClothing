"""Download office/locker lists from the couriers.

BOX NOW publishes its lockers as a public JSON file. Econt's office list needs
an API login: with ECONT_USERNAME/ECONT_PASSWORD set we use your account on the
live API, otherwise Econt's public demo account (good enough for development).
"""
import os
from decimal import Decimal, InvalidOperation

import requests

from .models import BOXNOW, ECONT, PickupPoint

TIMEOUT = 60

BOXNOW_LOCATIONS_URL = os.getenv(
    "BOXNOW_LOCATIONS_URL", "https://locationapi-production.boxnow.bg/v1/apms_bg-BG.json"
)
ECONT_LIVE_URL = "https://ee.econt.com/services"
ECONT_DEMO_URL = "https://demo.econt.com/ee/services"
ECONT_DEMO_LOGIN = ("iasp-dev", "1Asp-dev")


class ProviderError(Exception):
    pass


def _decimal(value):
    try:
        return Decimal(str(value)).quantize(Decimal("0.000001")) if value not in (None, "") else None
    except (InvalidOperation, ValueError):
        return None


def fetch_boxnow():
    try:
        resp = requests.get(BOXNOW_LOCATIONS_URL, timeout=TIMEOUT)
        resp.raise_for_status()
        rows = resp.json().get("data") or []
    except (requests.RequestException, ValueError) as exc:
        raise ProviderError(f"BOX NOW list could not be downloaded: {exc}") from exc

    points = []
    for row in rows:
        if row.get("type") not in (None, "apm") or not row.get("id"):
            continue
        # "only-delivery" lockers can receive parcels, they just can't be used to send them
        if row.get("state") not in ("boxnow-ready", "only-delivery"):
            continue
        points.append({
            "external_id": str(row["id"]),
            "kind": PickupPoint.LOCKER,
            "name": (row.get("name") or row.get("title") or "").strip(),
            "city": " ".join((row.get("addressLine2") or "").split()),
            "postal_code": (row.get("postalCode") or "").strip().lstrip("-"),
            "address": (row.get("addressLine1") or "").strip(),
            "latitude": _decimal(row.get("lat")),
            "longitude": _decimal(row.get("lng")),
        })
    return points


def econt_connection():
    username, password = os.getenv("ECONT_USERNAME"), os.getenv("ECONT_PASSWORD")
    if username and password:
        return os.getenv("ECONT_API_URL", ECONT_LIVE_URL), (username, password)
    return ECONT_DEMO_URL, ECONT_DEMO_LOGIN


def fetch_econt():
    base_url, auth = econt_connection()
    try:
        resp = requests.post(
            f"{base_url}/Nomenclatures/NomenclaturesService.getOffices.json",
            json={"countryCode": "BGR"},
            auth=auth,
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        rows = resp.json().get("offices") or []
    except (requests.RequestException, ValueError) as exc:
        raise ProviderError(f"Econt office list could not be downloaded: {exc}") from exc

    points = []
    for row in rows:
        address = row.get("address") or {}
        city = address.get("city") or {}
        location = address.get("location") or {}
        code = row.get("code") or row.get("id")
        if not code or not city.get("name"):
            continue
        points.append({
            # The office code is what Econt asks for when creating a shipment
            "external_id": str(code),
            "kind": PickupPoint.LOCKER if row.get("isAPS") else PickupPoint.OFFICE,
            "name": (row.get("name") or "").strip(),
            "city": city.get("name", "").strip(),
            "postal_code": str(city.get("postCode") or "").strip(),
            "address": (address.get("fullAddress") or "").strip(),
            "latitude": _decimal(location.get("latitude")),
            "longitude": _decimal(location.get("longitude")),
        })
    return points


FETCHERS = {ECONT: fetch_econt, BOXNOW: fetch_boxnow}


def sync(provider):
    """Replace the stored list for `provider`. Returns (created, updated, deactivated)."""
    from django.db import transaction

    points = FETCHERS[provider]()
    if not points:
        # Never wipe the list because of an empty or broken response
        raise ProviderError(f"{provider} returned no offices/lockers - keeping the current list.")

    existing = {p.external_id: p for p in PickupPoint.objects.filter(provider=provider)}
    created = updated = 0
    seen = set()
    with transaction.atomic():
        for data in points:
            seen.add(data["external_id"])
            point = existing.get(data["external_id"])
            if point is None:
                PickupPoint.objects.create(provider=provider, is_active=True, **data)
                created += 1
                continue
            changed = not point.is_active or any(getattr(point, k) != v for k, v in data.items())
            if changed:
                for key, value in data.items():
                    setattr(point, key, value)
                point.is_active = True
                point.save()
                updated += 1
        deactivated = (
            PickupPoint.objects.filter(provider=provider, is_active=True)
            .exclude(external_id__in=seen)
            .update(is_active=False)
        )
    return created, updated, deactivated
