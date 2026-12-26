"""CivicShield's experimental Flask API.

Citizen reports are unverified observations. They never modify venue scores,
licence status, inspection records, or the source venue dataset.
"""

import hmac
import json
import os
import uuid
from datetime import UTC, datetime
from functools import lru_cache

from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024

_allowed_origins = [
    origin.strip()
    for origin in os.environ.get("CIVICSHIELD_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
]
if _allowed_origins:
    CORS(app, resources={r"/*": {"origins": _allowed_origins}})

HOTELS_FILE = os.path.join(BASE_DIR, "hotels.json")
REPORTS_DB_FILE = os.path.join(BASE_DIR, "reports.sqlite3")
LEGACY_REPORTS_FILE = os.path.join(BASE_DIR, "reports.json")
REVIEW_TOKEN_ENV = "CIVICSHIELD_REVIEW_TOKEN"

ALLOWED_CHECKLIST_FIELDS = frozenset(
    {
        "clean_dining_area",
        "staff_hygiene",
        "food_freshness",
        "bad_smell",
        "pests_seen",
        "dirty_utensils",
        "food_adulteration",
        "food_storage_safe",
        "temperature_control",
        "cross_contamination",
        "ingredient_quality",
        "kitchen_sanitation",
        "waste_disposal",
        "water_quality",
        "pest_control_fail",
        "foreign_object",
        "food_poisoning",
        "overcharging",
        "no_bill",
    }
)


def load_hotels():
    """Load the read-only venue catalogue."""
    with open(HOTELS_FILE, encoding="utf-8") as file:
        return json.load(file)


@lru_cache(maxsize=8)
def _report_store_for_paths(database_path, legacy_path):
    from report_store import ReportStore

    return ReportStore(database_path, legacy_json_path=legacy_path)


def get_report_store():
    """Return a cached SQLite-backed report store for the configured paths."""
    return _report_store_for_paths(REPORTS_DB_FILE, LEGACY_REPORTS_FILE)


@app.route("/")
def index():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/hotels", methods=["GET"])
def get_hotels():
    return jsonify(load_hotels())


@app.route("/hotel/<int:hotel_id>", methods=["GET"])
def get_hotel(hotel_id):
    hotels = load_hotels()
    hotel = next((item for item in hotels if item.get("id") == hotel_id), None)
    if hotel is None:
        return jsonify({"error": "Hotel not found"}), 404

    response = dict(hotel)
    if response.get("base_score", 100) < 60:
        better = [
            item
            for item in hotels
            if item.get("base_score", 0) > response["base_score"]
            and item.get("id") != hotel_id
        ]
        response["better_nearby"] = sorted(
            better,
            key=lambda item: item.get("base_score", 0),
            reverse=True,
        )[:3]
    else:
        response["better_nearby"] = []
    return jsonify(response)


@app.route("/submit_report", methods=["POST"])
def submit_report():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "A JSON object is required"}), 400

    hotel_id = data.get("hotel_id")
    if isinstance(hotel_id, bool) or not isinstance(hotel_id, int):
        return jsonify({"error": "hotel_id must be an integer"}), 400

    mode = data.get("mode", "customer")
    if mode != "customer":
        return jsonify(
            {
                "error": "Inspector submissions are disabled until authenticated "
                "authority verification is implemented."
            }
        ), 403

    checklist = data.get("checklist", {})
    if not isinstance(checklist, dict):
        return jsonify({"error": "checklist must be a JSON object"}), 400
    unknown_fields = sorted(set(checklist) - ALLOWED_CHECKLIST_FIELDS)
    if unknown_fields:
        return jsonify({"error": "Unsupported checklist fields", "fields": unknown_fields}), 400
    if any(type(value) is not bool for value in checklist.values()):
        return jsonify({"error": "Every checklist value must be boolean"}), 400

    notes = data.get("notes", "")
    if not isinstance(notes, str) or len(notes) > 1000:
        return jsonify({"error": "notes must be text of at most 1000 characters"}), 400

    hotels = load_hotels()
    hotel = next((item for item in hotels if item.get("id") == hotel_id), None)
    if hotel is None:
        return jsonify({"error": "Hotel not found"}), 404

    positive_checks = (
        "clean_dining_area",
        "staff_hygiene",
        "food_freshness",
    )
    negative_checks = (
        "food_adulteration",
        "bad_smell",
        "foreign_object",
        "food_poisoning",
        "pests_seen",
        "dirty_utensils",
        "overcharging",
        "no_bill",
    )
    reported_concerns = [
        field for field in positive_checks if checklist.get(field) is False
    ]
    reported_concerns.extend(
        field for field in negative_checks if checklist.get(field) is True
    )
    report = {
        "report_id": "CS-" + str(uuid.uuid4())[:8].upper(),
        "hotel_id": hotel_id,
        "hotel_name": hotel.get("name"),
        "reporter_type": "citizen",
        "verification_status": "unverified",
        "review_status": "pending",
        "checklist": checklist,
        "notes": notes.strip(),
        "reported_concerns": reported_concerns,
        "created_at_utc": datetime.now(UTC).isoformat(),
    }

    get_report_store().create_report(report)

    return jsonify(
        {
            "success": True,
            "report_id": report["report_id"],
            "verification_status": report["verification_status"],
            "reported_concerns": reported_concerns,
        }
    ), 201


@app.route("/reports/summary", methods=["GET"])
def get_reports_summary():
    """Return aggregate counts only; no reporter notes or personal data."""
    return jsonify({"counts": get_report_store().summary_counts()})


@app.route("/reports", methods=["GET"])
def list_reports():
    """Return public, redacted reports; reviewer notes remain private."""
    hotel_id_value = request.args.get("hotel_id")
    hotel_id = None
    if hotel_id_value is not None:
        try:
            hotel_id = int(hotel_id_value)
        except ValueError:
            return jsonify({"error": "hotel_id must be an integer"}), 400

    try:
        limit = int(request.args.get("limit", "50"))
    except ValueError:
        return jsonify({"error": "limit must be an integer"}), 400
    if not 1 <= limit <= 100:
        return jsonify({"error": "limit must be between 1 and 100"}), 400

    return jsonify({"reports": get_report_store().list_reports(hotel_id=hotel_id, limit=limit)})


@app.route("/report/<report_id>", methods=["GET"])
def get_report(report_id):
    report = get_report_store().get_report(report_id)
    if report is None:
        return jsonify({"error": "Report not found"}), 404
    public_fields = (
        "report_id",
        "hotel_id",
        "hotel_name",
        "reporter_type",
        "verification_status",
        "review_status",
        "checklist",
        "reported_concerns",
        "created_at_utc",
    )
    return jsonify({key: report[key] for key in public_fields if key in report})


@app.route("/review_report/<report_id>", methods=["POST"])
def review_report(report_id):
    """Record a human review using a configured bearer token.

    Review outcomes never change verification_status: citizen reports remain
    unverified unless a separate, traceable official-authority process exists.
    """
    configured_token = os.environ.get(REVIEW_TOKEN_ENV, "")
    if not configured_token:
        return jsonify({"error": "Human review is not configured"}), 503

    supplied_token = request.headers.get("Authorization", "")
    expected_header = f"Bearer {configured_token}"
    if not hmac.compare_digest(supplied_token, expected_header):
        return jsonify({"error": "Reviewer authentication required"}), 401

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "A JSON object is required"}), 400
    if set(data) - {"decision", "review_note"}:
        return jsonify({"error": "Unsupported review fields"}), 400

    decision = data.get("decision")
    if decision not in {"resolved", "referred", "dismissed"}:
        return jsonify({"error": "decision must be resolved, referred, or dismissed"}), 400
    review_note = data.get("review_note", "")
    if not isinstance(review_note, str) or len(review_note) > 1000:
        return jsonify({"error": "review_note must be text of at most 1000 characters"}), 400

    result = get_report_store().review_report(
        report_id,
        decision=decision,
        review_note=review_note.strip(),
        actor="configured_reviewer",
    )
    if result == "not_found":
        return jsonify({"error": "Report not found"}), 404
    if result == "already_reviewed":
        return jsonify({"error": "Report has already been reviewed"}), 409

    return jsonify({
        "success": True,
        "report_id": report_id,
        "verification_status": "unverified",
        "review_status": decision,
    }), 200


if __name__ == "__main__":
    print("\nCivicShield is running!")
    print("Open http://localhost:5000 in your browser\n")
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=5000)
