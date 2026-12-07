"""
Delivery distance helpers: Haversine km + Nominatim geocoding.

Outlets need latitude/longitude set in admin. Customer addresses are geocoded
server-side so delivery can be limited to DELIVERY_RADIUS_KM of an outlet.
"""

from __future__ import annotations

import json
import logging
import math
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from typing import NamedTuple

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

_EARTH_KM = 6371.0
_GEOCODE_CACHE_TTL = 60 * 60 * 24  # 24h
_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"


class LatLng(NamedTuple):
    lat: float
    lng: float


def haversine_km(a: LatLng, b: LatLng) -> float:
    """Great-circle distance between two points in kilometres."""
    lat1, lon1 = math.radians(a.lat), math.radians(a.lng)
    lat2, lon2 = math.radians(b.lat), math.radians(b.lng)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * _EARTH_KM * math.asin(min(1.0, math.sqrt(h)))


def delivery_radius_km() -> float:
    return float(getattr(settings, "DELIVERY_RADIUS_KM", 3))


def geocode_address(address: str) -> LatLng | None:
    """
    Resolve a free-text address to coordinates via OpenStreetMap Nominatim.
    Returns None when the address cannot be found or the service is unreachable.
    """
    query = (address or "").strip()
    if len(query) < 8:
        return None

    cache_key = f"geocode:v1:{query.lower()}"
    cached = cache.get(cache_key)
    if cached is not None:
        if cached == "":
            return None
        return LatLng(float(cached["lat"]), float(cached["lng"]))

    params = urllib.parse.urlencode(
        {
            "q": query,
            "format": "json",
            "limit": 1,
            "countrycodes": "bd",
        }
    )
    req = urllib.request.Request(
        f"{_NOMINATIM_URL}?{params}",
        headers={
            "User-Agent": "StalloFoodDelivery/1.0 (stallofood.com; orders@stallofood.com)",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("utf-8")
        data = json.loads(raw)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
        logger.warning("Geocode failed for %r: %s", query[:80], exc)
        return None

    if not data:
        cache.set(cache_key, "", _GEOCODE_CACHE_TTL)
        return None

    try:
        point = LatLng(float(data[0]["lat"]), float(data[0]["lon"]))
    except (KeyError, TypeError, ValueError):
        return None

    cache.set(cache_key, {"lat": point.lat, "lng": point.lng}, _GEOCODE_CACHE_TTL)
    return point


def outlet_point(outlet) -> LatLng | None:
    if not getattr(outlet, "has_coordinates", False):
        return None
    try:
        return LatLng(float(outlet.latitude), float(outlet.longitude))
    except (TypeError, ValueError):
        return None


def nearest_outlet_within_radius(address: str, *, radius_km: float | None = None):
    """
    Geocode `address` and find the nearest active outlet with coordinates within radius.

    Returns (outlet, distance_km) or (None, None).
    """
    from .models import Outlet

    point = geocode_address(address)
    if point is None:
        return None, None

    limit = delivery_radius_km() if radius_km is None else float(radius_km)
    best = None
    best_km = None
    for outlet in Outlet.objects.filter(is_active=True).exclude(latitude__isnull=True).exclude(longitude__isnull=True):
        op = outlet_point(outlet)
        if op is None:
            continue
        km = haversine_km(point, op)
        if km <= limit and (best_km is None or km < best_km):
            best = outlet
            best_km = km
    if best is None:
        return None, None
    return best, round(best_km, 2)


_COORD_QUANT = Decimal("0.000001")  # 6 dp ≈ 0.1 m — enough for delivery radius


def parse_coord(value) -> Decimal | None:
    """Parse a form/API latitude or longitude; blank → None. Rounds long GPS pastes to 6 dp."""
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value)).quantize(_COORD_QUANT)
    except Exception:
        return None
