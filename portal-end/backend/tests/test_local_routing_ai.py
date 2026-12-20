"""Offline Bengaluru road routing and deterministic emergency intelligence tests.

These tests never use Gemini or external network services: environment is
isolated to a temporary SQLite DB and an empty GEMINI_API_KEY before importing
the application.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="net0-local-routing-ai-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["AUDIO_STORAGE_DIR"] = str(_TMP / "audio")
os.environ["ENABLE_BLE"] = "0"
os.environ["SEED_DEMO_DATA"] = "0"
os.environ["DEBUG"] = "0"
os.environ["GEMINI_API_KEY"] = ""

from fastapi.testclient import TestClient  # noqa: E402

import ai.agent as ai_agent  # noqa: E402
import ai.llm as ai_llm  # noqa: E402
import main  # noqa: E402
from database import Base, SessionLocal, engine  # noqa: E402
from models import Report  # noqa: E402
from services import local_routing, osrm  # noqa: E402

main.ENABLE_BLE = False


@pytest.fixture(autouse=True)
def isolated_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    return TestClient(main.app, headers={"Authorization": f"Bearer {os.environ['CLAMOR_ADMIN_TOKEN']}"})


def _payload(msg_id: int, **overrides) -> dict:
    data = {
        "msg_id": msg_id,
        "user_id": 4000 + (msg_id % 100),
        "origin": 3,
        "path": [3],
        "category": 3,
        "people": 4,
        "needs": 3,
        "gps_lat": 12.9756,
        "gps_lon": 77.6068,
        "gps_accuracy": 10,
        "location": "MG Road",
        "message": "Fire and smoke, someone trapped",
        "status": "received",
        "name": "Offline Reporter",
    }
    data.update(overrides)
    return data


def test_local_road_routing_defaults_to_bundled_bengaluru_graph(monkeypatch):
    monkeypatch.delenv("ROAD_ROUTING_BACKEND", raising=False)
    monkeypatch.delenv("OSRM_BASE_URL", raising=False)
    monkeypatch.setattr(
        osrm,
        "_get_json",
        lambda *args, **kwargs: pytest.fail("local routing must not call the network"),
    )
    local_routing.clear_graph_cache()

    assert osrm.road_routing_backend() == "local"
    route = osrm.get_road_route(12.9756, 77.6068, 12.9794, 77.5907)
    assert route.distance_m > 100.0
    assert route.duration_s > 0.0
    assert len(route.geometry) >= 2
    assert route.geometry[0] == [12.9756, 77.6068]
    assert route.geometry[-1] == [12.9794, 77.5907]

    with pytest.raises(osrm.OsrmError, match="outside the bundled Bengaluru"):
        osrm.get_road_route(33.7490, -84.3880, 33.7600, -84.3800)


def test_offline_endpoints_triage_plan_brief_and_never_persist_local_ai_fields(
    client, monkeypatch
):
    created = client.post("/api/reports", json=_payload(700001))
    assert created.status_code == 201, created.text
    report_id = created.json()["id"]

    triage = client.post(
        "/api/ai/local/triage",
        json={
            "category": 3,
            "people": 4,
            "needs": 3,
            "location": "MG Road",
            "message": "Fire and smoke, someone trapped",
        },
    )
    assert triage.status_code == 200, triage.text
    triage_body = triage.json()
    assert triage_body["status"] == "local"
    assert triage_body["ai_category"] == 3
    assert triage_body["ai_priority"] == 5
    assert "fire_rescue" in triage_body["ai_responders"]
    assert "smoke" in triage_body["ai_summary"].lower()

    brief = client.get("/api/ai/brief")
    assert brief.status_code == 200, brief.text
    brief_body = brief.json()
    assert brief_body["source"] == "local"
    assert brief_body["report_count"] == 1
    assert "Offline deterministic brief" in brief_body["summary"]
    assert brief_body["highlights"]

    run = client.post("/api/ai/agent/run", json={"report_id": report_id})
    assert run.status_code == 200, run.text
    run_body = run.json()
    assert run_body["status"] == "fallback"
    assert run_body["plan"]["source"] == "local"
    assert run_body["plan"]["priority"] == 5
    assert run_body["plan"]["title"].startswith("Fire emergency")
    assert run_body["brief"]["source"] == "local"

    local_brief = client.get("/api/ai/local/brief")
    assert local_brief.status_code == 200
    assert local_brief.json()["source"] == "local"

    local_plan = client.get(f"/api/ai/local/rescue-plan/{report_id}")
    assert local_plan.status_code == 200
    assert local_plan.json()["plan"]["source"] == "local"
    assert local_plan.json()["status"] == "fallback"

    local_run = client.post("/api/ai/local/agent/run", json={"report_id": report_id})
    assert local_run.status_code == 200
    assert local_run.json()["plan"]["source"] == "local"

    preview = client.post("/api/ai/check-in/preview", json={"report_id": report_id})
    assert preview.status_code == 200
    assert preview.json()["text"]

    with SessionLocal() as db:
        row = db.get(Report, report_id)
        assert row.ai_summary is None
        assert row.ai_priority is None
        assert row.ai_responders is None


def test_offline_dispatcher_uses_local_rules(client, monkeypatch):
    created = client.post("/api/reports", json=_payload(700101))
    assert created.status_code == 201, created.text
    report_id = created.json()["id"]

    first = client.post(
        "/api/ai/dispatcher/next",
        json={"queued_report_ids": [], "suppressed_user_ids": []},
    )
    assert first.status_code == 200, first.text
    action = first.json()
    assert action["type"] == "queue"
    assert action["report_ids"] == [report_id]
    assert action["source"] == "local"
    assert action["gemini_ok"] is False

    second = client.post(
        "/api/ai/dispatcher/next",
        json={"queued_report_ids": [report_id], "suppressed_user_ids": []},
    )
    assert second.status_code == 200, second.text
    action = second.json()
    assert action["type"] == "dispatch"
    assert action["source"] == "local"
    assert action["gemini_ok"] is False


def test_gemini_failure_uses_local_plan_without_persisting_ai_fields(
    client, monkeypatch
):
    created = client.post("/api/reports", json=_payload(700201))
    assert created.status_code == 201, created.text
    report_id = created.json()["id"]

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    # Keep background report AI in cooldown so no network call is attempted,
    # and make the foreground plan call return no text (offline failure).
    monkeypatch.setattr(ai_llm, "_cooldown_until", time.monotonic() + 60.0)
    monkeypatch.setattr(ai_agent, "call_llm", lambda *args, **kwargs: None)

    response = client.post("/api/ai/agent/run", json={"report_id": report_id})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "fallback"
    assert body["plan"]["source"] == "local"
    assert body["brief"]["source"] == "local"

    with SessionLocal() as db:
        row = db.get(Report, report_id)
        assert row.ai_summary is None
        assert row.ai_priority is None
        assert row.ai_responders is None


def test_responder_recommendation_uses_local_road_graph_offline(client, monkeypatch):
    monkeypatch.delenv("ROAD_ROUTING_BACKEND", raising=False)
    monkeypatch.delenv("OSRM_BASE_URL", raising=False)
    monkeypatch.setattr(
        osrm,
        "_get_json",
        lambda *args, **kwargs: pytest.fail("offline assignment must not call OSRM"),
    )
    report = client.post("/api/reports", json=_payload(700301)).json()
    responder = client.post(
        "/api/responders",
        json={
            "name": "Local Medic",
            "specialisation": "fire_rescue",
            "availability": "AVAILABLE",
            "lat": 12.9760,
            "lon": 77.6050,
        },
    )
    assert responder.status_code == 201, responder.text

    rec = client.post(f"/api/reports/{report['id']}/responders/recommend")
    assert rec.status_code == 200, rec.text
    body = rec.json()
    assert body["candidates"], body
    candidate = body["candidates"][0]
    assert candidate["responder_id"] == responder.json()["id"]
    assert candidate["distance_m"] > 0
    assert candidate["eta_minutes"] > 0
    assert len(candidate["route_geometry"]) >= 2
