"""CivicShield's experimental Flask API.

Citizen reports are unverified observations. They never modify venue scores,
licence status, inspection records, or the source venue dataset.
"""

from __future__ import annotations

import hmac
import json
import os
import uuid
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from flask import Flask, Response, jsonify, request, send_from_directory
from flask_cors import CORS
from werkzeug.exceptions import HTTPException

from report_store import ReportStore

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

POSITIVE_CITIZEN_CHECKS = (
    "clean_dining_area",
    "staff_hygiene",
    "food_freshness",
)
NEGATIVE_CITIZEN_CHECKS = (
    "food_adulteration",
    "bad_smell",
    "foreign_object",
    "food_poisoning",
    "pests_seen",
    "dirty_utensils",
    "overcharging",
    "no_bill",
)
ALLOWED_CHECKLIST_FIELDS = frozenset(POSITIVE_CITIZEN_CHECKS + NEGATIVE_CITIZEN_CHECKS)
ALLOWED_REPORT_PAYLOAD_FIELDS = frozenset({"hotel_id", "mode", "checklist", "notes"})
ALLOWED_REVIEW_DECISIONS = frozenset({"resolved", "referred", "dismissed"})
PUBLIC_REPORT_FIELDS = (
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


def load_hotels() -> list[dict[str, Any]]:
    """Load the read-only venue catalogue."""
    with open(HOTELS_FILE, encoding="utf-8") as file:
        data: list[dict[str, Any]] = json.load(file)
        return data


@lru_cache(maxsize=8)
def _report_store_for_paths(database_path: str, legacy_path: str) -> ReportStore:
    return ReportStore(database_path, legacy_json_path=legacy_path)


def get_report_store() -> ReportStore:
    """Return a cached SQLite-backed report store for the configured paths."""
    store = _report_store_for_paths(REPORTS_DB_FILE, LEGACY_REPORTS_FILE)
    if not store.database_path.exists():
        store.initialize()
    return store


def _require_review_auth() -> tuple[Response, int] | None:
    """Validate configured reviewer bearer token; return an error response if denied."""
    configured_token = os.environ.get(REVIEW_TOKEN_ENV, "").strip()
    if not configured_token:
        return jsonify({"error": "Human review is not configured"}), 503

    supplied_token = request.headers.get("Authorization", "")
    expected_header = f"Bearer {configured_token}"
    if not hmac.compare_digest(supplied_token, expected_header):
        return jsonify({"error": "Reviewer authentication required"}), 401
    return None


@app.after_request
def add_security_headers(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.path.startswith(("/report/", "/reports", "/review_report/")):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(405)
@app.errorhandler(413)
def handle_http_error(error: HTTPException) -> tuple[Response, int]:
    status_code = error.code or 500
    messages = {
        400: "Bad request",
        404: "Not found",
        405: "Method not allowed",
        413: "Request payload too large",
    }
    return jsonify({"error": messages.get(status_code, error.name)}), status_code


@app.route("/")
def index() -> Response:
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/hotels", methods=["GET"])
def get_hotels() -> Response:
    return jsonify(load_hotels())


@app.route("/hotel/<int:hotel_id>", methods=["GET"])
def get_hotel(hotel_id: int) -> Response | tuple[Response, int]:
    hotels = load_hotels()
    hotel = next((item for item in hotels if item.get("id") == hotel_id), None)
    if hotel is None:
        return jsonify({"error": "Hotel not found"}), 404

    response = dict(hotel)
    base_score = response.get("base_score", 100)
    if base_score < 60:
        area = response.get("area")
        better = [
            item
            for item in hotels
            if item.get("base_score", 0) > base_score and item.get("id") != hotel_id
        ]
        response["better_nearby"] = sorted(
            better,
            key=lambda item: (item.get("area") == area, item.get("base_score", 0)),
            reverse=True,
        )[:3]
    else:
        response["better_nearby"] = []
    return jsonify(response)


@app.route("/submit_report", methods=["POST"])
def submit_report() -> tuple[Response, int]:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "A JSON object is required"}), 400
    unknown_top_level = sorted(set(data) - ALLOWED_REPORT_PAYLOAD_FIELDS)
    if unknown_top_level:
        return jsonify({"error": "Unsupported report fields", "fields": unknown_top_level}), 400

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
        field for field in POSITIVE_CITIZEN_CHECKS if checklist.get(field) is False
    ]
    reported_concerns.extend(
        field for field in NEGATIVE_CITIZEN_CHECKS if checklist.get(field) is True
    )
    report = {
        "report_id": "CS-" + str(uuid.uuid4())[:8].upper(),
        "hotel_id": hotel_id,
        "hotel_name": hotel.get("name") or "Unknown venue",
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
def get_reports_summary() -> Response:
    """Return aggregate counts only; no reporter notes or personal data."""
    return jsonify({"counts": get_report_store().summary_counts()})


@app.route("/reports", methods=["GET"])
def list_reports() -> Response | tuple[Response, int]:
    """Return public, redacted reports; reviewer notes remain private."""
    hotel_id_value = request.args.get("hotel_id")
    hotel_id = None
    if hotel_id_value is not None:
        try:
            hotel_id = int(hotel_id_value)
        except ValueError:
            return jsonify({"error": "hotel_id must be an integer"}), 400
        if hotel_id < 1:
            return jsonify({"error": "hotel_id must be a positive integer"}), 400

    try:
        limit = int(request.args.get("limit", "50"))
    except ValueError:
        return jsonify({"error": "limit must be an integer"}), 400
    if not 1 <= limit <= 100:
        return jsonify({"error": "limit must be between 1 and 100"}), 400

    return jsonify({"reports": get_report_store().list_reports(hotel_id=hotel_id, limit=limit)})


@app.route("/report/<report_id>", methods=["GET"])
def get_report(report_id: str) -> Response | tuple[Response, int]:
    report = get_report_store().get_report(report_id)
    if report is None:
        return jsonify({"error": "Report not found"}), 404
    return jsonify({key: report[key] for key in PUBLIC_REPORT_FIELDS if key in report})


@app.route("/review_report/<report_id>", methods=["GET"])
def get_report_for_review(report_id: str) -> Response | tuple[Response, int]:
    """Return full report details including private notes and review history for reviewers."""
    auth_error = _require_review_auth()
    if auth_error is not None:
        return auth_error

    report = get_report_store().get_report_for_review(report_id)
    if report is None:
        return jsonify({"error": "Report not found"}), 404
    return jsonify(report)


@app.route("/review_report/<report_id>", methods=["POST"])
def review_report(report_id: str) -> tuple[Response, int]:
    """Record a human review using a configured bearer token.

    Review outcomes never change verification_status: citizen reports remain
    unverified unless a separate, traceable official-authority process exists.
    """
    auth_error = _require_review_auth()
    if auth_error is not None:
        return auth_error

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "A JSON object is required"}), 400
    if set(data) - {"decision", "review_note"}:
        return jsonify({"error": "Unsupported review fields"}), 400

    decision = data.get("decision")
    if decision not in ALLOWED_REVIEW_DECISIONS:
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

    return jsonify(
        {
            "success": True,
            "report_id": report_id,
            "verification_status": "unverified",
            "review_status": decision,
        }
    ), 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    print("\nCivicShield is running!")
    print(f"Open http://127.0.0.1:{port} in your browser\n")
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=port)
