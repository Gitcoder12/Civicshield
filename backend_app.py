"""CivicShield Backend — All-India Food Safety, Personal Blacklist & Ember Bridge API."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

from india_data import (
    FOSCOS_PORTAL_URL,
    HYGIENE_RATING_PORTAL_URL,
    list_india_cities,
    search_india_venues_live,
    validate_fssai_license,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=BASE_DIR, static_url_path="")

_DEFAULT_CORS_ORIGINS = [
    "http://localhost:5000",
    "http://127.0.0.1:5000",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]
_cors_env = os.environ.get("CIVICSHIELD_CORS_ORIGINS", "").strip()
_allowed_origins = (
    [origin.strip() for origin in _cors_env.split(",") if origin.strip()]
    if _cors_env
    else _DEFAULT_CORS_ORIGINS
)
CORS(app, resources={r"/*": {"origins": _allowed_origins}})

HOTELS_FILE = os.path.join(BASE_DIR, "hotels.json")
REPORTS_FILE = os.path.join(BASE_DIR, "reports.json")
BLACKLIST_FILE = os.path.join(BASE_DIR, "blacklist.json")

ALLOWED_BLACKLIST_REASONS = frozenset(
    {
        "stale_food",
        "oily_junk",
        "cold_delivery",
        "unhygienic_kitchen",
        "pests",
        "wrong_item",
        "overpriced_junk",
        "other",
    }
)


def _atomic_write_json(path: str, data: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".cs_tmp_", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def load_hotels() -> list[dict[str, Any]]:
    with open(HOTELS_FILE, encoding="utf-8") as f:
        return list(json.load(f))


def save_hotels(data: list[dict[str, Any]]) -> None:
    _atomic_write_json(HOTELS_FILE, data)


def load_reports() -> list[dict[str, Any]]:
    if not os.path.exists(REPORTS_FILE):
        return []
    with open(REPORTS_FILE, encoding="utf-8") as f:
        return list(json.load(f))


def save_reports(data: list[dict[str, Any]]) -> None:
    _atomic_write_json(REPORTS_FILE, data)


def load_blacklist() -> list[dict[str, Any]]:
    if not os.path.exists(BLACKLIST_FILE):
        return []
    with open(BLACKLIST_FILE, encoding="utf-8") as f:
        return list(json.load(f))


def save_blacklist(data: list[dict[str, Any]]) -> None:
    _atomic_write_json(BLACKLIST_FILE, data)


def _normalize_venue_key(value: str) -> str:
    return " ".join(value.strip().lower().split())


def calculate_score(base_score: float, checklist: dict[str, Any]) -> int:
    """Recalculate hygiene score from checklist deductions (bounded to 0..100)."""
    deductions = 0

    # Customer report deductions
    if not checklist.get("clean_dining_area", True):
        deductions += 8
    if not checklist.get("staff_hygiene", True):
        deductions += 10
    if not checklist.get("food_freshness", True):
        deductions += 12
    if checklist.get("bad_smell", False):
        deductions += 8
    if checklist.get("pests_seen", False):
        deductions += 15
    if checklist.get("dirty_utensils", False):
        deductions += 10
    if checklist.get("food_adulteration", False):
        deductions += 20

    # Inspector audit deductions
    if not checklist.get("food_storage_safe", True):
        deductions += 10
    if not checklist.get("temperature_control", True):
        deductions += 10
    if checklist.get("cross_contamination", False):
        deductions += 12
    if not checklist.get("ingredient_quality", True):
        deductions += 10
    if not checklist.get("kitchen_sanitation", True):
        deductions += 10
    if not checklist.get("waste_disposal", True):
        deductions += 8
    if not checklist.get("water_quality", True):
        deductions += 10
    if checklist.get("pest_control_fail", False):
        deductions += 12

    return int(max(0, min(100, round(float(base_score) - deductions))))


def _report_evidence_sha256(report_body: dict[str, Any]) -> str:
    canonical = json.dumps(
        report_body, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


# ─────────────────────────────────────────────
# ROUTES
# ─────────────────────────────────────────────


@app.route("/")
def index():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/health", methods=["GET"])
def health():
    return jsonify(
        {
            "status": "ok",
            "service": "civicshield",
            "scope": "all_india",
            "version": "2.0.0",
        }
    )


@app.route("/hotels", methods=["GET"])
def get_hotels():
    hotels = load_hotels()
    return jsonify(hotels)


@app.route("/hotel/<int:hotel_id>", methods=["GET"])
def get_hotel(hotel_id: int):
    hotels = load_hotels()
    hotel = next((h for h in hotels if h["id"] == hotel_id), None)
    if not hotel:
        return jsonify({"error": "Hotel not found"}), 404

    hotel_copy = dict(hotel)
    base_score = hotel_copy.get("base_score")
    if isinstance(base_score, (int, float)) and base_score < 60:
        better = [
            h
            for h in hotels
            if isinstance(h.get("base_score"), (int, float))
            and h["base_score"] > base_score
            and h["id"] != hotel_id
        ]
        hotel_copy["better_nearby"] = sorted(
            better, key=lambda x: x["base_score"], reverse=True
        )[:3]
    else:
        hotel_copy["better_nearby"] = []

    return jsonify(hotel_copy)


@app.route("/submit_report", methods=["POST"])
def submit_report():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "No JSON data received"}), 400

    hotel_id = data.get("hotel_id")
    mode = str(data.get("mode", "customer")).strip().lower()
    if mode not in {"customer", "inspector"}:
        return jsonify({"error": "mode must be 'customer' or 'inspector'"}), 400

    checklist = data.get("checklist", {})
    if not isinstance(checklist, dict):
        return jsonify({"error": "checklist must be an object"}), 400

    notes = str(data.get("notes", "")).strip()[:1500]
    evidence_ref = str(data.get("evidence_ref", "")).strip()[:200]
    has_evidence = bool(evidence_ref) or mode == "inspector"

    hotels = load_hotels()
    hotel = next((h for h in hotels if h["id"] == hotel_id), None)
    if not hotel:
        return jsonify({"error": "Hotel not found"}), 404

    current_score = hotel.get("base_score")
    starting_score = float(current_score) if isinstance(current_score, (int, float)) else 75.0
    new_score = calculate_score(starting_score, checklist)

    adulteration_reported = bool(checklist.get("food_adulteration", False))
    # Only promote public adulteration flag when backed by verifiable evidence / official audit.
    if adulteration_reported and has_evidence:
        for h in hotels:
            if h["id"] == hotel_id:
                h["adulteration_flag"] = True

    refund_triggers: list[str] = []
    if checklist.get("food_adulteration"):
        refund_triggers.append("suspected food adulteration")
    if checklist.get("bad_smell"):
        refund_triggers.append("bad smell reported")
    if checklist.get("foreign_object"):
        refund_triggers.append("foreign object in food")
    if checklist.get("food_poisoning"):
        refund_triggers.append("food poisoning reported")

    report_body = {
        "report_id": "CS-" + str(uuid.uuid4())[:8].upper(),
        "hotel_id": hotel_id,
        "hotel_name": hotel["name"],
        "mode": mode,
        "checklist": checklist,
        "score": new_score,
        "notes": notes,
        "evidence_ref": evidence_ref or None,
        "evidence_verified": has_evidence,
        "adulteration_reported": adulteration_reported,
        "refund_triggers": refund_triggers,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    report = {**report_body, "evidence_sha256": _report_evidence_sha256(report_body)}

    reports = load_reports()
    reports.append(report)
    save_reports(reports)

    hotel["base_score"] = round((starting_score + new_score) / 2)
    save_hotels(hotels)

    return jsonify(
        {
            "success": True,
            "report_id": report["report_id"],
            "score": new_score,
            "adulteration_reported": adulteration_reported,
            "evidence_verified": has_evidence,
            "evidence_sha256": report["evidence_sha256"],
            "refund_triggers": refund_triggers,
        }
    )


@app.route("/report/<report_id>", methods=["GET"])
def get_report(report_id: str):
    reports = load_reports()
    report = next((r for r in reports if r["report_id"] == report_id), None)
    if not report:
        return jsonify({"error": "Report not found"}), 404
    return jsonify(report)


# ─────────────────────────────────────────────
# ALL-INDIA LIVE DATA, FSSAI & BLACKLIST APIs
# ─────────────────────────────────────────────


@app.route("/api/v1/india/cities", methods=["GET"])
def get_india_cities():
    return jsonify({"count": len(list_india_cities()), "cities": list_india_cities()})


@app.route("/api/v1/india/live-search", methods=["GET"])
def live_search_india():
    city = request.args.get("city", "hyderabad")
    query = request.args.get("q", "")
    lat_raw = request.args.get("lat")
    lon_raw = request.args.get("lon")
    radius_raw = request.args.get("radius_m", "3500")
    limit_raw = request.args.get("limit", "40")

    try:
        lat = float(lat_raw) if lat_raw is not None else None
        lon = float(lon_raw) if lon_raw is not None else None
        radius_m = int(radius_raw)
        limit = int(limit_raw)
    except ValueError:
        return jsonify({"error": "Invalid numeric query parameter"}), 400

    try:
        result = search_india_venues_live(
            city=city,
            query=query,
            lat=lat,
            lon=lon,
            radius_m=radius_m,
            limit=limit,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify(result)


@app.route("/api/v1/fssai/validate/<license_no>", methods=["GET"])
def validate_fssai(license_no: str):
    result = validate_fssai_license(license_no)
    return jsonify(result.to_dict())


@app.route("/api/v1/blacklist", methods=["GET"])
def get_blacklist():
    entries = load_blacklist()
    return jsonify({"count": len(entries), "items": entries})


@app.route("/api/v1/blacklist", methods=["POST"])
def add_to_blacklist():
    """Add an outlet to the user's personal Avoid/Blacklist (never order again)."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON body required"}), 400

    venue_name = str(data.get("venue_name", "")).strip()[:160]
    venue_id = str(data.get("venue_id", "")).strip()[:80]
    city = str(data.get("city", "")).strip()[:80] or "India"
    notes = str(data.get("notes", "")).strip()[:500]
    raw_reasons = data.get("reasons", ["other"])
    if not venue_name and not venue_id:
        return jsonify({"error": "venue_name or venue_id is required"}), 400
    if not isinstance(raw_reasons, list) or not raw_reasons:
        return jsonify({"error": "reasons must be a non-empty list"}), 400

    reasons = sorted(
        {
            str(r).strip().lower()
            for r in raw_reasons
            if str(r).strip().lower() in ALLOWED_BLACKLIST_REASONS
        }
    )
    if not reasons:
        return (
            jsonify(
                {
                    "error": "No valid reasons supplied",
                    "allowed_reasons": sorted(ALLOWED_BLACKLIST_REASONS),
                }
            ),
            400,
        )

    venue_key = _normalize_venue_key(venue_id or f"{venue_name}|{city}")
    entries = load_blacklist()
    now = datetime.now(UTC).isoformat()
    entry = {
        "venue_key": venue_key,
        "venue_id": venue_id or None,
        "venue_name": venue_name or venue_id,
        "city": city,
        "reasons": reasons,
        "notes": notes,
        "scope": "personal_avoid_list",
        "added_at": now,
    }
    entries = [e for e in entries if e.get("venue_key") != venue_key]
    entries.append(entry)
    save_blacklist(entries)
    return jsonify({"success": True, "entry": entry}), 201


@app.route("/api/v1/blacklist/<path:venue_key>", methods=["DELETE"])
def remove_from_blacklist(venue_key: str):
    target_key = _normalize_venue_key(venue_key)
    entries = load_blacklist()
    remaining = [e for e in entries if e.get("venue_key") != target_key]
    if len(remaining) == len(entries):
        return jsonify({"error": "Blacklist entry not found"}), 404
    save_blacklist(remaining)
    return jsonify({"success": True, "removed": target_key})


@app.route("/api/v1/hygiene-check", methods=["POST"])
def hygiene_check_for_ember():
    """CivicShield <-> Ember bridge contract: returns hygiene, FSSAI & blacklist verdict."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON body required"}), 400

    restaurant_id = str(data.get("restaurant_id", "")).strip()
    restaurant_name = str(data.get("restaurant_name", "")).strip()
    city = str(data.get("city", "")).strip()
    fssai_license = str(data.get("fssai_license", "")).strip() or None

    if not restaurant_id and not restaurant_name:
        return jsonify({"error": "restaurant_id or restaurant_name is required"}), 400

    # 1. Check Personal Blacklist (matches by venue_id, exact key, or normalized name)
    blacklist = load_blacklist()
    name_norm = _normalize_venue_key(restaurant_name) if restaurant_name else ""
    id_norm = _normalize_venue_key(restaurant_id) if restaurant_id else ""
    matched_bl = next(
        (
            e
            for e in blacklist
            if (id_norm and e.get("venue_key") == id_norm)
            or (id_norm and _normalize_venue_key(str(e.get("venue_id") or "")) == id_norm)
            or (name_norm and _normalize_venue_key(str(e.get("venue_name") or "")) == name_norm)
        ),
        None,
    )

    # 2. Match known venue in directory (if present)
    hotels = load_hotels()
    matched_hotel = next(
        (
            h
            for h in hotels
            if (restaurant_id and str(h.get("venue_uid") or "") == restaurant_id)
            or (restaurant_id and str(h.get("id")) == restaurant_id)
            or (name_norm and _normalize_venue_key(str(h.get("name") or "")) == name_norm)
        ),
        None,
    )

    effective_fssai = fssai_license or (matched_hotel.get("fssai_license") if matched_hotel else None)
    fssai_info = validate_fssai_license(effective_fssai) if effective_fssai else None

    # 3. Evidence-backed incident count for this venue
    reports = load_reports()
    verified_incidents = [
        r
        for r in reports
        if r.get("evidence_verified") is True
        and (
            (matched_hotel and r.get("hotel_id") == matched_hotel.get("id"))
            or (name_norm and _normalize_venue_key(str(r.get("hotel_name") or "")) == name_norm)
        )
        and (r.get("adulteration_reported") or int(r.get("score", 100)) < 60)
    ]

    hygiene_score = matched_hotel.get("base_score") if matched_hotel else None
    public_red_flag = bool(
        (matched_hotel and matched_hotel.get("adulteration_flag") and len(verified_incidents) >= 1)
        or len(verified_incidents) >= 2
    )

    if matched_bl is not None:
        verdict = "BLOCKED_BLACKLIST"
    elif public_red_flag or (isinstance(hygiene_score, (int, float)) and hygiene_score < 55):
        verdict = "HIGH_RISK"
    elif (fssai_info is not None and not fssai_info.format_valid) or (
        isinstance(hygiene_score, (int, float)) and hygiene_score < 75
    ):
        verdict = "CAUTION"
    elif hygiene_score is not None or (fssai_info is not None and fssai_info.format_valid):
        verdict = "SAFE"
    else:
        verdict = "UNVERIFIED"

    return jsonify(
        {
            "contract": "civicshield-ember-v1",
            "restaurant_id": restaurant_id or (matched_hotel.get("venue_uid") if matched_hotel else None),
            "restaurant_name": restaurant_name or (matched_hotel.get("name") if matched_hotel else None),
            "city": city or (matched_hotel.get("city") if matched_hotel else "India"),
            "hygiene_score": hygiene_score,
            "personal_blacklisted": matched_bl is not None,
            "blacklist_reasons": matched_bl["reasons"] if matched_bl else [],
            "public_red_flag": public_red_flag,
            "verified_incident_count": len(verified_incidents),
            "fssai_format_valid": fssai_info.format_valid if fssai_info else None,
            "fssai_state": fssai_info.state_name if fssai_info else None,
            "foscos_portal_url": FOSCOS_PORTAL_URL,
            "hygiene_portal_url": HYGIENE_RATING_PORTAL_URL,
            "verdict": verdict,
        }
    )


if __name__ == "__main__":
    print("\n CivicShield (All-India) is running!")
    print(" Open http://localhost:5000 in your browser\n")
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=5000)
