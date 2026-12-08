"""
Delivery distance helpers: Nominatim geocoding + road distance (OSRM).

Delivery requires BOTH:
  1) the address matches an outlet's delivery_areas (one name per line), and
  2) road distance to that outlet's pin is ≤ DELIVERY_RADIUS_KM.

Haversine only skips outlets that are already too far as the crow flies.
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
_ROUTE_CACHE_TTL = 60 * 60 * 24
_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
_OSRM_URL = "https://router.project-osrm.org/route/v1/driving"
_UA = "StalloFoodDelivery/1.0 (stallofood.com; orders@stallofood.com)"

# Floor / office noise OSM almost never knows; strip so "Mirpur-10" etc. can match.
_FLOOR_RE = re.compile(
    r"(?i)\b("
    r"\d+(?:st|nd|rd|th)?\s*floor|floor\s*\d+|level\s*\d+|l\d+|"
    r"apt\.?\s*\d+|apartment\s*\d+|suite\s*\d+|room\s*\d+|"
    r"flat[-\s]?[a-z0-9]+|tower\s*\d+|operation\s+hub"
    r")\b[,\s]*"
)
_AREA_RE = re.compile(
    r"(?i)\b("
    r"mirpur[-\s]?\d*|dhanmondi|gulshan[-\s]?\d*|banani|uttara|mohammadpur|"
    r"mogbazar|khilgaon|aftab\s*nagar|bosila|lalmatia|shyamoli|farmgate|"
    r"uttar\s*badda|madhya\s*badda|dakshin\s*badda|badda|"
    r"shahjadpur|shahjatpur|motijheel|wari|old\s+dhaka|bashundhara|tejturi\s*bazar|"
    r"pallabi|rupnagar|eastern\s+housing|monipur|kazipara|shewrapara|"
    r"agargaon|cantonment|mohakhali|rampura|malibagh|bailey\s+road|"
    r"asad\s+gate|asad\s+avenue|"
    r"bti\s+premier\s+plaza|premier\s+plaza"
    r")\b"
)
# Glued / misspelled locality spellings people type without spaces.
_SPELLING_FIXES = (
    (re.compile(r"(?i)uttarbadda"), "uttar badda"),
    (re.compile(r"(?i)madhyabadda"), "madhya badda"),
    (re.compile(r"(?i)dakshinbadda"), "dakshin badda"),
    (re.compile(r"(?i)shahjatpur"), "shahjadpur"),
    (re.compile(r"(?i)aftabnagar"), "aftab nagar"),
    (re.compile(r"(?i)asadgate"), "asad gate"),
    (re.compile(r"(?i)asadavenue"), "asad avenue"),
)
# House / road / block labels are noise for OSM — keep area words instead.
_STRUCT_PART_RE = re.compile(
    r"(?i)^(house|road|rd\.?|block|plot|flat|holding|sector|lane|ln\.?|avenue|ave\.?)\b"
)
# Landmarks after · / bullet / pipe often break geocoding.
_LANDMARK_SPLIT_RE = re.compile(r"\s*[·•|—–]\s*")


def _normalize_spelling(text: str) -> str:
    out = text
    for pattern, repl in _SPELLING_FIXES:
        out = pattern.sub(repl, out)
    return out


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
    return float(getattr(settings, "DELIVERY_RADIUS_KM", 4))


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
    like Rupnagar / Mirpur — so we strip floors, landmarks after ·, and retry
    with simpler / area-only forms.
    """
    raw = re.sub(r"\s+", " ", (address or "").strip())
    raw = _normalize_spelling(raw)
    # "… Rupnagar, Eastern Housing · ARSA Lodge" → drop the lodge landmark.
    without_landmark = _LANDMARK_SPLIT_RE.split(raw, maxsplit=1)[0].strip(" ,")
    cleaned = _FLOOR_RE.sub("", without_landmark)
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,")
    cleaned = _normalize_spelling(cleaned)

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

    # Prefer simpler queries first — OSM rarely knows floors / lodge names.
    for area in _AREA_RE.finditer(cleaned or without_landmark or raw):
        add(_with_dhaka(area.group(0)))

    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    # Locality parts from the end (skip "House:131", "Road:W/2", "Block:D").
    place_parts = [p for p in parts if not _STRUCT_PART_RE.match(p)]
    for p in reversed(place_parts):
        add(_with_dhaka(p))
    if len(place_parts) >= 2:
        add(_with_dhaka(", ".join(place_parts[-2:])))
    if len(parts) >= 2:
        add(_with_dhaka(parts[-1]))
        add(_with_dhaka(", ".join(parts[-2:])))
    elif len(parts) == 1:
        add(_with_dhaka(parts[0]))

    if cleaned and cleaned.lower() != raw.lower():
        add(_with_dhaka(cleaned))
        add(cleaned)
    if without_landmark and without_landmark.lower() != raw.lower():
        add(_with_dhaka(without_landmark))
    add(_with_dhaka(raw))
    add(raw)

    return out[:8]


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
        headers={"User-Agent": _UA, "Accept": "application/json"},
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

    cache_key = f"geocode:v5:{query.lower()}"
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


def road_distance_km(a: LatLng, b: LatLng) -> float | None:
    """
    Driving distance in km via public OSRM. Returns None if routing fails.
    Cached by rounded coordinates so checkout retries stay fast.
    """
    # 5 dp ≈ 1 m — enough for cache hits without exploding keys.
    key = (
        f"route:v1:{a.lat:.5f},{a.lng:.5f}:{b.lat:.5f},{b.lng:.5f}"
    )
    cached = cache.get(key)
    if cached is not None:
        return float(cached) if cached != "" else None

    # OSRM wants lon,lat
    path = f"{a.lng:.6f},{a.lat:.6f};{b.lng:.6f},{b.lat:.6f}"
    url = f"{_OSRM_URL}/{path}?overview=false"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": _UA, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
        logger.warning("OSRM route failed: %s", exc)
        cache.set(key, "", 60)  # short negative cache
        return None

    if data.get("code") != "Ok" or not data.get("routes"):
        cache.set(key, "", 60)
        return None
    try:
        km = float(data["routes"][0]["distance"]) / 1000.0
    except (KeyError, TypeError, ValueError, IndexError):
        cache.set(key, "", 60)
        return None

    km = round(km, 2)
    cache.set(key, km, _ROUTE_CACHE_TTL)
    return km


def delivery_distance_km(a: LatLng, b: LatLng) -> float | None:
    """
    Distance used for the delivery radius: prefer road km; if routing is down,
    use a conservative 1.5× straight-line estimate (roads are rarely shorter).
    """
    road = road_distance_km(a, b)
    if road is not None:
        return road
    return round(haversine_km(a, b) * 1.5, 2)


def normalize_match_text(text: str) -> str:
    """Lowercase, spelling fixes, hyphens → spaces — for area substring matching."""
    t = _normalize_spelling(text or "")
    t = t.lower()
    t = re.sub(r"[-_/·•|]+", " ", t)
    t = re.sub(r"[^\w\s]", " ", t, flags=re.UNICODE)
    return re.sub(r"\s+", " ", t).strip()


def area_matches_address(area: str, address_norm: str) -> bool:
    a = normalize_match_text(area)
    if len(a) < 2 or not address_norm:
        return False
    # Short labels (e.g. "A Block") need word boundaries to avoid noise.
    if len(a) <= 5:
        return re.search(rf"(?<!\w){re.escape(a)}(?!\w)", address_norm) is not None
    return a in address_norm


def matched_delivery_area(outlet, address: str) -> str | None:
    """Longest matching delivery area line for this outlet, or None."""
    areas = getattr(outlet, "delivery_area_list", lambda: [])()
    if not areas:
        return None
    address_norm = normalize_match_text(address)
    hits = [area for area in areas if area_matches_address(area, address_norm)]
    if not hits:
        return None
    hits.sort(key=lambda s: len(normalize_match_text(s)), reverse=True)
    return hits[0]


def nearest_outlet_within_radius(address: str, *, radius_km: float | None = None):
    """
    Geocode `address` and find the nearest active outlet that:
      - has a delivery_areas text match, and
      - is within driving radius of the customer pin.

    Returns (outlet, distance_km) or (None, None).
    """
    from .models import Outlet

    point = geocode_address(address)
    if point is None:
        return None, None

    limit = delivery_radius_km() if radius_km is None else float(radius_km)
    best = None
    best_km = None
    qs = Outlet.objects.filter(is_active=True).exclude(latitude__isnull=True).exclude(longitude__isnull=True)
    for outlet in qs:
        if matched_delivery_area(outlet, address) is None:
            continue
        op = outlet_point(outlet)
        if op is None:
            continue
        # Road distance is never shorter than crow-flies — skip hopeless outlets.
        if haversine_km(point, op) > limit:
            continue
        km = delivery_distance_km(point, op)
        if km is None:
            continue
        if km <= limit and (best_km is None or km < best_km):
            best = outlet
            best_km = km
    if best is None:
        return None, None
    return best, round(best_km, 2)


def delivery_reject_message(address: str, *, radius_km: float | None = None) -> str:
    """
    Human message when delivery is not allowed (address was already geocodable).
    Distinguishes “not in our area list” vs “too far by road” vs “outlet pin missing”.
    """
    from .models import Outlet

    limit = delivery_radius_km() if radius_km is None else float(radius_km)
    point = geocode_address(address)

    area_hits = []
    area_hits_with_pin = []
    for outlet in Outlet.objects.filter(is_active=True):
        if matched_delivery_area(outlet, address) is None:
            continue
        area_hits.append(outlet)
        if outlet.has_coordinates:
            area_hits_with_pin.append(outlet)

    if not area_hits:
        return (
            "Sorry, that address is outside our delivery areas. "
            "Please choose takeaway, or use an address in one of our listed neighbourhoods."
        )

    if not area_hits_with_pin:
        return "Delivery is temporarily unavailable for that area. Please choose takeaway, or call us to order."

    if point is None:
        return "We couldn't find that address. Add more detail, or choose takeaway."

    # Area matched but every pinned hit was outside the road radius (or routing failed).
    return (
        f"Sorry, we only deliver within {limit:g} km of our outlets in that area. "
        "Please choose takeaway, or use an address closer to a branch."
    )


_COORD_QUANT = Decimal("0.000001")  # 6 dp ≈ 0.1 m — enough for delivery radius


def parse_coord(value) -> Decimal | None:
    """Parse a form/API latitude or longitude; blank → None. Rounds long GPS pastes to 6 dp."""
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value)).quantize(_COORD_QUANT)
    except Exception:
        return None
