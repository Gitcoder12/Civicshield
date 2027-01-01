import json

import backend_app
import india_data


def _setup_temp_storage(tmp_path, monkeypatch):
    hotels_file = tmp_path / "hotels.json"
    reports_file = tmp_path / "reports.json"
    blacklist_file = tmp_path / "blacklist.json"
    hotels_file.write_text(
        json.dumps(
            [
                {
                    "id": 1,
                    "venue_uid": "sample-in-hyd-01",
                    "name": "Demo Deccan Kitchen (Sample)",
                    "city": "Hyderabad",
                    "state": "Telangana",
                    "fssai_license": "13624001000101",
                    "base_score": 85,
                    "adulteration_flag": False,
                }
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(backend_app, "HOTELS_FILE", str(hotels_file))
    monkeypatch.setattr(backend_app, "REPORTS_FILE", str(reports_file))
    monkeypatch.setattr(backend_app, "BLACKLIST_FILE", str(blacklist_file))
    backend_app.app.config.update(TESTING=True)
    return backend_app.app.test_client()


def test_root_serves_checked_in_index():
    backend_app.app.config.update(TESTING=True)
    client = backend_app.app.test_client()

    response = client.get("/")

    assert response.status_code == 200
    assert b"CivicShield" in response.data
    assert b"All-India" in response.data


def test_hotels_endpoint_reads_configured_data_file(tmp_path, monkeypatch):
    hotels_file = tmp_path / "hotels.json"
    hotels_file.write_text(json.dumps([{"id": 1, "name": "Example Cafe", "base_score": 80}]))
    monkeypatch.setattr(backend_app, "HOTELS_FILE", str(hotels_file))
    backend_app.app.config.update(TESTING=True)
    client = backend_app.app.test_client()

    response = client.get("/hotels")

    assert response.status_code == 200
    assert response.get_json() == [{"id": 1, "name": "Example Cafe", "base_score": 80}]


def test_fssai_14_digit_validator_accepts_valid_and_rejects_invalid():
    client = backend_app.app.test_client()

    ok = client.get("/api/v1/fssai/validate/13624001000101").get_json()
    assert ok["format_valid"] is True
    assert ok["state_code"] == "36"
    assert ok["state_name"] == "Telangana"
    assert ok["registration_year"] == 2024

    bad = client.get("/api/v1/fssai/validate/99999999999999").get_json()
    assert bad["format_valid"] is False

    short = client.get("/api/v1/fssai/validate/12345").get_json()
    assert short["format_valid"] is False


def test_india_cities_and_live_overpass_search(monkeypatch):
    client = backend_app.app.test_client()

    cities = client.get("/api/v1/india/cities").get_json()
    assert cities["count"] >= 20
    slugs = {c["slug"] for c in cities["cities"]}
    assert {"hyderabad", "bengaluru", "mumbai", "delhi", "chennai", "kolkata"}.issubset(slugs)

    fake_payload = {
        "elements": [
            {
                "type": "node",
                "id": 990011,
                "lat": 12.9716,
                "lon": 77.5946,
                "tags": {
                    "name": "Bengaluru Udupi Tiffin",
                    "amenity": "restaurant",
                    "cuisine": "south_indian",
                    "addr:suburb": "MG Road",
                },
            }
        ]
    }

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _limit=None):
            return json.dumps(fake_payload).encode("utf-8")

    india_data._CACHE.clear()
    monkeypatch.setattr(india_data.urllib.request, "urlopen", lambda req, timeout=12.0: _FakeResp())
    resp = client.get("/api/v1/india/live-search?city=bengaluru&q=udupi")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["city"] == "Bengaluru"
    assert body["count"] == 1
    assert body["venues"][0]["name"] == "Bengaluru Udupi Tiffin"
    assert body["venues"][0]["source"] == "openstreetmap_overpass_live"


def test_personal_blacklist_and_ember_hygiene_check_bridge(tmp_path, monkeypatch):
    client = _setup_temp_storage(tmp_path, monkeypatch)

    # Initially clean
    before = client.post(
        "/api/v1/hygiene-check",
        json={"restaurant_id": "sample-in-hyd-01", "restaurant_name": "Demo Deccan Kitchen (Sample)"},
    )
    assert before.status_code == 200
    bdata = before.get_json()
    assert bdata["contract"] == "civicshield-ember-v1"
    assert bdata["personal_blacklisted"] is False
    assert bdata["fssai_format_valid"] is True
    assert bdata["verdict"] == "SAFE"

    # Add to personal blacklist
    added = client.post(
        "/api/v1/blacklist",
        json={
            "venue_id": "sample-in-hyd-01",
            "venue_name": "Demo Deccan Kitchen (Sample)",
            "city": "Hyderabad",
            "reasons": ["oily_junk", "cold_delivery"],
            "notes": "Repeatedly oily and cold.",
        },
    )
    assert added.status_code == 201
    entry = added.get_json()["entry"]
    assert entry["reasons"] == ["cold_delivery", "oily_junk"]

    # Ember bridge immediately reports BLOCKED_BLACKLIST
    after = client.post(
        "/api/v1/hygiene-check",
        json={"restaurant_id": "sample-in-hyd-01"},
    ).get_json()
    assert after["personal_blacklisted"] is True
    assert after["verdict"] == "BLOCKED_BLACKLIST"
    assert "oily_junk" in after["blacklist_reasons"]

    # Remove from blacklist restores SAFE
    removed = client.delete(f"/api/v1/blacklist/{entry['venue_key']}")
    assert removed.status_code == 200
    restored = client.post("/api/v1/hygiene-check", json={"restaurant_id": "sample-in-hyd-01"}).get_json()
    assert restored["personal_blacklisted"] is False
    assert restored["verdict"] == "SAFE"


def test_submit_report_requires_evidence_for_public_adulteration_flag(tmp_path, monkeypatch):
    client = _setup_temp_storage(tmp_path, monkeypatch)

    # Unverified customer report does NOT set public adulteration_flag
    unverified = client.post(
        "/submit_report",
        json={
            "hotel_id": 1,
            "mode": "customer",
            "checklist": {"food_adulteration": True},
            "notes": "Suspicious oil",
        },
    )
    assert unverified.status_code == 200
    udata = unverified.get_json()
    assert udata["evidence_verified"] is False
    assert len(udata["evidence_sha256"]) == 64
    hotel_after = client.get("/hotel/1").get_json()
    assert hotel_after["adulteration_flag"] is False

    # Evidence-backed report DOES record verified incident & public flag
    verified = client.post(
        "/submit_report",
        json={
            "hotel_id": 1,
            "mode": "customer",
            "evidence_ref": "receipt-order-99812",
            "checklist": {"food_adulteration": True, "pests_seen": True},
            "notes": "Attached order receipt and lab/photo ref",
        },
    )
    assert verified.status_code == 200
    assert verified.get_json()["evidence_verified"] is True
    hotel_flagged = client.get("/hotel/1").get_json()
    assert hotel_flagged["adulteration_flag"] is True
