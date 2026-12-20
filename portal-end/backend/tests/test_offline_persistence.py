"""Offline startup, SOS non-blocking, restart persistence, and queue durability."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="net0-offline-tests-"))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{(_TMP / 'test.db').as_posix()}")
os.environ.setdefault("AUDIO_STORAGE_DIR", str(_TMP / "audio"))
os.environ.setdefault("ENABLE_BLE", "0")
os.environ.setdefault("SEED_DEMO_DATA", "0")
os.environ.setdefault("DEBUG", "0")
os.environ["GEMINI_API_KEY"] = ""

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
import ai.agent as ai_agent  # noqa: E402
import ai.cluster as ai_cluster  # noqa: E402
import ai.llm as ai_llm  # noqa: E402
import ai.process as ai_process  # noqa: E402
from database import Base, SessionLocal, engine  # noqa: E402
from models import Message, OutboundFrame, Report  # noqa: E402
from packets import esp_manager, packet_handler  # noqa: E402
from packets.serial_schema import Category, Heartbeat, Report as ReportPacket, Role  # noqa: E402
from routes import messages as messages_route  # noqa: E402
from services import osrm  # noqa: E402

main.ENABLE_BLE = False
_REAL_ENQUEUE_BASELINE = ai_cluster.enqueue_baseline


@pytest.fixture(autouse=True)
def isolated_offline_env(monkeypatch):
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    packet_handler._packet_log.clear()
    # Report creation should not spawn live background Gemini work in tests.
    monkeypatch.setattr(ai_cluster, "enqueue_baseline", lambda *args, **kwargs: None)
    monkeypatch.setattr(packet_handler, "enqueue_baseline", lambda *args, **kwargs: None)
    yield
    packet_handler._packet_log.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def client():
    return TestClient(main.app, headers={"Authorization": f"Bearer {os.environ['CLAMOR_ADMIN_TOKEN']}"})


def _report_payload(msg_id: int, **overrides) -> dict:
    payload = {
        "msg_id": msg_id,
        "user_id": 9000 + (msg_id % 100),
        "origin": 7,
        "path": [7],
        "category": 1,
        "people": 1,
        "needs": 0,
        "gps_lat": 12.9756,
        "gps_lon": 77.6068,
        "gps_accuracy": 10,
        "location": "MG Road Metro Station",
        "message": "Need help",
        "status": "received",
        "name": "Offline Test User",
    }
    payload.update(overrides)
    return payload


def test_offline_startup_serves_health_without_ble_or_gemini(monkeypatch):
    assert main.ENABLE_BLE is False
    assert "GEMINI_API_KEY" in os.environ and os.environ["GEMINI_API_KEY"] == ""
    with TestClient(main.app, headers={"Authorization": f"Bearer {os.environ['CLAMOR_ADMIN_TOKEN']}"}) as test_client:
        assert test_client.get("/api/health").json() == {"status": "online"}
        assert test_client.get("/").json()["status"] == "online"
        stats = test_client.get("/api/stats")
        assert stats.status_code == 200
        assert stats.json()["reports"] == 0


def test_sos_creation_does_not_wait_for_gemini(client, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def slow_process(msg_id: int, **kwargs):
        started.set()
        release.wait(5.0)
        return None

    monkeypatch.setattr(ai_cluster, "enqueue_baseline", _REAL_ENQUEUE_BASELINE)
    monkeypatch.setattr(ai_process, "process_report_by_msg_id", slow_process)
    monkeypatch.setattr(
        ai_agent, "ensure_report_ai", lambda db, **kwargs: 0
    )
    monkeypatch.setattr(ai_cluster, "cluster_reports", lambda db: {})

    began = time.monotonic()
    try:
        response = client.post(
            "/api/reports", json=_report_payload(910001, user_id=9101)
        )
        elapsed = time.monotonic() - began
    finally:
        release.set()

    assert response.status_code == 201, response.text
    assert elapsed < 2.0, f"SOS creation waited {elapsed:.2f}s for background AI"
    # The SOS is durable immediately even while background AI is blocked.
    assert started.wait(2.0)
    listed = client.get("/api/reports?user_id=9101")
    assert listed.status_code == 200
    assert any(item["msg_id"] == 910001 for item in listed.json())


def test_core_records_and_messages_survive_app_restart(client, monkeypatch, tmp_path):
    audio_dir = tmp_path / "audio"
    monkeypatch.setattr(messages_route, "AUDIO_STORAGE_DIR", audio_dir)
    monkeypatch.setattr(messages_route, "queue_downlink", lambda framed: False)

    report_response = client.post(
        "/api/reports",
        json=_report_payload(920001, user_id=9201),
    )
    assert report_response.status_code == 201, report_response.text
    report = report_response.json()

    responder_response = client.post(
        "/api/responders",
        json={
            "name": "Offline Medic",
            "specialisation": "medical_ems",
            "availability": "AVAILABLE",
            "lat": 12.9760,
            "lon": 77.6070,
        },
    )
    assert responder_response.status_code == 201, responder_response.text
    responder = responder_response.json()

    def fake_route(origin_lat, origin_lon, dest_lat, dest_lon):
        return osrm.RoadRoute(
            distance_m=350.0,
            duration_s=90.0,
            geometry=[[origin_lat, origin_lon], [dest_lat, dest_lon]],
        )

    monkeypatch.setattr(osrm, "get_road_route", fake_route)
    assignment_response = client.post(
        f"/api/reports/{report['id']}/assignments",
        json={"responder_id": responder["id"]},
    )
    assert assignment_response.status_code == 201, assignment_response.text
    assignment = assignment_response.json()
    assert assignment["active"] is True

    packet_handler.handle_uplink(
        Heartbeat(
            type="heartbeat",
            node=5,
            role=Role.ACCESS,
            clients=1,
            path=[5],
            uptime_s=12,
            tx=3,
            rx=4,
            battery=88,
            neighbors=[],
        )
    )
    events = client.get("/api/network/events?event_type=node_online").json()
    assert events["total"] == 1

    text_response = client.post(
        "/api/messages/send",
        json={"user_id": 9201, "text": "Stay safe, help is coming", "sender": "Portal"},
    )
    assert text_response.status_code == 201, text_response.text
    text_message = text_response.json()
    assert text_message["status"] == "pending"

    voice_response = client.post(
        "/api/messages/voice",
        params={"user_id": 9201, "sender": "Portal", "duration_ms": 900},
        content=b"fake-audio-bytes",
        headers={"content-type": "audio/webm"},
    )
    assert voice_response.status_code == 201, voice_response.text
    voice_message = voice_response.json()
    assert voice_message["status"] == "pending"

    # Simulate a new process opening the same SQLite file.
    engine.dispose()
    with TestClient(main.app, headers={"Authorization": f"Bearer {os.environ['CLAMOR_ADMIN_TOKEN']}"}) as restarted:
        reports = restarted.get("/api/reports?user_id=9201").json()
        assert any(item["id"] == report["id"] for item in reports)

        saved_assignment = restarted.get(
            f"/api/reports/{report['id']}/assignment"
        )
        assert saved_assignment.status_code == 200
        assert saved_assignment.json()["id"] == assignment["id"]
        assert saved_assignment.json()["responder"]["availability"] == "ASSIGNED"

        responders = restarted.get("/api/responders").json()
        assert any(
            row["id"] == responder["id"] and row["availability"] == "ASSIGNED"
            for row in responders
        )

        saved_events = restarted.get(
            "/api/network/events?event_type=node_online"
        ).json()
        assert saved_events["total"] == 1
        assert saved_events["events"][0]["node_id"] == 5

        messages = restarted.get("/api/messages?user_id=9201").json()
        assert {row["id"] for row in messages} >= {
            text_message["id"],
            voice_message["id"],
        }
        audio = restarted.get(f"/api/messages/{voice_message['id']}/audio")
        assert audio.status_code == 200
        assert audio.content == b"fake-audio-bytes"


def test_gemini_failure_trips_cooldown_and_never_persists_placeholder(
    client, monkeypatch
):
    calls = {"count": 0}

    class FakeModels:
        def generate_content(self, **kwargs):
            calls["count"] += 1
            raise TimeoutError("offline timeout")

    class FakeClient:
        models = FakeModels()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_OFFLINE_COOLDOWN_SECONDS", "60")
    monkeypatch.setattr(ai_llm, "_client", lambda: FakeClient())
    monkeypatch.setattr(ai_llm, "_cooldown_until", 0.0)
    monkeypatch.setattr(ai_llm, "_last_error", None)

    assert ai_llm.call_llm("hello") is None
    assert ai_llm.llm_in_cooldown() is True
    assert calls["count"] == 1
    assert "did not respond" in (ai_llm.last_llm_error() or "")

    # During cooldown no second network attempt is made.
    assert ai_llm.call_llm("again") is None
    assert calls["count"] == 1

    monkeypatch.setattr(ai_llm, "_cooldown_until", 0.0)
    response = client.post(
        "/api/reports",
        json=_report_payload(930001, user_id=9301),
    )
    assert response.status_code == 201
    report_id = response.json()["id"]

    monkeypatch.setattr(ai_process, "call_llm", lambda *args, **kwargs: None)
    result = ai_process.process_report_by_msg_id(930001, persist=True)
    assert result is not None and result.status == "unavailable"

    with SessionLocal() as db:
        row = db.get(Report, report_id)
        assert row.ai_summary is None
        assert row.ai_priority is None
        assert row.ai_responders is None


def test_gemini_client_initialization_failure_is_safe(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(ai_llm, "_cooldown_until", 0.0)
    monkeypatch.setattr(ai_llm, "_last_error", None)

    def broken_client():
        raise ImportError("google-genai is not installed")

    monkeypatch.setattr(ai_llm, "_client", broken_client)
    assert ai_llm.call_llm("hello") is None
    assert ai_llm.llm_in_cooldown() is True
    assert "did not respond" in (ai_llm.last_llm_error() or "")


def test_slow_gemini_processing_releases_sqlite_for_new_sos(client, monkeypatch):
    created = client.post(
        "/api/reports", json=_report_payload(940001, user_id=9401)
    )
    assert created.status_code == 201, created.text
    report_id = created.json()["id"]

    started = threading.Event()
    release = threading.Event()

    def slow_process_packet(data, **kwargs):
        started.set()
        release.wait(5.0)
        return ai_process.ProcessResult(
            status="ok",
            ai_summary="Slow Gemini result",
            ai_priority=2,
            ai_category=1,
            ai_responders=["medical_ems"],
        )

    monkeypatch.setattr(ai_process, "process_packet", slow_process_packet)
    outcome: dict = {}

    def worker():
        try:
            outcome["result"] = ai_process.process_report_by_msg_id(
                940001, persist=True
            )
        except Exception as exc:  # pragma: no cover - surfaced below
            outcome["error"] = exc

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        assert started.wait(2.0)
        began = time.monotonic()
        second = client.post(
            "/api/reports", json=_report_payload(940002, user_id=9402)
        )
        elapsed = time.monotonic() - began
    finally:
        release.set()
        thread.join(5.0)

    assert second.status_code == 201, second.text
    assert elapsed < 2.0, f"New SOS waited {elapsed:.2f}s behind slow Gemini"
    assert "error" not in outcome
    assert outcome["result"].status == "ok"
    with SessionLocal() as db:
        row = db.get(Report, report_id)
        assert row.ai_summary == "Slow Gemini result"
        assert row.ai_priority == 2
        assert row.ai_responders == ["medical_ems"]


def test_durable_outbox_does_not_deadlock_report_ack_or_portal_messages(
    client, monkeypatch
):
    loop = asyncio.new_event_loop()
    queue = asyncio.Queue()
    monkeypatch.setattr(esp_manager, "_loop", loop)
    monkeypatch.setattr(esp_manager, "_downlink_queue", queue)
    monkeypatch.setattr(esp_manager, "is_ble_connected", lambda: True)
    try:
        began = time.monotonic()
        packet_handler.handle_uplink(
            ReportPacket(
                type="report",
                msg_id=950001,
                origin=7,
                path=[7],
                user_id=9501,
                category=Category.MEDICAL,
                severity=3,
                people=1,
                needs=0,
                location="MG Road",
                message="Need medical help",
            ),
            esp_manager.queue_downlink,
        )
        with SessionLocal() as db:
            report = db.query(Report).filter(Report.msg_id == 950001).one()
            assert report.acked_at is not None
            assert db.query(OutboundFrame).count() == 1

        sent = client.post(
            "/api/messages/send",
            json={"user_id": 9501, "text": "Help is on the way", "sender": "Portal"},
        )
        assert sent.status_code == 201, sent.text
        assert sent.json()["status"] == "sent"
        with SessionLocal() as db:
            assert db.query(Message).filter(Message.id == sent.json()["id"]).one().status == "sent"
            check_in = ai_agent.send_check_in(
                db, report.id, "Can you move to safety?", approved=True
            )
            assert check_in.status == "sent"
        with SessionLocal() as db:
            assert db.query(OutboundFrame).count() == 3
        elapsed = time.monotonic() - began
        assert elapsed < 2.0, f"Durable outbox blocked handlers for {elapsed:.2f}s"
    finally:
        loop.close()


def test_outbound_frame_queue_is_durable_across_restart(monkeypatch):
    frame = b"framed-downlink-payload-" * 4

    async def scenario():
        monkeypatch.setattr(esp_manager, "is_ble_connected", lambda: True)
        esp_manager._uplink_queue = None
        esp_manager._downlink_queue = asyncio.Queue()
        esp_manager._loop = asyncio.get_running_loop()

        assert esp_manager.queue_downlink(frame) is True
        await asyncio.sleep(0)

        with SessionLocal() as db:
            rows = db.query(OutboundFrame).order_by(OutboundFrame.id).all()
            assert len(rows) == 1
            assert bytes(rows[0].frame) == frame

        # Simulate a backend restart: memory queue gone, DB row remains.
        esp_manager._downlink_queue = asyncio.Queue()
        esp_manager._loop = asyncio.get_running_loop()
        assert esp_manager._restore_outbound_frames() == 1
        assert not esp_manager._downlink_queue.empty()

        class FakeClient:
            mtu_size = 23

            def __init__(self, fail=False):
                self.fail = fail
                self.writes: list[bytes] = []

            async def write_gatt_char(self, uuid, data, response=False):
                if self.fail:
                    raise RuntimeError("BLE disconnected")
                self.writes.append(bytes(data))

        failing = FakeClient(fail=True)
        with pytest.raises(RuntimeError):
            await esp_manager._flush_downlink(failing)
        with SessionLocal() as db:
            assert db.query(OutboundFrame).count() == 1
        assert not esp_manager._downlink_queue.empty()

        ok = FakeClient()
        await esp_manager._flush_downlink(ok)
        assert b"".join(ok.writes) == frame
        assert esp_manager._downlink_queue.empty()
        with SessionLocal() as db:
            assert db.query(OutboundFrame).count() == 0

    try:
        asyncio.run(scenario())
    finally:
        esp_manager._downlink_queue = None
        esp_manager._uplink_queue = None
        esp_manager._loop = None

    # No gateway connected: rejected frames are not queued or persisted.
    monkeypatch.setattr(esp_manager, "is_ble_connected", lambda: False)
    assert esp_manager.queue_downlink(b"should-not-queue") is False
    with SessionLocal() as db:
        assert db.query(OutboundFrame).count() == 0
        assert db.query(Message).count() == 0
