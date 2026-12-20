"""Offline emergency responder discovery, routing and simulated dispatch tests."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="net0-offline-responders-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["AUDIO_STORAGE_DIR"] = str(_TMP / "audio")
os.environ["ENABLE_BLE"] = "0"
os.environ["SEED_DEMO_DATA"] = "0"
os.environ["DEBUG"] = "0"
os.environ["GEMINI_API_KEY"] = ""

from fastapi.testclient import TestClient  # noqa: E402

import ai.cluster as ai_cluster  # noqa: E402
import main  # noqa: E402
from database import Base, SessionLocal, engine  # noqa: E402
from models import EmergencyFacility, Report  # noqa: E402
from services import offline_responders, osrm  # noqa: E402

main.ENABLE_BLE = False

BUNDLED_DATASET = ROOT / "data" / "emergency_facilities.json"
INCIDENT_LAT = 12.9756
INCIDENT_LON = 77.6068


@pytest.fixture(autouse=True)
def isolated_responders_env(monkeypatch):
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    offline_responders.clear_dataset_cache()
    monkeypatch.delenv("EMERGENCY_FACILITIES_PATH", raising=False)
    monkeypatch.delenv("ROAD_ROUTING_BACKEND", raising=False)
    monkeypatch.delenv("OSRM_BASE_URL", raising=False)
    monkeypatch.setattr(
        osrm,
        "_get_json",
        lambda *args, **kwargs: pytest.fail("offline responders must not call the network"),
    )
    monkeypatch.setattr(ai_cluster, "enqueue_baseline", lambda *args, **kwargs: None)
    monkeypatch.setattr(ai_cluster, "enqueue_recluster", lambda *args, **kwargs: None)
    yield
    offline_responders.clear_dataset_cache()
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    return TestClient(main.app, headers={"Authorization": f"Bearer {os.environ['CLAMOR_ADMIN_TOKEN']}"})


_msg_counter = 800000


def _create_report(client: TestClient, **overrides) -> dict:
    global _msg_counter
    _msg_counter += 1
    payload = {
        "msg_id": _msg_counter,
        "user_id": 8000 + (_msg_counter % 100),
        "origin": 1,
        "path": [1],
        "category": 1,  # Medical
        "people": 1,
        "needs": 0,
        "gps_lat": INCIDENT_LAT,
        "gps_lon": INCIDENT_LON,
        "gps_accuracy": 10,
        "location": "MG Road",
        "message": "Need emergency help",
        "status": "received",
        "name": "Offline Test User",
    }
    payload.update(overrides)
    response = client.post("/api/reports", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _use_custom_dataset(monkeypatch, tmp_path: Path, facilities: list[dict], name: str = "custom.json"):
    dataset = {
        "format": "net0-emergency-facilities-v1",
        "source": "test fixture",
        "snapshot_timestamp_utc": "2026-12-20T00:00:00Z",
        "bbox": {"south": 12.64, "west": 77.44, "north": 13.18, "east": 77.89},
        "counts": {},
        "facilities": facilities,
    }
    path = tmp_path / name
    path.write_text(json.dumps(dataset), encoding="utf-8")
    monkeypatch.setenv("EMERGENCY_FACILITIES_PATH", str(path))
    offline_responders.clear_dataset_cache()
    # Replace any facilities seeded earlier in the same test DB.
    from models import Dispatch
    with SessionLocal() as db:
        db.query(Dispatch).delete()
        db.query(EmergencyFacility).delete()
        db.commit()


def _facility(source_ref: str, name: str, category: str, lat: float, lon: float) -> dict:
    return {
        "source_ref": source_ref,
        "name": name,
        "category": category,
        "lat": lat,
        "lon": lon,
        "address": f"Test address for {name}",
        "phone": "000",
        "website": "",
        "email": "",
    }


def test_lan_cors_origins_allow_private_ip_and_portal_hosts(client):
    allowed = (
        "http://help",
        "http://help.com",
        "http://172.22.220.35",
        "http://172.22.220.35:5173",
        "http://192.168.4.2:8000",
        "http://10.15.20.30",
    )
    for origin in allowed:
        response = client.options(
            "/api/health",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
        assert response.status_code == 200, (origin, response.text)
        assert response.headers.get("access-control-allow-origin") == origin

    for origin in (
        "http://evil.example",
        "http://172.22.220.35.evil.example",
        "http://172.16.0.1.evil.example",
    ):
        response = client.options(
            "/api/health",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
        assert response.headers.get("access-control-allow-origin") != origin


def test_bundled_facility_dataset_seeds_sqlite_and_lists_categories(client):
    response = client.get("/api/facilities")
    assert response.status_code == 200, response.text
    facilities = response.json()
    assert len(facilities) >= 1000
    categories = {item["category"] for item in facilities}
    assert categories == {"hospital", "police_station", "fire_station"}
    assert {"hospital", "police_station", "fire_station"} == categories
    for category in categories:
        assert any(item["category"] == category for item in facilities)
    for item in facilities[:25]:
        assert item["name"]
        assert item["source_ref"].startswith("osm/")
        assert 12.64 <= item["lat"] <= 13.18
        assert 77.44 <= item["lon"] <= 77.89
        assert item["category_label"]

    with SessionLocal() as db:
        assert db.query(EmergencyFacility).count() == len(facilities)
    # Re-seeding is idempotent.
    with SessionLocal() as db:
        assert offline_responders.ensure_facilities_seeded(db) == 0

    hospitals = client.get("/api/facilities", params={"category": "hospital"}).json()
    assert hospitals and all(item["category"] == "hospital" for item in hospitals)
    police = client.get("/api/facilities", params={"category": "police_station"}).json()
    assert police and all(item["category"] == "police_station" for item in police)
    fire = client.get("/api/facilities", params={"category": "fire_station"}).json()
    assert fire and all(item["category"] == "fire_station" for item in fire)

    bad = client.get("/api/facilities", params={"category": "clinic"})
    assert bad.status_code == 422


def test_bundled_dataset_provenance_and_coverage():
    payload = json.loads(BUNDLED_DATASET.read_text(encoding="utf-8"))
    assert payload["format"] == "net0-emergency-facilities-v1"
    assert payload["source"] == "OpenStreetMap via Overpass API"
    assert "ODbL" in payload["license"]
    assert payload["snapshot_timestamp_utc"]
    assert payload["bbox"] == {"south": 12.64, "west": 77.44, "north": 13.18, "east": 77.89}
    counts = {"hospital": 0, "police_station": 0, "fire_station": 0}
    for item in payload["facilities"]:
        counts[item["category"]] += 1
        assert payload["bbox"]["south"] <= item["lat"] <= payload["bbox"]["north"]
        assert payload["bbox"]["west"] <= item["lon"] <= payload["bbox"]["east"]
    assert counts == payload["counts"]
    assert counts["hospital"] > 0 and counts["police_station"] > 0 and counts["fire_station"] > 0


def test_category_mapping_and_ai_category_override():
    def report(category: int, ai_category: int | None = None) -> Report:
        return Report(category=category, ai_category=ai_category)

    assert offline_responders.required_facility_category(report(1)) == "hospital"
    assert offline_responders.required_facility_category(report(2)) == "fire_station"
    assert offline_responders.required_facility_category(report(3)) == "fire_station"
    assert offline_responders.required_facility_category(report(6)) == "police_station"
    # AI category is what the portal displays when present.
    assert offline_responders.required_facility_category(report(1, 6)) == "police_station"

    for unsupported in (0, 4, 5, 7, 8):
        with pytest.raises(offline_responders.CategoryMappingError):
            offline_responders.required_facility_category(report(unsupported))
    # Care (Other/Unknown) must be reported explicitly, not silently unsupported.
    with pytest.raises(offline_responders.CategoryMappingError) as excinfo:
        offline_responders.required_facility_category(report(8))
    assert "Care" in str(excinfo.value)
    assert "no offline facility mapping" in str(excinfo.value)


def test_nearest_selection_excludes_other_categories_and_uses_local_route(client, monkeypatch, tmp_path):
    _use_custom_dataset(
        monkeypatch,
        tmp_path,
        [
            _facility("osm/node/1", "Close Police Station", "police_station", 12.9757, 77.6069),
            _facility("osm/node/2", "Close Fire Station", "fire_station", 12.9758, 77.6070),
            _facility("osm/node/3", "Far Hospital", "hospital", 12.9900, 77.6300),
            _facility("osm/node/4", "Near Hospital", "hospital", 12.9762, 77.6074),
        ],
    )
    report = _create_report(client, category=1)

    response = client.get(f"/api/reports/{report['id']}/nearest-responders")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["report_id"] == report["id"]
    assert body["required_category"] == "hospital"
    assert body["required_category_label"] == "Hospital"
    assert body["incident_category"] == "Medical"
    assert body["simulated"] is True
    assert [candidate["name"] for candidate in body["candidates"]] == [
        "Near Hospital",
        "Far Hospital",
    ]
    assert all(candidate["category"] == "hospital" for candidate in body["candidates"])
    assert all(candidate["category"] != "police_station" for candidate in body["candidates"])
    assert (
        body["candidates"][0]["distance_m"] <= body["candidates"][1]["distance_m"]
    )
    for candidate in body["candidates"]:
        assert candidate["distance_m"] > 0
        assert candidate["eta_minutes"] >= 1
        assert len(candidate["route_geometry"]) >= 2
        assert candidate["route_geometry"][0] == pytest.approx([candidate["lat"], candidate["lon"]], abs=1e-6)
        assert candidate["route_geometry"][-1] == pytest.approx([INCIDENT_LAT, INCIDENT_LON], abs=1e-6)
        assert candidate["phone"] == "000"


def test_fire_and_security_select_their_own_facility_categories(client, monkeypatch, tmp_path):
    _use_custom_dataset(
        monkeypatch,
        tmp_path,
        [
            _facility("osm/node/11", "City Hospital", "hospital", 12.9757, 77.6069),
            _facility("osm/node/12", "City Police Station", "police_station", 12.9760, 77.6072),
            _facility("osm/node/13", "City Fire Station", "fire_station", 12.9765, 77.6080),
        ],
    )
    fire_report = _create_report(client, category=3, ai_category=3, message="Smoke and fire")
    fire = client.get(f"/api/reports/{fire_report['id']}/nearest-responders")
    assert fire.status_code == 200, fire.text
    assert fire.json()["required_category"] == "fire_station"
    assert [c["name"] for c in fire.json()["candidates"]] == ["City Fire Station"]

    security_report = _create_report(client, category=6, ai_category=6, message="Threat to safety")
    security = client.get(f"/api/reports/{security_report['id']}/nearest-responders")
    assert security.status_code == 200, security.text
    assert security.json()["required_category"] == "police_station"
    assert [c["name"] for c in security.json()["candidates"]] == ["City Police Station"]


def test_nearest_responders_real_bundled_dataset_offline(client):
    # The autouse fixture makes osrm._get_json fail if any network call is attempted.
    report = _create_report(client, category=1)
    response = client.get(f"/api/reports/{report['id']}/nearest-responders")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["required_category"] == "hospital"
    assert 1 <= len(body["candidates"]) <= 5
    assert all(candidate["category"] == "hospital" for candidate in body["candidates"])
    assert all(len(candidate["route_geometry"]) >= 2 for candidate in body["candidates"])
    distances = [candidate["distance_m"] for candidate in body["candidates"]]
    assert distances == sorted(distances)


def test_nearest_responders_trapped_maps_to_fire_station(client):
    report = _create_report(client, category=2, ai_category=2)
    response = client.get(f"/api/reports/{report['id']}/nearest-responders")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["required_category"] == "fire_station"
    assert all(candidate["category"] == "fire_station" for candidate in body["candidates"])
    assert body["candidates"], "Expected at least one nearby fire station"


def test_nearest_responders_explicit_errors(client, monkeypatch, tmp_path):
    created = _create_report(client)
    no_gps = _create_report(client, gps_lat=None, gps_lon=None)
    response = client.get(f"/api/reports/{no_gps['id']}/nearest-responders")
    assert response.status_code == 400
    assert "GPS" in response.json()["detail"]

    unsupported = _create_report(client, category=4, ai_category=4)
    response = client.get(f"/api/reports/{unsupported['id']}/nearest-responders")
    assert response.status_code == 400
    assert "No offline responder category" in response.json()["detail"]

    outside = _create_report(client, gps_lat=33.7490, gps_lon=-84.3880)
    response = client.get(f"/api/reports/{outside['id']}/nearest-responders")
    assert response.status_code == 404
    assert "bundled offline road graph" in response.json()["detail"]

    # Dataset with no suitable facility for this incident type.
    _use_custom_dataset(
        monkeypatch,
        tmp_path,
        [_facility("osm/node/99", "Only Police", "police_station", 12.9760, 77.6072)],
    )
    response = client.get(f"/api/reports/{created['id']}/nearest-responders")
    assert response.status_code == 404
    assert "No hospital facilities" in response.json()["detail"]


def test_dispatch_persists_status_and_rejects_wrong_facility(client, monkeypatch, tmp_path):
    _use_custom_dataset(
        monkeypatch,
        tmp_path,
        [
            _facility("osm/node/21", "Near Hospital", "hospital", 12.9762, 77.6074),
            _facility("osm/node/22", "Far Hospital", "hospital", 12.9900, 77.6300),
            _facility("osm/node/23", "City Police", "police_station", 12.9757, 77.6069),
        ],
    )
    report = _create_report(client, category=1)
    nearest = client.get(f"/api/reports/{report['id']}/nearest-responders").json()
    hospital_id = nearest["candidates"][0]["facility_id"]

    facilities = client.get("/api/facilities").json()
    by_name = {item["name"]: item for item in facilities}
    police_id = by_name["City Police"]["id"]

    wrong = client.post(
        f"/api/reports/{report['id']}/dispatches", json={"facility_id": police_id}
    )
    assert wrong.status_code == 400
    assert "requires a Hospital" in wrong.json()["detail"]

    missing = client.post(
        f"/api/reports/{report['id']}/dispatches", json={"facility_id": 999999}
    )
    assert missing.status_code == 404

    created = client.post(
        f"/api/reports/{report['id']}/dispatches", json={"facility_id": hospital_id}
    )
    assert created.status_code == 201, created.text
    dispatch = created.json()
    assert dispatch["report_id"] == report["id"]
    assert dispatch["facility_id"] == hospital_id
    assert dispatch["facility"]["name"] == "Near Hospital"
    assert dispatch["responder_category"] == "hospital"
    assert dispatch["responder_category_label"] == "Hospital"
    assert dispatch["status"] == "dispatch_initiated"
    assert dispatch["status_label"] == "Dispatch initiated"
    assert dispatch["simulated"] is True
    assert "simulation" in dispatch["simulation_notice"].lower()
    assert dispatch["distance_m"] > 0
    assert dispatch["eta_minutes"] >= 1
    assert len(dispatch["route_geometry"]) >= 2
    assert dispatch["route_geometry"][0] == pytest.approx(
        [dispatch["facility"]["lat"], dispatch["facility"]["lon"]], abs=1e-6
    )
    assert dispatch["route_geometry"][-1] == pytest.approx([INCIDENT_LAT, INCIDENT_LON], abs=1e-6)
    assert dispatch["created_at"] and dispatch["updated_at"]

    # Simulate a server/process restart: dispose pooled connections and reload.
    engine.dispose()
    persisted = client.get(f"/api/reports/{report['id']}/dispatches")
    assert persisted.status_code == 200, persisted.text
    rows = persisted.json()
    assert len(rows) == 1
    assert rows[0]["id"] == dispatch["id"]
    assert rows[0]["status"] == "dispatch_initiated"

    progress = client.patch(
        f"/api/dispatches/{dispatch['id']}", json={"status": "in_progress"}
    )
    assert progress.status_code == 200, progress.text
    assert progress.json()["status"] == "in_progress"
    assert progress.json()["status_label"] == "Simulated response in progress"

    completed = client.patch(
        f"/api/dispatches/{dispatch['id']}", json={"status": "completed"}
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"
    assert completed.json()["status_label"] == "Completed (simulation)"

    invalid = client.patch(
        f"/api/dispatches/{dispatch['id']}", json={"status": "real_world_dispatched"}
    )
    assert invalid.status_code == 422

    missing_dispatch = client.patch("/api/dispatches/999999", json={"status": "completed"})
    assert missing_dispatch.status_code == 404

    after_restart = client.get(f"/api/reports/{report['id']}/dispatches").json()
    assert after_restart[0]["status"] == "completed"
    assert after_restart[0]["facility"]["name"] == "Near Hospital"
