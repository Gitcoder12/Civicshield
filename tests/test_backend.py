import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import backend_app
from report_store import ReportStore


def _configure_files(tmp_path, monkeypatch):
    hotels_file = tmp_path / "hotels.json"
    hotels_file.write_text(
        json.dumps(
            [
                {
                    "id": 1,
                    "name": "Example Cafe",
                    "base_score": 80,
                    "adulteration_flag": False,
                }
            ]
        ),
        encoding="utf-8",
    )
    reports_file = tmp_path / "reports.sqlite3"
    monkeypatch.setattr(backend_app, "HOTELS_FILE", str(hotels_file))
    monkeypatch.setattr(backend_app, "REPORTS_DB_FILE", str(reports_file))
    monkeypatch.setattr(backend_app, "LEGACY_REPORTS_FILE", str(tmp_path / "legacy-reports.json"))
    backend_app.app.config.update(TESTING=True)
    return hotels_file, reports_file, backend_app.app.test_client()


def _saved_reports(database_path):
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            "SELECT report_id, hotel_id, hotel_name, reporter_type, verification_status, "
            "review_status, checklist_json, notes, reported_concerns_json, created_at_utc "
            "FROM reports ORDER BY created_at_utc, report_id"
        ).fetchall()
    return [
        {
            "report_id": row[0], "hotel_id": row[1], "hotel_name": row[2],
            "reporter_type": row[3], "verification_status": row[4], "review_status": row[5],
            "checklist": json.loads(row[6]), "notes": row[7],
            "reported_concerns": json.loads(row[8]), "created_at_utc": row[9],
        }
        for row in rows
    ]


def test_root_serves_checked_in_index():
    backend_app.app.config.update(TESTING=True)
    client = backend_app.app.test_client()

    with client.get("/") as response:
        assert response.status_code == 200
        assert b"CivicShield" in response.data


def test_hotels_endpoint_reads_configured_data_file(tmp_path, monkeypatch):
    hotels_file, _, client = _configure_files(tmp_path, monkeypatch)

    response = client.get("/hotels")

    assert response.status_code == 200
    assert response.get_json() == json.loads(hotels_file.read_text(encoding="utf-8"))


def test_citizen_report_is_unverified_and_does_not_mutate_venue_data(tmp_path, monkeypatch):
    hotels_file, reports_file, client = _configure_files(tmp_path, monkeypatch)
    before = hotels_file.read_bytes()

    response = client.post(
        "/submit_report",
        json={
            "hotel_id": 1,
            "mode": "customer",
            "checklist": {"food_adulteration": True, "bad_smell": True},
            "notes": "Observed during a visit",
        },
    )

    assert response.status_code == 201
    payload = response.get_json()
    assert payload["verification_status"] == "unverified"
    assert payload["reported_concerns"] == ["food_adulteration", "bad_smell"]
    assert hotels_file.read_bytes() == before

    saved = _saved_reports(reports_file)
    assert len(saved) == 1
    assert saved[0]["reporter_type"] == "citizen"
    assert saved[0]["verification_status"] == "unverified"
    assert "score" not in saved[0]


def test_public_endpoint_rejects_forged_inspector_mode(tmp_path, monkeypatch):
    _, reports_file, client = _configure_files(tmp_path, monkeypatch)

    response = client.post(
        "/submit_report",
        json={"hotel_id": 1, "mode": "inspector", "checklist": {}},
    )

    assert response.status_code == 403
    assert not reports_file.exists()


def test_report_validation_rejects_unknown_fields_and_non_boolean_values(
    tmp_path, monkeypatch
):
    _, reports_file, client = _configure_files(tmp_path, monkeypatch)

    unknown = client.post(
        "/submit_report",
        json={"hotel_id": 1, "checklist": {"official_verdict": "pass"}},
    )
    invalid_value = client.post(
        "/submit_report",
        json={"hotel_id": 1, "checklist": {"pests_seen": "false"}},
    )

    assert unknown.status_code == 400
    assert invalid_value.status_code == 400
    assert not reports_file.exists()


def test_report_validation_bounds_notes_and_hotel_id(tmp_path, monkeypatch):
    _, reports_file, client = _configure_files(tmp_path, monkeypatch)

    long_notes = client.post(
        "/submit_report",
        json={"hotel_id": 1, "notes": "x" * 1001, "checklist": {}},
    )
    invalid_id = client.post(
        "/submit_report",
        json={"hotel_id": True, "checklist": {}},
    )

    assert long_notes.status_code == 400
    assert invalid_id.status_code == 400
    assert not reports_file.exists()


def test_private_backend_and_json_files_are_not_exposed_as_static_assets(
    tmp_path, monkeypatch
):
    _, _, client = _configure_files(tmp_path, monkeypatch)
    assert client.get("/backend_app.py").status_code == 404
    assert client.get("/hotels.json").status_code == 404
    assert client.get("/reports.sqlite3").status_code == 404


def test_public_report_view_never_returns_free_text_notes(tmp_path, monkeypatch):
    _, _, client = _configure_files(tmp_path, monkeypatch)
    created = client.post(
        "/submit_report",
        json={
            "hotel_id": 1,
            "checklist": {},
            "notes": "Contains private identifying information",
        },
    )
    report_id = created.get_json()["report_id"]

    response = client.get(f"/report/{report_id}")

    assert response.status_code == 200
    assert response.get_json()["verification_status"] == "unverified"
    assert "notes" not in response.get_json()


def test_frontend_report_apis_persist_redacted_reports_and_counts(tmp_path, monkeypatch):
    _, reports_file, client = _configure_files(tmp_path, monkeypatch)

    created = client.post(
        "/submit_report",
        json={
            "hotel_id": 1,
            "mode": "customer",
            "checklist": {
                "clean_dining_area": False,
                "staff_hygiene": True,
                "food_freshness": True,
                "overcharging": True,
            },
            "notes": "Private note must never appear in public reports",
        },
    )

    assert created.status_code == 201
    payload = created.get_json()
    assert payload["reported_concerns"] == ["clean_dining_area", "overcharging"]

    public = client.get("/reports?hotel_id=1&limit=10")
    assert public.status_code == 200
    report = public.get_json()["reports"][0]
    assert report["report_id"] == payload["report_id"]
    assert report["verification_status"] == "unverified"
    assert report["review_status"] == "pending"
    assert "notes" not in report
    assert "Private note" not in public.get_data(as_text=True)

    summary = client.get("/reports/summary")
    assert summary.status_code == 200
    assert summary.get_json()["counts"] == {"1": 1}

    saved = _saved_reports(reports_file)
    assert saved[0]["notes"] == "Private note must never appear in public reports"


def test_public_report_list_validates_filter_and_limit(tmp_path, monkeypatch):
    _, _, client = _configure_files(tmp_path, monkeypatch)

    invalid_hotel = client.get("/reports?hotel_id=not-an-integer")
    invalid_limit_text = client.get("/reports?limit=many")
    invalid_limit_range = client.get("/reports?limit=101")

    assert invalid_hotel.status_code == 400
    assert invalid_limit_text.status_code == 400
    assert invalid_limit_range.status_code == 400


def test_public_report_list_limits_results_after_hotel_filter(tmp_path, monkeypatch):
    _, _, client = _configure_files(tmp_path, monkeypatch)

    for note in ("first", "second", "third"):
        response = client.post(
            "/submit_report",
            json={"hotel_id": 1, "checklist": {}, "notes": note},
        )
        assert response.status_code == 201

    response = client.get("/reports?hotel_id=1&limit=2")

    assert response.status_code == 200
    reports = response.get_json()["reports"]
    assert len(reports) == 2
    assert all(report["hotel_id"] == 1 for report in reports)
    assert all("notes" not in report for report in reports)


def test_human_review_requires_configured_token_and_keeps_verification_unverified(
    tmp_path, monkeypatch
):
    _, database_path, client = _configure_files(tmp_path, monkeypatch)
    monkeypatch.setenv("CIVICSHIELD_REVIEW_TOKEN", "test-review-secret")
    created = client.post("/submit_report", json={"hotel_id": 1, "checklist": {}})
    report_id = created.get_json()["report_id"]

    unauthorized = client.post(
        f"/review_report/{report_id}", json={"decision": "resolved"}
    )
    assert unauthorized.status_code == 401

    reviewed = client.post(
        f"/review_report/{report_id}",
        headers={"Authorization": "Bearer test-review-secret"},
        json={"decision": "referred", "review_note": "Forwarded for authority review"},
    )
    assert reviewed.status_code == 200
    assert reviewed.get_json()["review_status"] == "referred"
    assert reviewed.get_json()["verification_status"] == "unverified"

    public = client.get(f"/report/{report_id}").get_json()
    assert public["review_status"] == "referred"
    assert public["verification_status"] == "unverified"
    assert "review_note" not in public

    duplicate = client.post(
        f"/review_report/{report_id}",
        headers={"Authorization": "Bearer test-review-secret"},
        json={"decision": "resolved"},
    )
    assert duplicate.status_code == 409

    with sqlite3.connect(database_path) as connection:
        events = connection.execute(
            "SELECT decision, review_note, actor FROM review_events WHERE report_id = ?",
            (report_id,),
        ).fetchall()
    assert events == [("referred", "Forwarded for authority review", "configured_reviewer")]


def test_review_endpoint_is_disabled_without_server_secret(tmp_path, monkeypatch):
    _, _, client = _configure_files(tmp_path, monkeypatch)
    monkeypatch.delenv("CIVICSHIELD_REVIEW_TOKEN", raising=False)
    response = client.post("/review_report/unknown", json={"decision": "resolved"})
    assert response.status_code == 503


def test_sqlite_store_serializes_concurrent_report_writes(tmp_path, monkeypatch):
    _, database_path, _ = _configure_files(tmp_path, monkeypatch)
    store = backend_app.get_report_store()

    def create(index):
        store.create_report({
            "report_id": f"CS-CONCURRENT-{index}", "hotel_id": 1,
            "hotel_name": "Example Cafe", "reporter_type": "citizen",
            "verification_status": "unverified", "review_status": "pending",
            "checklist": {}, "notes": "", "reported_concerns": [],
            "created_at_utc": f"2026-12-16T00:00:{index:02d}+00:00",
        })

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(create, range(20)))
    assert len(store.list_reports(hotel_id=1, limit=100)) == 20
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_checked_in_hotels_json_matches_index_html_fallback_catalogue(tmp_path, monkeypatch):
    repo_root = Path(backend_app.BASE_DIR)
    hotels = json.loads((repo_root / "hotels.json").read_text(encoding="utf-8"))
    html = (repo_root / "index.html").read_text(encoding="utf-8")
    match = re.search(r"const FALLBACK_HOTELS = (\[.*?\]);", html)
    assert match is not None
    fallback = json.loads(match.group(1))

    assert len(hotels) == len(fallback) == 114
    for canonical, ui_entry in zip(hotels, fallback, strict=True):
        assert canonical["id"] == ui_entry["id"]
        assert canonical["name"] == ui_entry["name"]
        assert canonical["area"] == ui_entry["area"]
        assert canonical["base_score"] == ui_entry["score"]
        assert canonical["license_status"] == ui_entry["fs"]

    # End-to-end submission against the real checked-in hotels.json for venue ID > 20
    monkeypatch.setattr(backend_app, "HOTELS_FILE", str(repo_root / "hotels.json"))
    monkeypatch.setattr(backend_app, "REPORTS_DB_FILE", str(tmp_path / "real-catalogue.sqlite3"))
    monkeypatch.setattr(backend_app, "LEGACY_REPORTS_FILE", str(tmp_path / "no-legacy.json"))
    backend_app.app.config.update(TESTING=True)
    client = backend_app.app.test_client()

    created = client.post(
        "/submit_report",
        json={"hotel_id": 114, "mode": "customer", "checklist": {"bad_smell": True}},
    )
    assert created.status_code == 201
    report_id = created.get_json()["report_id"]
    fetched = client.get(f"/report/{report_id}").get_json()
    assert fetched["hotel_id"] == 114
    assert fetched["hotel_name"] == "Noodle Station Begumpet"


def test_hotel_detail_prefers_same_area_better_nearby_and_returns_json_404(tmp_path, monkeypatch):
    hotels_file = tmp_path / "hotels.json"
    hotels_file.write_text(
        json.dumps(
            [
                {"id": 1, "name": "Low Local", "area": "Banjara Hills", "base_score": 40},
                {"id": 2, "name": "Good Local", "area": "Banjara Hills", "base_score": 82},
                {"id": 3, "name": "Higher Distant", "area": "Uppal", "base_score": 95},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(backend_app, "HOTELS_FILE", str(hotels_file))
    backend_app.app.config.update(TESTING=True)
    client = backend_app.app.test_client()

    detail = client.get("/hotel/1")
    assert detail.status_code == 200
    nearby_ids = [item["id"] for item in detail.get_json()["better_nearby"]]
    assert nearby_ids == [2, 3]

    missing = client.get("/hotel/999")
    assert missing.status_code == 404
    assert missing.is_json
    assert missing.get_json()["error"] == "Hotel not found"


def test_submit_report_rejects_inspector_checklist_fields_and_unknown_top_level_fields(
    tmp_path, monkeypatch
):
    _, reports_file, client = _configure_files(tmp_path, monkeypatch)

    inspector_field = client.post(
        "/submit_report",
        json={"hotel_id": 1, "checklist": {"kitchen_sanitation": False}},
    )
    extra_top_level = client.post(
        "/submit_report",
        json={"hotel_id": 1, "checklist": {}, "verification_status": "verified"},
    )

    assert inspector_field.status_code == 400
    assert inspector_field.get_json()["fields"] == ["kitchen_sanitation"]
    assert extra_top_level.status_code == 400
    assert extra_top_level.get_json()["fields"] == ["verification_status"]
    assert not reports_file.exists()


def test_http_errors_return_json_including_payload_too_large_and_method_not_allowed(
    tmp_path, monkeypatch
):
    _, _, client = _configure_files(tmp_path, monkeypatch)

    not_found = client.get("/does-not-exist")
    wrong_method = client.get("/submit_report")
    too_large = client.post(
        "/submit_report",
        data=json.dumps({"hotel_id": 1, "checklist": {}, "notes": "a" * 20000}),
        content_type="application/json",
    )

    assert not_found.status_code == 404 and not_found.is_json
    assert wrong_method.status_code == 405 and wrong_method.is_json
    assert too_large.status_code == 413 and too_large.is_json


def test_security_and_no_store_headers_are_applied(tmp_path, monkeypatch):
    _, _, client = _configure_files(tmp_path, monkeypatch)

    with client.get("/") as home:
        assert home.headers["X-Content-Type-Options"] == "nosniff"
        assert home.headers["X-Frame-Options"] == "DENY"
        assert home.headers["Referrer-Policy"] == "no-referrer"

    reports = client.get("/reports")
    assert reports.headers["Cache-Control"] == "no-store"


def test_review_endpoint_rejects_whitespace_only_token_as_unconfigured(tmp_path, monkeypatch):
    _, _, client = _configure_files(tmp_path, monkeypatch)
    monkeypatch.setenv("CIVICSHIELD_REVIEW_TOKEN", "   ")

    post_resp = client.post(
        "/review_report/CS-00000001",
        headers={"Authorization": "Bearer    "},
        json={"decision": "resolved"},
    )
    get_resp = client.get(
        "/review_report/CS-00000001",
        headers={"Authorization": "Bearer    "},
    )
    assert post_resp.status_code == 503
    assert get_resp.status_code == 503


def test_authenticated_reviewer_can_inspect_private_notes_and_review_history(
    tmp_path, monkeypatch
):
    _, _, client = _configure_files(tmp_path, monkeypatch)
    monkeypatch.setenv("CIVICSHIELD_REVIEW_TOKEN", "review-secret-123")

    created = client.post(
        "/submit_report",
        json={
            "hotel_id": 1,
            "checklist": {"pests_seen": True},
            "notes": "Private kitchen sighting near billing desk",
        },
    )
    report_id = created.get_json()["report_id"]

    assert client.get(f"/review_report/{report_id}").status_code == 401
    assert (
        client.get(
            f"/review_report/{report_id}",
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/review_report/CS-MISSING",
            headers={"Authorization": "Bearer review-secret-123"},
        ).status_code
        == 404
    )

    before_review = client.get(
        f"/review_report/{report_id}",
        headers={"Authorization": "Bearer review-secret-123"},
    )
    assert before_review.status_code == 200
    assert before_review.headers["Cache-Control"] == "no-store"
    before_payload = before_review.get_json()
    assert before_payload["notes"] == "Private kitchen sighting near billing desk"
    assert before_payload["review_status"] == "pending"
    assert before_payload["review_events"] == []

    decision_resp = client.post(
        f"/review_report/{report_id}",
        headers={"Authorization": "Bearer review-secret-123"},
        json={"decision": "resolved", "review_note": "Logged in triage queue"},
    )
    assert decision_resp.status_code == 200

    after_review = client.get(
        f"/review_report/{report_id}",
        headers={"Authorization": "Bearer review-secret-123"},
    ).get_json()
    assert after_review["review_status"] == "resolved"
    assert after_review["verification_status"] == "unverified"
    assert len(after_review["review_events"]) == 1
    assert after_review["review_events"][0]["decision"] == "resolved"
    assert after_review["review_events"][0]["review_note"] == "Logged in triage queue"

    public_view = client.get(f"/report/{report_id}").get_json()
    assert public_view["review_status"] == "resolved"
    assert public_view["verification_status"] == "unverified"
    assert "notes" not in public_view
    assert "review_events" not in public_view
    assert "review_note" not in public_view


def test_concurrent_reviews_allow_only_one_decision(tmp_path, monkeypatch):
    _, database_path, client = _configure_files(tmp_path, monkeypatch)
    created = client.post("/submit_report", json={"hotel_id": 1, "checklist": {}})
    report_id = created.get_json()["report_id"]
    store = backend_app.get_report_store()

    def attempt(index):
        return store.review_report(
            report_id,
            decision="referred",
            review_note=f"Attempt {index}",
            actor="configured_reviewer",
        )

    with ThreadPoolExecutor(max_workers=6) as executor:
        outcomes = list(executor.map(attempt, range(6)))

    assert outcomes.count("reviewed") == 1
    assert outcomes.count("already_reviewed") == 5
    with sqlite3.connect(database_path) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM review_events WHERE report_id = ?", (report_id,)
        ).fetchone()[0]
    assert count == 1


def test_legacy_json_migration_is_idempotent_sanitizes_fields_and_validates_format(tmp_path):
    legacy_path = tmp_path / "reports.json"
    legacy_path.write_text(
        json.dumps(
            [
                {
                    "report_id": "CS-LEGACY01",
                    "hotel_id": 1,
                    "hotel_name": "Legacy Venue",
                    "checklist": "bad-checklist-type",
                    "reported_concerns": "bad-concerns-type",
                    "notes": "Migrated private note",
                    "timestamp": "2025-12-01 10:00:00",
                },
                {"report_id": "   ", "hotel_id": 2},
                {"report_id": "CS-BADID", "hotel_id": True},
                "not-a-dict",
            ]
        ),
        encoding="utf-8",
    )
    db_path = tmp_path / "migrated.sqlite3"
    store = ReportStore(db_path, legacy_json_path=legacy_path)
    store.initialize()  # Idempotent re-migration

    public = store.get_report("CS-LEGACY01")
    assert public is not None
    assert public["checklist"] == {}
    assert public["reported_concerns"] == []
    assert public["created_at_utc"] == "2025-12-01 10:00:00"
    assert public["verification_status"] == "unverified"
    assert public["review_status"] == "pending"
    assert "notes" not in public

    private = store.get_report_for_review("CS-LEGACY01")
    assert private is not None
    assert private["notes"] == "Migrated private note"
    assert store.summary_counts() == {"1": 1}

    bad_json = tmp_path / "corrupt.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError, match="could not be read safely"):
        ReportStore(tmp_path / "corrupt.sqlite3", legacy_json_path=bad_json)

    non_list_json = tmp_path / "object.json"
    non_list_json.write_text("{}", encoding="utf-8")
    with pytest.raises(TypeError, match="must contain a list"):
        ReportStore(tmp_path / "object.sqlite3", legacy_json_path=non_list_json)


def test_report_store_reinitializes_if_database_file_removed(tmp_path, monkeypatch):
    _, database_path, client = _configure_files(tmp_path, monkeypatch)
    first = client.post("/submit_report", json={"hotel_id": 1, "checklist": {}})
    assert first.status_code == 201

    database_path.unlink()
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{database_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()

    second = client.post("/submit_report", json={"hotel_id": 1, "checklist": {"no_bill": True}})
    assert second.status_code == 201
    assert client.get("/reports/summary").get_json()["counts"] == {"1": 1}


def test_public_report_list_rejects_non_positive_hotel_id(tmp_path, monkeypatch):
    _, _, client = _configure_files(tmp_path, monkeypatch)

    assert client.get("/reports?hotel_id=0").status_code == 400
    assert client.get("/reports?hotel_id=-5").status_code == 400


def test_index_html_has_single_script_and_escapes_dynamic_fields():
    html = (Path(backend_app.BASE_DIR) / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.IGNORECASE | re.DOTALL)
    assert len(scripts) == 1
    script = scripts[0]

    # Ensure no raw unescaped template interpolations remain for venue/inspector/dish/area fields
    forbidden_raw_interpolations = (
        "${h.name}",
        "${h.cuisine}",
        "${h.type}",
        "${h.area}",
        "${h.insp}",
        "${h.fssai}",
        "${h.owner}",
        "${h.phone}",
        "${h.chain}",
        "${d.n}",
        "${li.name}",
        "${li.id}",
        "${li.des}",
        "${li.date}",
        "${b.name}",
        "${b.area}",
        "${x.name}",
        "${x.cuisine}",
        "${area}",
    )
    for token in forbidden_raw_interpolations:
        assert token not in script, f"Found unescaped HTML interpolation: {token}"
