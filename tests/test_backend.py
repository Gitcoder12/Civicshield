import json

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
    reports_file = tmp_path / "reports.json"
    monkeypatch.setattr(backend_app, "HOTELS_FILE", str(hotels_file))
    monkeypatch.setattr(backend_app, "REPORTS_FILE", str(reports_file))
    backend_app.app.config.update(TESTING=True)
    return hotels_file, reports_file, backend_app.app.test_client()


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

    saved = json.loads(reports_file.read_text(encoding="utf-8"))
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
    reports_file.write_text("[]", encoding="utf-8")

    assert client.get("/backend_app.py").status_code == 404
    assert client.get("/hotels.json").status_code == 404
    assert client.get("/reports.json").status_code == 404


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
    assert "notes" not in report
    assert "Private note" not in public.get_data(as_text=True)

    summary = client.get("/reports/summary")
    assert summary.status_code == 200
    assert summary.get_json()["counts"] == {"1": 1}

    saved = json.loads(reports_file.read_text(encoding="utf-8"))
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
