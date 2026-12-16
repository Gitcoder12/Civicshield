"""CivicShield's experimental Flask API.

Citizen reports are unverified observations. They never modify venue scores,
licence status, inspection records, or the source venue dataset.
"""

import json
import os
import tempfile
import threading
import uuid
from datetime import UTC, datetime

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
REPORTS_FILE = os.path.join(BASE_DIR, "reports.json")
_REPORTS_LOCK = threading.RLock()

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
    }
)


def load_hotels():
    """Load the read-only venue catalogue."""
    with open(HOTELS_FILE, encoding="utf-8") as file:
        return json.load(file)


def load_reports():
    """Load submitted observations, returning an empty list before first use."""
    if not os.path.exists(REPORTS_FILE):
        return []
    with open(REPORTS_FILE, encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, list):
        raise ValueError("reports.json must contain a JSON list")
    return data


def save_reports(data):
    """Atomically replace the local report file.

    The lock protects threads in this process. Multi-process deployments must
    replace this JSON demo store with a transactional database.
    """
    directory = os.path.dirname(REPORTS_FILE) or "."
    temporary_path = None
    with _REPORTS_LOCK:
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=directory,
                prefix=".reports-",
                suffix=".tmp",
                delete=False,
            ) as file:
                temporary_path = file.name
                json.dump(data, file, indent=2)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary_path, REPORTS_FILE)
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)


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

    reported_concerns = [
        field
        for field in ("food_adulteration", "bad_smell", "foreign_object", "food_poisoning")
        if checklist.get(field) is True
    ]
    report = {
        "report_id": "CS-" + str(uuid.uuid4())[:8].upper(),
        "hotel_id": hotel_id,
        "hotel_name": hotel.get("name"),
        "reporter_type": "citizen",
        "verification_status": "unverified",
        "checklist": checklist,
        "notes": notes.strip(),
        "reported_concerns": reported_concerns,
        "created_at_utc": datetime.now(UTC).isoformat(),
    }

    with _REPORTS_LOCK:
        reports = load_reports()
        reports.append(report)
        save_reports(reports)

    return jsonify(
        {
            "success": True,
            "report_id": report["report_id"],
            "verification_status": report["verification_status"],
            "reported_concerns": reported_concerns,
        }
    ), 201


@app.route("/report/<report_id>", methods=["GET"])
def get_report(report_id):
    reports = load_reports()
    report = next((item for item in reports if item.get("report_id") == report_id), None)
    if report is None:
        return jsonify({"error": "Report not found"}), 404
    public_fields = (
        "report_id",
        "hotel_id",
        "hotel_name",
        "reporter_type",
        "verification_status",
        "checklist",
        "reported_concerns",
        "created_at_utc",
    )
    return jsonify({key: report[key] for key in public_fields if key in report})


if __name__ == "__main__":
    print("\nCivicShield is running!")
    print("Open http://localhost:5000 in your browser\n")
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=5000)
