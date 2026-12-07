"""
Delivery distance helpers: Haversine km + Nominatim geocoding.

Outlets need latitude/longitude set in admin. Customer addresses are geocoded
server-side so delivery can be limited to DELIVERY_RADIUS_KM of an outlet.
"""

from __future__ import annotations

import json
import logging
import math
import re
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

# Floor / office noise OSM almost never knows; strip so "Mirpur-10" etc. can match.
_FLOOR_RE = re.compile(
    r"(?i)\b("
    r"\d+(?:st|nd|rd|th)?\s*floor|floor\s*\d+|level\s*\d+|l\d+|"
    r"apt\.?\s*\d+|apartment\s*\d+|suite\s*\d+|room\s*\d+|"
    r"operation\s+hub"
    r")\b[,\s]*"
)
_AREA_RE = re.compile(
    r"(?i)\b("
    r"mirpur[-\s]?\d+|dhanmondi|gulshan[-\s]?\d*|banani|uttara|mohammadpur|"
    r"mogbazar|khilgaon|aftab\s*nagar|bosila|lalmatia|shyamoli|farmgate|"
    r"badda|motijheel|wari|old\s+dhaka|bashundhara|tejturi\s*bazar"
    r")\b"
)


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


def _with_dhaka(q: str) -> str:
    lower = q.lower()
    if "bangladesh" in lower:
        return q
    if "dhaka" in lower:
        return f"{q}, Bangladesh"
    return f"{q}, Dhaka, Bangladesh"


def _geocode_candidates(address: str) -> list[str]:
    """
    Build fallback queries. OSM often misses building/company names but knows areas
    like Mirpur-10 — so we strip floors and retry with simpler / area-only forms.
    """
    raw = re.sub(r"\s+", " ", (address or "").strip())
    cleaned = _FLOOR_RE.sub("", raw)
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,")

    out: list[str] = []
    seen: set[str] = set()

    def add(q: str) -> None:
        q = re.sub(r"\s+", " ", q).strip(" ,")
        if len(q) < 5:
            return
        key = q.lower()
        if key in seen:
            return
        seen.add(key)
        out.append(q)

    # Prefer simpler queries first — OSM rarely knows floors / office names.
    area = _AREA_RE.search(cleaned or raw)
    if area:
        add(_with_dhaka(area.group(0)))

    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) >= 2:
        add(_with_dhaka(parts[-1]))
        add(_with_dhaka(", ".join(parts[-2:])))
    elif len(parts) == 1:
        add(_with_dhaka(parts[0]))

    if cleaned and cleaned.lower() != raw.lower():
        add(_with_dhaka(cleaned))
        add(cleaned)
    add(_with_dhaka(raw))
    add(raw)

    return out[:6]


def _nominatim_search(query: str) -> LatLng | None:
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
        return None
    try:
        return LatLng(float(data[0]["lat"]), float(data[0]["lon"]))
    except (KeyError, TypeError, ValueError):
        return None


def geocode_address(address: str) -> LatLng | None:
    """
    Resolve a free-text address to coordinates via OpenStreetMap Nominatim.
    Tries cleaned / area fallbacks when the full building string is unknown.
    Returns None when nothing can be found or the service is unreachable.
    """
    query = (address or "").strip()
    if len(query) < 8:
        return None

    cache_key = f"geocode:v2:{query.lower()}"
    cached = cache.get(cache_key)
    if cached is not None:
        if cached == "":
            return None
        return LatLng(float(cached["lat"]), float(cached["lng"]))

    point = None
    for candidate in _geocode_candidates(query):
        point = _nominatim_search(candidate)
        if point is not None:
            logger.info("Geocoded %r via %r", query[:60], candidate[:60])
            break

    if point is None:
        cache.set(cache_key, "", _GEOCODE_CACHE_TTL)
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
