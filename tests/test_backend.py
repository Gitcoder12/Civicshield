import json
import sqlite3

import backend_app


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

    response = client.get("/")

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
    _, reports_file, client = _configure_files(tmp_path, monkeypatch)
    assert client.get("/backend_app.py").status_code == 404
    assert client.get("/hotels.json").status_code == 404
    assert client.get("/reports.sqlite3").status_code == 404


def test_public_report_view_never_returns_free_text_notes(tmp_path, monkeypatch):
    _, reports_file, client = _configure_files(tmp_path, monkeypatch)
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
    from concurrent.futures import ThreadPoolExecutor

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
