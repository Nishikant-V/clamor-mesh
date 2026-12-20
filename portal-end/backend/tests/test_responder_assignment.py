"""Smart Responder Assignment tests.

OSRM is mocked so tests verify real coordinate plumbing, deterministic
ranking, route parsing, failure handling, assignment persistence and
duplicate prevention without network access.
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="net0-responder-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["AUDIO_STORAGE_DIR"] = str(_TMP / "audio")
os.environ["ENABLE_BLE"] = "0"
os.environ["SEED_DEMO_DATA"] = "0"
os.environ["DEBUG"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from database import Base, SessionLocal, engine  # noqa: E402
from models import Assignment, Report, Responder  # noqa: E402
from services import osrm  # noqa: E402

main.ENABLE_BLE = False

REPORT_LAT = 12.9716
REPORT_LON = 77.5946


@pytest.fixture(autouse=True)
def isolated_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    return TestClient(main.app, headers={"Authorization": f"Bearer {os.environ['CLAMOR_ADMIN_TOKEN']}"})


_msg_counter = 1000


def _create_report(client: TestClient, **overrides) -> dict:
    global _msg_counter
    _msg_counter += 1
    payload = {
        "msg_id": _msg_counter,
        "user_id": 500 + (_msg_counter % 100),
        "origin": 1,
        "path": [1],
        "category": 1,  # Medical
        "people": 1,
        "needs": 0,
        "gps_lat": REPORT_LAT,
        "gps_lon": REPORT_LON,
        "gps_accuracy": 10,
        "location": "Test junction",
        "message": "Need medical help",
        "status": "received",
        "name": "Test Reporter",
    }
    payload.update(overrides)
    response = client.post("/api/reports", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _create_responder(client: TestClient, **overrides) -> dict:
    payload = {
        "name": "Responder",
        "specialisation": "medical_ems",
        "availability": "AVAILABLE",
        "lat": 12.9750,
        "lon": 77.5980,
    }
    payload.update(overrides)
    response = client.post("/api/responders", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _set_responder(client: TestClient, responder_id: int, **patch) -> dict:
    response = client.patch(f"/api/responders/{responder_id}", json=patch)
    assert response.status_code == 200, response.text
    return response.json()


def _mock_routes(monkeypatch, specs: dict[int, dict]):
    """Mock OSRM routes keyed by responder id, recording every call."""
    calls: list[dict] = []

    def fake(origin_lat, origin_lon, dest_lat, dest_lon):
        calls.append(
            {
                "origin_lat": origin_lat,
                "origin_lon": origin_lon,
                "destination_lat": dest_lat,
                "destination_lon": dest_lon,
            }
        )
        for responder_id, spec in specs.items():
            if (
                abs(origin_lat - spec["lat"]) < 1e-6
                and abs(origin_lon - spec["lon"]) < 1e-6
            ):
                return osrm.RoadRoute(
                    distance_m=spec["distance_m"],
                    duration_s=spec["duration_s"],
                    geometry=spec["geometry"],
                )
        raise osrm.OsrmError("Unexpected responder coordinates in test")

    monkeypatch.setattr(osrm, "get_road_route", fake)
    return calls


def test_recommendations_filter_ineligible_and_rank_top_three(client, monkeypatch):
    report = _create_report(client)

    # Four eligible responders with distinct road ETAs.
    r_fast = _create_responder(
        client,
        name="Medic Fast",
        specialisation="medical_ems",
        lat=12.9800,
        lon=77.6100,
    )
    r_mid = _create_responder(
        client,
        name="Medic Mid",
        specialisation="medical_ems",
        lat=12.9750,
        lon=77.5980,
    )
    r_fire = _create_responder(
        client,
        name="Fire Fast",
        specialisation="fire_rescue",
        lat=12.9700,
        lon=77.6000,
    )
    r_slow = _create_responder(
        client,
        name="Medic Slow",
        specialisation="medical_ems",
        lat=12.9600,
        lon=77.5800,
    )

    # Responders that must be filtered out of both calls and results.
    r_offline = _create_responder(
        client, name="Offline", availability="OFFLINE", lat=12.9701, lon=77.5901
    )
    r_busy = _create_responder(
        client, name="Busy", availability="BUSY", lat=12.9702, lon=77.5902
    )
    r_assigned = _create_responder(
        client, name="Assigned", availability="ASSIGNED", lat=12.9703, lon=77.5903
    )
    r_no_gps = _create_responder(client, name="No GPS", lat=None, lon=None)
    r_stale = _create_responder(
        client, name="Stale GPS", lat=12.9704, lon=77.5904
    )

    with SessionLocal() as db:
        stale_row = db.get(Responder, r_stale["id"])
        stale_row.gps_updated_at = datetime.now(timezone.utc) - timedelta(minutes=30)
        db.commit()

    specs = {
        r_fast["id"]: {
            "lat": 12.9800,
            "lon": 77.6100,
            "distance_m": 4200.0,
            "duration_s": 180.0,
            "geometry": [[12.9800, 77.6100], [12.9755, 77.6020], [REPORT_LAT, REPORT_LON]],
        },
        r_mid["id"]: {
            "lat": 12.9750,
            "lon": 77.5980,
            "distance_m": 2100.0,
            "duration_s": 300.0,
            "geometry": [[12.9750, 77.5980], [REPORT_LAT, REPORT_LON]],
        },
        r_fire["id"]: {
            "lat": 12.9700,
            "lon": 77.6000,
            "distance_m": 800.0,
            "duration_s": 120.0,
            "geometry": [[12.9700, 77.6000], [REPORT_LAT, REPORT_LON]],
        },
        r_slow["id"]: {
            "lat": 12.9600,
            "lon": 77.5800,
            "distance_m": 6000.0,
            "duration_s": 600.0,
            "geometry": [[12.9600, 77.5800], [REPORT_LAT, REPORT_LON]],
        },
    }
    calls = _mock_routes(monkeypatch, specs)

    response = client.post(f"/api/reports/{report['id']}/responders/recommend")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["report_id"] == report["id"]
    assert data["required_specialisations"] == ["medical_ems"]

    # Only the four eligible responders were routed, using their real GPS and
    # the real emergency report coordinates.
    routed_coords = {(c["origin_lat"], c["origin_lon"]) for c in calls}
    assert routed_coords == {
        (12.9800, 77.6100),
        (12.9750, 77.5980),
        (12.9700, 77.6000),
        (12.9600, 77.5800),
    }
    assert all(
        c["destination_lat"] == REPORT_LAT and c["destination_lon"] == REPORT_LON
        for c in calls
    )
    excluded_ids = {
        r_offline["id"],
        r_busy["id"],
        r_assigned["id"],
        r_no_gps["id"],
        r_stale["id"],
    }
    assert not (excluded_ids & {c["responder_id"] for c in data["candidates"]})

    # Deterministic 40/40/20 ranking: fastest match (95), slower match (85),
    # then fastest mismatch (60) beats slowest match (60) on the ETA tie-break.
    candidates = data["candidates"]
    assert [c["responder_id"] for c in candidates] == [
        r_fast["id"],
        r_mid["id"],
        r_fire["id"],
    ]
    assert [c["score"] for c in candidates] == [95.0, 85.0, 60.0]
    assert [c["distance_m"] for c in candidates] == [4200.0, 2100.0, 800.0]
    assert [c["duration_s"] for c in candidates] == [180.0, 300.0, 120.0]
    assert [c["eta_minutes"] for c in candidates] == [3, 5, 2]
    assert candidates[0]["route_geometry"] == specs[r_fast["id"]]["geometry"]
    assert candidates[0]["name"] == "Medic Fast"
    assert candidates[0]["specialisation"] == "medical_ems"
    assert candidates[0]["availability"] == "AVAILABLE"
    assert "Specialisation match" in candidates[0]["explanation"]
    assert "fastest" not in candidates[0]["explanation"]
    assert "fastest" not in candidates[1]["explanation"]
    assert "Specialisation mismatch" in candidates[2]["explanation"]
    assert "fastest" in candidates[2]["explanation"]
    assert "available" in candidates[2]["explanation"]


def test_osrm_route_parsing_and_configurable_endpoint(monkeypatch):
    payload = {
        "code": "Ok",
        "routes": [
            {
                "distance": 1234.5,
                "duration": 321.0,
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [77.5946, 12.9716],
                        [77.6000, 12.9750],
                        [77.6100, 12.9800],
                    ],
                },
            }
        ],
    }
    parsed = osrm.parse_osrm_route(payload)
    assert parsed.distance_m == 1234.5
    assert parsed.duration_s == 321.0
    # GeoJSON lon/lat is converted to Leaflet lat/lon.
    assert parsed.geometry == [
        [12.9716, 77.5946],
        [12.9750, 77.6000],
        [12.9800, 77.6100],
    ]

    captured: dict = {}

    def fake_get_json(url, timeout):
        captured["url"] = url
        captured["timeout"] = timeout
        return payload

    monkeypatch.setenv("OSRM_BASE_URL", "http://osrm.test:5000/")
    monkeypatch.setenv("OSRM_TIMEOUT_SECONDS", "3")
    monkeypatch.setattr(osrm, "_get_json", fake_get_json)

    route = osrm.get_road_route(12.9716, 77.5946, 12.9800, 77.6100)
    assert route == parsed
    assert captured["timeout"] == 3.0
    assert captured["url"].startswith(
        "http://osrm.test:5000/route/v1/driving/77.594600,12.971600;77.610000,12.980000?"
    )
    assert "overview=full" in captured["url"]
    assert "geometries=geojson" in captured["url"]

    with pytest.raises(osrm.OsrmError):
        osrm.parse_osrm_route({"code": "NoRoute", "routes": []})
    with pytest.raises(osrm.OsrmError):
        osrm.parse_osrm_route({"code": "Ok", "routes": [{"distance": 1, "duration": 1}]})
    with pytest.raises(osrm.OsrmError):
        osrm.parse_osrm_route(
            {
                "code": "Ok",
                "routes": [
                    {
                        "distance": 1,
                        "duration": 1,
                        "geometry": {"type": "LineString", "coordinates": [[0, 0]]},
                    }
                ],
            }
        )


def test_osrm_failure_returns_502_and_saves_nothing(client, monkeypatch):
    report = _create_report(client)
    responder = _create_responder(client, name="Medic One")

    def failing_route(*args, **kwargs):
        raise osrm.OsrmError("Routing service is unreachable.")

    monkeypatch.setattr(osrm, "get_road_route", failing_route)

    rec = client.post(f"/api/reports/{report['id']}/responders/recommend")
    assert rec.status_code == 502
    assert "routing" in rec.json()["detail"].lower()

    assigned = client.post(
        f"/api/reports/{report['id']}/assignments",
        json={"responder_id": responder["id"]},
    )
    assert assigned.status_code == 502
    assert "assignment was saved" in assigned.json()["detail"].lower()

    with SessionLocal() as db:
        assert db.query(Assignment).count() == 0
        row = db.get(Responder, responder["id"])
        assert row.availability == "AVAILABLE"


def test_report_without_gps_cannot_be_routed_or_assigned(client, monkeypatch):
    report = _create_report(client, gps_lat=None, gps_lon=None)
    responder = _create_responder(client, name="Medic One")
    calls = _mock_routes(
        monkeypatch,
        {
            responder["id"]: {
                "lat": 12.9750,
                "lon": 77.5980,
                "distance_m": 1000.0,
                "duration_s": 120.0,
                "geometry": [[12.9750, 77.5980], [REPORT_LAT, REPORT_LON]],
            }
        },
    )

    rec = client.post(f"/api/reports/{report['id']}/responders/recommend")
    assert rec.status_code == 400
    assert "gps" in rec.json()["detail"].lower()

    assigned = client.post(
        f"/api/reports/{report['id']}/assignments",
        json={"responder_id": responder["id"]},
    )
    assert assigned.status_code == 400
    assert calls == []
    with SessionLocal() as db:
        assert db.query(Assignment).count() == 0


def test_assignment_persists_updates_availability_and_prevents_duplicates(
    client, monkeypatch
):
    report = _create_report(client)
    responder = _create_responder(client, name="Medic One")
    other = _create_responder(
        client, name="Medic Two", lat=12.9760, lon=77.5990
    )
    second_report = _create_report(
        client, msg_id=999999, user_id=777, gps_lat=12.9720, gps_lon=77.5950
    )

    geometry = [[12.9750, 77.5980], [12.9730, 77.5960], [REPORT_LAT, REPORT_LON]]
    specs = {
        responder["id"]: {
            "lat": 12.9750,
            "lon": 77.5980,
            "distance_m": 2500.0,
            "duration_s": 240.0,
            "geometry": geometry,
        },
        other["id"]: {
            "lat": 12.9760,
            "lon": 77.5990,
            "distance_m": 2600.0,
            "duration_s": 260.0,
            "geometry": [[12.9760, 77.5990], [REPORT_LAT, REPORT_LON]],
        },
    }
    _mock_routes(monkeypatch, specs)

    # Recommendation has both eligible candidates.
    rec = client.post(f"/api/reports/{report['id']}/responders/recommend")
    assert rec.status_code == 200
    assert len(rec.json()["candidates"]) == 2

    # Assign selected responder.
    created = client.post(
        f"/api/reports/{report['id']}/assignments",
        json={"responder_id": responder["id"]},
    )
    assert created.status_code == 201, created.text
    assignment = created.json()
    assert assignment["report_id"] == report["id"]
    assert assignment["responder_id"] == responder["id"]
    assert assignment["active"] is True
    assert assignment["distance_m"] == 2500.0
    assert assignment["duration_s"] == 240.0
    assert assignment["eta_minutes"] == 4
    assert assignment["score"] == 100.0
    assert assignment["route_geometry"] == geometry
    assert assignment["responder"]["id"] == responder["id"]
    assert assignment["responder"]["availability"] == "ASSIGNED"
    assert assignment["assigned_at"]

    with SessionLocal() as db:
        rows = db.query(Assignment).all()
        assert len(rows) == 1
        saved = rows[0]
        assert saved.report_id == report["id"]
        assert saved.responder_id == responder["id"]
        assert saved.active is True
        assert saved.route_geometry == geometry
        assert db.get(Responder, responder["id"]).availability == "ASSIGNED"
        # SOS report fields are not altered by responder assignment.
        saved_report = db.get(Report, report["id"])
        assert saved_report.status == "received"
        assert saved_report.resolved is False
        assert saved_report.gps_lat == REPORT_LAT
        assert saved_report.gps_lon == REPORT_LON
        assert saved_report.message == "Need medical help"

    # Existing report endpoints still work unchanged.
    listed = client.get("/api/reports")
    assert listed.status_code == 200
    assert {row["id"] for row in listed.json()} >= {report["id"], second_report["id"]}
    detail = client.get(f"/api/reports/{report['id']}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "received"
    assert detail.json()["resolved"] is False

    # Saved assignment can be read back for confirmation.
    fetched = client.get(f"/api/reports/{report['id']}/assignment")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == assignment["id"]
    assert fetched.json()["route_geometry"] == geometry

    # Responder list reflects the ASSIGNED state.
    responders = client.get("/api/responders").json()
    states = {row["id"]: row["availability"] for row in responders}
    assert states[responder["id"]] == "ASSIGNED"
    assert states[other["id"]] == "AVAILABLE"

    # Duplicate active assignment for the same report is rejected.
    duplicate_report = client.post(
        f"/api/reports/{report['id']}/assignments",
        json={"responder_id": other["id"]},
    )
    assert duplicate_report.status_code == 409
    assert "already has an active" in duplicate_report.json()["detail"].lower()

    # The already-assigned responder cannot be assigned to another report.
    duplicate_responder = client.post(
        f"/api/reports/{second_report['id']}/assignments",
        json={"responder_id": responder["id"]},
    )
    assert duplicate_responder.status_code == 409

    # Assigned responder is filtered out of fresh recommendations.
    rec2 = client.post(f"/api/reports/{second_report['id']}/responders/recommend")
    assert rec2.status_code == 200
    assert {c["responder_id"] for c in rec2.json()["candidates"]} == {other["id"]}

    with SessionLocal() as db:
        assert db.query(Assignment).count() == 1


def test_responder_location_update_makes_responder_eligible(client, monkeypatch):
    report = _create_report(client)
    responder = _create_responder(client, name="No GPS Yet", lat=None, lon=None)

    initial = client.get("/api/responders").json()
    assert initial[0]["gps_stale"] is True
    assert initial[0]["lat"] is None

    # With no GPS there is nothing to route, so an empty list is returned and
    # OSRM is never called.
    def should_not_be_called(*args, **kwargs):
        raise AssertionError("OSRM must not be called without responder GPS")

    monkeypatch.setattr(osrm, "get_road_route", should_not_be_called)
    rec = client.post(f"/api/reports/{report['id']}/responders/recommend")
    assert rec.status_code == 200
    assert rec.json()["candidates"] == []

    # Browser Geolocation API posts the single fix here.
    located = client.post(
        f"/api/responders/{responder['id']}/location",
        json={"lat": 12.9750, "lon": 77.5980},
    )
    assert located.status_code == 200, located.text
    body = located.json()
    assert body["lat"] == 12.9750
    assert body["lon"] == 77.5980
    assert body["gps_updated_at"] is not None
    assert body["gps_stale"] is False

    _mock_routes(
        monkeypatch,
        {
            responder["id"]: {
                "lat": 12.9750,
                "lon": 77.5980,
                "distance_m": 1500.0,
                "duration_s": 180.0,
                "geometry": [[12.9750, 77.5980], [REPORT_LAT, REPORT_LON]],
            }
        },
    )
    rec2 = client.post(f"/api/reports/{report['id']}/responders/recommend")
    assert rec2.status_code == 200
    assert [c["responder_id"] for c in rec2.json()["candidates"]] == [
        responder["id"]
    ]

    # Invalid coordinates are rejected by validation.
    bad = client.post(
        f"/api/responders/{responder['id']}/location",
        json={"lat": 91, "lon": 77.5980},
    )
    assert bad.status_code == 422


def test_responder_validation_and_bad_specialisation(client):
    bad_specialisation = client.post(
        "/api/responders",
        json={"name": "X", "specialisation": "not_a_real_skill", "lat": 12.97, "lon": 77.59},
    )
    assert bad_specialisation.status_code == 422

    one_coordinate = client.post(
        "/api/responders",
        json={"name": "X", "specialisation": "medical_ems", "lat": 12.97},
    )
    assert one_coordinate.status_code == 422

    missing = client.post(
        "/api/reports/999999/assignments", json={"responder_id": 1}
    )
    assert missing.status_code == 404
