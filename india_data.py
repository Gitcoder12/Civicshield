"""All-India food venue discovery (OpenStreetMap Overpass) & official 14-digit FSSAI validation.

Replaces hardcoded local claims with live, transparent India-wide venue lookup and
structural FSSAI license verification pointing to official FoSCoS / Hygiene Rating portals.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

OVERPASS_ENDPOINTS: tuple[str, ...] = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)

FOSCOS_PORTAL_URL = "https://foscos.fssai.gov.in/"
HYGIENE_RATING_PORTAL_URL = "https://hygiene.fssai.gov.in/"

# Official 2-digit FSSAI state/UT numeric codes (digits 2-3 of a 14-digit license/registration).
FSSAI_STATE_CODES: dict[str, str] = {
    "01": "Jammu & Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi (NCT)",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "25": "Daman & Diu",
    "26": "Dadra & Nagar Haveli",
    "27": "Maharashtra",
    "28": "Andhra Pradesh",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman & Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh (New)",
    "38": "Ladakh",
}

# Major Indian cities across all regions with verified WGS84 center coordinates.
INDIA_CITIES: dict[str, dict[str, Any]] = {
    "hyderabad": {"city": "Hyderabad", "state": "Telangana", "lat": 17.3850, "lon": 78.4867},
    "bengaluru": {"city": "Bengaluru", "state": "Karnataka", "lat": 12.9716, "lon": 77.5946},
    "mumbai": {"city": "Mumbai", "state": "Maharashtra", "lat": 19.0760, "lon": 72.8777},
    "delhi": {"city": "New Delhi", "state": "Delhi (NCT)", "lat": 28.6139, "lon": 77.2090},
    "chennai": {"city": "Chennai", "state": "Tamil Nadu", "lat": 13.0827, "lon": 80.2707},
    "kolkata": {"city": "Kolkata", "state": "West Bengal", "lat": 22.5726, "lon": 88.3639},
    "pune": {"city": "Pune", "state": "Maharashtra", "lat": 18.5204, "lon": 73.8567},
    "ahmedabad": {"city": "Ahmedabad", "state": "Gujarat", "lat": 23.0225, "lon": 72.5714},
    "jaipur": {"city": "Jaipur", "state": "Rajasthan", "lat": 26.9124, "lon": 75.7873},
    "lucknow": {"city": "Lucknow", "state": "Uttar Pradesh", "lat": 26.8467, "lon": 80.9462},
    "kochi": {"city": "Kochi", "state": "Kerala", "lat": 9.9312, "lon": 76.2673},
    "chandigarh": {"city": "Chandigarh", "state": "Chandigarh", "lat": 30.7333, "lon": 76.7794},
    "indore": {"city": "Indore", "state": "Madhya Pradesh", "lat": 22.7196, "lon": 75.8577},
    "patna": {"city": "Patna", "state": "Bihar", "lat": 25.5941, "lon": 85.1376},
    "bhubaneswar": {"city": "Bhubaneswar", "state": "Odisha", "lat": 20.2961, "lon": 85.8245},
    "guwahati": {"city": "Guwahati", "state": "Assam", "lat": 26.1445, "lon": 91.7362},
    "visakhapatnam": {
        "city": "Visakhapatnam",
        "state": "Andhra Pradesh",
        "lat": 17.6868,
        "lon": 83.2185,
    },
    "coimbatore": {"city": "Coimbatore", "state": "Tamil Nadu", "lat": 11.0168, "lon": 76.9558},
    "nagpur": {"city": "Nagpur", "state": "Maharashtra", "lat": 21.1458, "lon": 79.0882},
    "surat": {"city": "Surat", "state": "Gujarat", "lat": 21.1702, "lon": 72.8311},
    "bhopal": {"city": "Bhopal", "state": "Madhya Pradesh", "lat": 23.2599, "lon": 77.4126},
    "thiruvananthapuram": {
        "city": "Thiruvananthapuram",
        "state": "Kerala",
        "lat": 8.5241,
        "lon": 76.9366,
    },
}

_FSSAI_DIGITS_RE = re.compile(r"^\d{14}$")
_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CACHE_TTL_SECONDS = 300.0


@dataclass(frozen=True)
class FssaiValidationResult:
    license_number: str
    format_valid: bool
    category: str | None
    state_code: str | None
    state_name: str | None
    registration_year: int | None
    portal_url: str
    hygiene_portal_url: str
    note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "license_number": self.license_number,
            "format_valid": self.format_valid,
            "category": self.category,
            "state_code": self.state_code,
            "state_name": self.state_name,
            "registration_year": self.registration_year,
            "portal_url": self.portal_url,
            "hygiene_portal_url": self.hygiene_portal_url,
            "note": self.note,
        }


def validate_fssai_license(raw_license: str | None) -> FssaiValidationResult:
    """Validate structural compliance of a 14-digit Indian FSSAI license/registration number."""
    cleaned = re.sub(r"[\s-]+", "", (raw_license or "").strip())
    if not _FSSAI_DIGITS_RE.match(cleaned):
        return FssaiValidationResult(
            license_number=cleaned,
            format_valid=False,
            category=None,
            state_code=None,
            state_name=None,
            registration_year=None,
            portal_url=FOSCOS_PORTAL_URL,
            hygiene_portal_url=HYGIENE_RATING_PORTAL_URL,
            note="FSSAI numbers must be exactly 14 numeric digits.",
        )

    cat_digit = cleaned[0]
    category_map = {
        "1": "Central / State License",
        "2": "Basic Registration (Petty FBO)",
        "3": "State License",
    }
    category = category_map.get(cat_digit)
    state_code = cleaned[1:3]
    state_name = FSSAI_STATE_CODES.get(state_code)
    year_two = int(cleaned[3:5])
    reg_year = 2000 + year_two

    if category is None:
        return FssaiValidationResult(
            license_number=cleaned,
            format_valid=False,
            category=None,
            state_code=state_code,
            state_name=state_name,
            registration_year=reg_year,
            portal_url=FOSCOS_PORTAL_URL,
            hygiene_portal_url=HYGIENE_RATING_PORTAL_URL,
            note=f"Invalid leading category digit '{cat_digit}' (expected 1, 2, or 3).",
        )

    if state_name is None:
        return FssaiValidationResult(
            license_number=cleaned,
            format_valid=False,
            category=category,
            state_code=state_code,
            state_name=None,
            registration_year=reg_year,
            portal_url=FOSCOS_PORTAL_URL,
            hygiene_portal_url=HYGIENE_RATING_PORTAL_URL,
            note=f"Unknown Indian FSSAI state/UT code '{state_code}'.",
        )

    if not (2006 <= reg_year <= 2035):
        return FssaiValidationResult(
            license_number=cleaned,
            format_valid=False,
            category=category,
            state_code=state_code,
            state_name=state_name,
            registration_year=reg_year,
            portal_url=FOSCOS_PORTAL_URL,
            hygiene_portal_url=HYGIENE_RATING_PORTAL_URL,
            note=f"Registration year {reg_year} is outside valid FSSAI Act range (2006+).",
        )

    return FssaiValidationResult(
        license_number=cleaned,
        format_valid=True,
        category=category,
        state_code=state_code,
        state_name=state_name,
        registration_year=reg_year,
        portal_url=FOSCOS_PORTAL_URL,
        hygiene_portal_url=HYGIENE_RATING_PORTAL_URL,
        note=(
            "Format valid. Verify active expiry status directly on the official "
            "FSSAI FoSCoS portal."
        ),
    )


def list_india_cities() -> list[dict[str, Any]]:
    """Return sorted All-India city directory for live venue lookups."""
    return [
        {"slug": slug, **meta}
        for slug, meta in sorted(INDIA_CITIES.items(), key=lambda kv: kv[1]["city"])
    ]


def _normalize_osm_element(
    elem: dict[str, Any], *, city_name: str, state_name: str
) -> dict[str, Any] | None:
    tags = elem.get("tags") or {}
    name = str(tags.get("name", "")).strip()
    if not name:
        return None

    lat = elem.get("lat")
    lon = elem.get("lon")
    if lat is None or lon is None:
        center = elem.get("center") or {}
        lat = center.get("lat")
        lon = center.get("lon")
    if lat is None or lon is None:
        return None

    amenity = str(tags.get("amenity") or tags.get("shop") or "restaurant").lower()
    venue_type = {
        "restaurant": "Restaurant",
        "fast_food": "Fast Food",
        "cafe": "Cafe",
        "bakery": "Bakery",
        "food_court": "Food Court",
        "ice_cream": "Sweet Shop",
    }.get(amenity, "Restaurant")

    cuisine = str(tags.get("cuisine", "Multi-cuisine")).replace(";", ", ").replace("_", " ").title()
    area = (
        str(
            tags.get("addr:suburb")
            or tags.get("addr:neighbourhood")
            or tags.get("addr:city")
            or city_name
        ).strip()
        or city_name
    )
    osm_id = f"osm-{elem.get('type', 'node')}-{elem.get('id')}"

    return {
        "id": int(elem.get("id", 0)),
        "venue_uid": osm_id,
        "name": name,
        "city": city_name,
        "state": state_name,
        "area": area,
        "cuisine": cuisine,
        "type": venue_type,
        "lat": round(float(lat), 6),
        "lon": round(float(lon), 6),
        "fssai_license": None,
        "license_status": "Unverified (Check FoSCoS)",
        "last_inspection": "No Official Record Synced",
        "base_score": None,
        "adulteration_flag": False,
        "source": "openstreetmap_overpass_live",
        "foscos_lookup_url": FOSCOS_PORTAL_URL,
    }


def search_india_venues_live(
    city: str = "hyderabad",
    *,
    query: str = "",
    lat: float | None = None,
    lon: float | None = None,
    radius_m: int = 3500,
    limit: int = 40,
    timeout: float = 12.0,
) -> dict[str, Any]:
    """Fetch real food venues anywhere in India via OpenStreetMap Overpass API (read-only)."""
    city_key = city.strip().lower()
    city_meta = INDIA_CITIES.get(city_key)
    if lat is None or lon is None:
        if city_meta is None:
            raise ValueError(
                f"Unknown city '{city}'. Pass lat/lon or pick one of: "
                f"{', '.join(sorted(INDIA_CITIES))}"
            )
        lat = float(city_meta["lat"])
        lon = float(city_meta["lon"])
        city_name = str(city_meta["city"])
        state_name = str(city_meta["state"])
    else:
        if not (6.0 <= lat <= 38.0 and 68.0 <= lon <= 98.0):
            raise ValueError("Coordinates must fall within India bounds (lat 6..38, lon 68..98).")
        city_name = city_meta["city"] if city_meta else city.strip().title() or "Custom Location"
        state_name = city_meta["state"] if city_meta else "India"

    bounded_radius = max(500, min(10000, int(radius_m)))
    bounded_limit = max(1, min(100, int(limit)))
    cache_key = f"{round(lat, 3)}:{round(lon, 3)}:{bounded_radius}"

    now = time.monotonic()
    cached = _CACHE.get(cache_key)
    venues: list[dict[str, Any]] | None = None
    source_status = "live_overpass"
    if cached is not None and (now - cached[0]) < _CACHE_TTL_SECONDS:
        venues = cached[1]
        source_status = "cached_overpass"

    if venues is None:
        overpass_ql = (
            f"[out:json][timeout:10];"
            f"("
            f'node["amenity"~"^(restaurant|fast_food|cafe|food_court)$"]'
            f"(around:{bounded_radius},{lat},{lon});"
            f'node["shop"="bakery"](around:{bounded_radius},{lat},{lon});'
            f");"
            f"out center {bounded_limit};"
        )
        encoded = urllib.parse.urlencode({"data": overpass_ql}).encode("utf-8")
        last_error: str | None = None
        for endpoint in OVERPASS_ENDPOINTS:
            req = urllib.request.Request(
                endpoint,
                data=encoded,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "CivicShield-India/2.0 (food-safety-transparency)",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    payload = json.loads(resp.read(2_000_000).decode("utf-8"))
                parsed: list[dict[str, Any]] = []
                for elem in payload.get("elements", []):
                    item = _normalize_osm_element(elem, city_name=city_name, state_name=state_name)
                    if item is not None:
                        parsed.append(item)
                venues = parsed
                _CACHE[cache_key] = (now, venues)
                last_error = None
                break
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                last_error = str(exc)

        if venues is None:
            return {
                "city": city_name,
                "state": state_name,
                "lat": lat,
                "lon": lon,
                "radius_m": bounded_radius,
                "source": "unavailable",
                "error": last_error or "Overpass API unavailable",
                "count": 0,
                "venues": [],
            }

    q = query.strip().lower()
    filtered = [
        v
        for v in venues
        if not q
        or q in f"{v['name']} {v['area']} {v['cuisine']} {v['type']}".lower()
    ][:bounded_limit]

    return {
        "city": city_name,
        "state": state_name,
        "lat": lat,
        "lon": lon,
        "radius_m": bounded_radius,
        "source": source_status,
        "count": len(filtered),
        "venues": filtered,
    }
