"""Security, RBAC, data-integrity and lifecycle regression tests.

These tests exercise the fail-closed bearer-token authentication layer, role
boundaries, ownership checks, debug-lab lockdown/cleanup, packet spoofing
defenses, deterministic dispatch/assignment lifecycle and prompt path safety.
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="net0-security-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["AUDIO_STORAGE_DIR"] = str(_TMP / "audio")
os.environ["ENABLE_BLE"] = "0"
os.environ["SEED_DEMO_DATA"] = "0"
os.environ["DEBUG"] = "0"
os.environ["GEMINI_API_KEY"] = ""

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from alembic.config import Config as AlembicConfig  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402

import ai.cluster as ai_cluster  # noqa: E402
import ai.prompts as prompt_store  # noqa: E402
import database  # noqa: E402
import main  # noqa: E402
from auth import (  # noqa: E402
    auth_is_configured,
    authenticate_authorization_header,
    get_current_principal,
)
from database import Base, SessionLocal, engine  # noqa: E402
from models import (  # noqa: E402
    Assignment,
    Dispatch,
    EmergencyFacility,
    Message,
    NetworkEvent,
    Node,
    OutboundFrame,
    Report,
    Responder,
    User,
    VoiceMessage,
)
from packets import packet_handler  # noqa: E402
from packets.serial_schema import AudioChunk, AudioMeta, MsgAck, Report as ReportPkt, UserReply  # noqa: E402
from routes import messages as messages_route  # noqa: E402
from routes.debug import router as debug_router  # noqa: E402
from services import offline_responders, osrm  # noqa: E402

main.ENABLE_BLE = False

ADMIN_TOKEN = "security-admin-token-0123456789abcdef0123456789"
RESPONDER_TOKEN = "security-responder-token-0123456789abcdef012345"
CIVILIAN_42_TOKEN = "security-civilian-42-token-0123456789abcdef01"
CIVILIAN_43_TOKEN = "security-civilian-43-token-0123456789abcdef01"

ADMIN = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
RESPONDER = {"Authorization": f"Bearer {RESPONDER_TOKEN}"}
CIV42 = {"Authorization": f"Bearer {CIVILIAN_42_TOKEN}"}
CIV43 = {"Authorization": f"Bearer {CIVILIAN_43_TOKEN}"}


@pytest.fixture(autouse=True)
def isolated_security_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAMOR_ADMIN_TOKEN", ADMIN_TOKEN)
    monkeypatch.setenv("CLAMOR_RESPONDER_TOKEN", RESPONDER_TOKEN)
    monkeypatch.setenv(
        "CLAMOR_CIVILIAN_TOKENS",
        f'{{"{CIVILIAN_42_TOKEN}": 42, "{CIVILIAN_43_TOKEN}": 43}}',
    )
    Base.metadata.drop_all(bind=engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
    Base.metadata.create_all(bind=engine)
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(messages_route, "AUDIO_STORAGE_DIR", audio_dir)
    monkeypatch.setattr(packet_handler, "MESH_AUDIO_DIR", audio_dir)
    monkeypatch.setattr(messages_route, "queue_downlink", lambda framed: True)
    monkeypatch.setattr(ai_cluster, "enqueue_baseline", lambda *a, **k: None)
    monkeypatch.setattr(ai_cluster, "enqueue_recluster", lambda *a, **k: None)
    monkeypatch.setattr(packet_handler, "enqueue_baseline", lambda *a, **k: None)
    offline_responders.clear_dataset_cache()
    monkeypatch.setattr(main, "DEBUG", False)
    yield audio_dir
    offline_responders.clear_dataset_cache()
    Base.metadata.drop_all(bind=engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")


def _client(headers: dict | None = None) -> TestClient:
    return TestClient(main.app, headers=headers or {})


def _seed_user(user_id: int, origin: int = 1) -> None:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.add(
            User(
                user_id=user_id,
                name=f"User {user_id}",
                phone="",
                origin=origin,
                first_seen=now,
                last_seen=now,
            )
        )
        db.commit()


def _seed_report(msg_id: int, user_id: int, *, origin: int = 1, category: int = 1) -> int:
    _seed_user(user_id, origin)
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        report = Report(
            msg_id=msg_id,
            attempt=0,
            user_id=user_id,
            origin=origin,
            path=[origin],
            category=category,
            people=1,
            needs=0,
            gps_lat=12.9716,
            gps_lon=77.5946,
            gps_accuracy=10,
            location="Test junction",
            message="Need help",
            status="received",
            resolved=False,
            priority=2,
            created_at=now,
        )
        db.add(report)
        db.commit()
        return report.id


def _seed_message(
    msg_id: int,
    user_id: int,
    *,
    direction: str = "downlink",
    target_node: int | None = 1,
    status: str = "pending",
) -> int:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        message = Message(
            msg_id=msg_id,
            direction=direction,
            user_id=user_id,
            reply_to=0,
            target_node=target_node,
            path=None,
            sender="Portal",
            text="Hello",
            status=status,
            created_at=now,
        )
        db.add(message)
        db.commit()
        return message.id


def _report_payload(msg_id: int, user_id: int = 42, **overrides) -> dict:
    payload = {
        "msg_id": msg_id,
        "attempt": 0,
        "user_id": user_id,
        "origin": 1,
        "path": [1],
        "category": 1,
        "people": 1,
        "needs": 0,
        "gps_lat": 12.9716,
        "gps_lon": 77.5946,
        "gps_accuracy": 10,
        "location": "MG Road",
        "message": "Need emergency help",
        "status": "received",
        "name": "Test User",
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# Authentication configuration / fail-closed behavior
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("endpoint", ["/api/auth/me", "/api/users", "/api/reports", "/api/messages"])
def test_protected_endpoints_fail_closed_when_auth_unconfigured(monkeypatch, endpoint):
    for var in ("CLAMOR_ADMIN_TOKEN", "CLAMOR_RESPONDER_TOKEN", "CLAMOR_CIVILIAN_TOKENS"):
        monkeypatch.delenv(var, raising=False)
    assert auth_is_configured() is False
    client = _client()
    response = client.get(endpoint)
    assert response.status_code == 503, response.text
    response = client.get(endpoint, headers={"Authorization": "Bearer anything"})
    assert response.status_code == 503, response.text


def test_health_and_root_remain_public_without_auth(monkeypatch):
    for var in ("CLAMOR_ADMIN_TOKEN", "CLAMOR_RESPONDER_TOKEN", "CLAMOR_CIVILIAN_TOKENS"):
        monkeypatch.delenv(var, raising=False)
    client = _client()
    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200


@pytest.mark.parametrize(
    "bad_value",
    [
        "not-json",
        "[]",
        '"token-as-string"',
        '{"some-token": 0}',
        '{"some-token": 65536}',
        '{"some-token": true}',
        '{"some-token": "42"}',
    ],
)
def test_malformed_civilian_token_config_fails_closed(monkeypatch, bad_value):
    monkeypatch.setenv("CLAMOR_CIVILIAN_TOKENS", bad_value)
    client = _client()
    response = client.get("/api/auth/me", headers=ADMIN)
    assert response.status_code == 503, response.text


def test_duplicate_configured_tokens_fail_closed(monkeypatch):
    monkeypatch.setenv("CLAMOR_ADMIN_TOKEN", "shared-secret-token")
    monkeypatch.setenv("CLAMOR_RESPONDER_TOKEN", "shared-secret-token")
    client = _client()
    response = client.get("/api/auth/me", headers={"Authorization": "Bearer shared-secret-token"})
    assert response.status_code == 503, response.text


def test_missing_or_invalid_bearer_returns_401_and_www_authenticate():
    client = _client()
    for headers in ({}, {"Authorization": "Bearer wrong-token"}, {"Authorization": "Basic abc"}):
        response = client.get("/api/auth/me", headers=headers)
        assert response.status_code == 401, (headers, response.text)
        assert response.headers.get("www-authenticate") == "Bearer"


def test_auth_me_reports_each_role_identity():
    client = _client()
    admin = client.get("/api/auth/me", headers=ADMIN)
    assert admin.status_code == 200
    assert admin.json() == {"role": "admin", "subject": "admin", "user_id": None}

    responder = client.get("/api/auth/me", headers=RESPONDER)
    assert responder.status_code == 200
    assert responder.json()["role"] == "responder"

    civilian = client.get("/api/auth/me", headers=CIV42)
    assert civilian.status_code == 200
    assert civilian.json() == {"role": "civilian", "subject": "user:42", "user_id": 42}


def test_authenticate_authorization_header_helper():
    assert authenticate_authorization_header(f"Bearer {ADMIN_TOKEN}").role == "admin"
    with pytest.raises(Exception) as excinfo:
        authenticate_authorization_header("Bearer wrong")
    assert getattr(excinfo.value, "status_code", None) == 401


# ---------------------------------------------------------------------------
# RBAC / ownership
# ---------------------------------------------------------------------------


def test_users_rbac_and_scope():
    _seed_user(42)
    _seed_user(43)
    client = _client()

    assert client.get("/api/users", headers=ADMIN).status_code == 200
    assert client.get("/api/users", headers=RESPONDER).status_code == 200
    assert client.get("/api/users", headers=CIV42).status_code == 403

    assert client.get("/api/users/42", headers=CIV42).status_code == 200
    assert client.get("/api/users/43", headers=CIV42).status_code == 404
    assert client.get("/api/users/43", headers=RESPONDER).status_code == 200

    assert client.patch("/api/users/42", headers=CIV42, json={"name": "Self Edit"}).status_code == 200
    assert client.patch("/api/users/43", headers=CIV42, json={"name": "Other Edit"}).status_code == 403

    assert client.post("/api/users", headers=RESPONDER, json={"user_id": 44}).status_code == 403
    assert client.post("/api/users", headers=CIV42, json={"user_id": 44}).status_code == 403
    assert client.post("/api/users", headers=ADMIN, json={"user_id": 44}).status_code == 201

    assert client.delete("/api/users/44", headers=RESPONDER).status_code == 403
    assert client.delete("/api/users/44", headers=CIV42).status_code == 403
    assert client.delete("/api/users/44", headers=ADMIN).status_code == 204


def test_admin_only_node_routes():
    client = _client()
    for headers in (RESPONDER, CIV42):
        assert client.post("/api/nodes", headers=headers, json={"node_id": 5}).status_code == 403
    created = client.post("/api/nodes", headers=ADMIN, json={"node_id": 5})
    assert created.status_code == 201
    assert client.patch("/api/nodes/5", headers=RESPONDER, json={"clients": 2}).status_code == 403
    assert client.patch("/api/nodes/5", headers=ADMIN, json={"clients": 2}).status_code == 200
    assert client.delete("/api/nodes/5", headers=RESPONDER).status_code == 403
    assert client.delete("/api/nodes/5", headers=ADMIN).status_code == 204


def test_report_rbac_and_ownership():
    report1 = _seed_report(101, 42)
    report2 = _seed_report(102, 43, origin=2)
    client = _client()

    listed = client.get("/api/reports", headers=CIV42)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [report1]

    assert client.get("/api/reports", params={"user_id": 43}, headers=CIV42).status_code == 403
    assert client.get(f"/api/reports/{report2}", headers=CIV42).status_code == 404
    assert client.get(f"/api/reports/{report2}", headers=RESPONDER).status_code == 200

    # Civilians may edit descriptive fields on their own report...
    ok_patch = client.patch(
        f"/api/reports/{report1}",
        headers=CIV42,
        json={"people": 3, "message": "Updated details"},
    )
    assert ok_patch.status_code == 200
    assert ok_patch.json()["people"] == 3

    # ...but not dispatch, resolution, category, or AI triage fields.
    for forbidden in (
        {"status": "resolved"},
        {"resolved": True},
        {"category": 3},
        {"ai_priority": 1},
        {"ai_summary": "spoofed"},
        {"ai_responders": ["fire_rescue"]},
        {"origin": 2},
        {"path": [2]},
    ):
        response = client.patch(f"/api/reports/{report1}", headers=CIV42, json=forbidden)
        assert response.status_code == 403, (forbidden, response.text)

    assert client.patch(f"/api/reports/{report2}", headers=CIV42, json={"people": 2}).status_code == 404
    assert client.delete(f"/api/reports/{report1}", headers=CIV42).status_code == 403
    assert client.delete(f"/api/reports/{report1}", headers=RESPONDER).status_code == 403

    assert client.post("/api/reports", headers=CIV42, json=_report_payload(201, 43)).status_code == 403
    assert (
        client.post(
            "/api/reports",
            headers=CIV42,
            json=_report_payload(202, 42, ai_priority=1),
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/reports",
            headers=CIV42,
            json=_report_payload(203, 42, status="resolved"),
        ).status_code
        == 403
    )
    created = client.post("/api/reports", headers=CIV42, json=_report_payload(204, 42))
    assert created.status_code == 201, created.text
    assert created.json()["user_id"] == 42

    assert client.delete(f"/api/reports/{report1}", headers=ADMIN).status_code == 204


def test_message_rbac_and_audio_ownership(isolated_security_env):
    _seed_user(42, 1)
    _seed_user(43, 2)
    own_msg = _seed_message(301, 42)
    other_msg = _seed_message(302, 43)
    client = _client()

    listed = client.get("/api/messages", headers=CIV42)
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [own_msg]

    assert client.get("/api/messages", params={"user_id": 43}, headers=CIV42).status_code == 403
    assert client.get(f"/api/messages/{other_msg}", headers=CIV42).status_code == 404
    assert client.get(f"/api/messages/{own_msg}", headers=CIV42).status_code == 200
    assert client.get("/api/messages/upstream/43", headers=CIV42).status_code == 403
    assert client.get("/api/messages/downstream/43", headers=CIV42).status_code == 403
    assert client.post("/api/messages/send", headers=CIV42, json={"user_id": 43, "text": "x"}).status_code == 403
    assert client.post("/api/messages", headers=CIV42, json={"text": "x"}).status_code == 403
    assert client.patch(f"/api/messages/{own_msg}", headers=CIV42, json={"text": "x"}).status_code == 403
    assert client.delete(f"/api/messages/{own_msg}", headers=CIV42).status_code == 403

    assert client.post("/api/messages/send", headers=RESPONDER, json={"user_id": 43, "text": "hello"}).status_code == 201
    assert client.delete(f"/api/messages/{own_msg}", headers=RESPONDER).status_code == 403
    assert client.delete(f"/api/messages/{own_msg}", headers=ADMIN).status_code == 204

    # Voice audio retrieval is scoped to the owner (and operators).
    audio = isolated_security_env / "owned.webm"
    audio.write_bytes(b"audio-bytes")
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        message = db.get(Message, other_msg)
        message.audio = VoiceMessage(
            storage_name="owned.webm",
            content_type="audio/webm",
            size_bytes=len(b"audio-bytes"),
            duration_ms=1000,
            created_at=now,
        )
        db.commit()

    assert client.get(f"/api/messages/{other_msg}/audio", headers=CIV42).status_code == 404
    allowed = client.get(f"/api/messages/{other_msg}/audio", headers=CIV43)
    assert allowed.status_code == 200
    assert allowed.content == b"audio-bytes"
    assert allowed.headers["cache-control"] == "private, no-store"
    assert client.get(f"/api/messages/{other_msg}/audio", headers=RESPONDER).status_code == 200


def test_update_message_cannot_reference_another_users_report():
    _seed_report(7012, 42)
    _seed_user(43, 2)
    message_id = _seed_message(7013, 42)
    client = _client()

    both = client.patch(
        f"/api/messages/{message_id}",
        headers=ADMIN,
        json={"user_id": 43, "reply_to": 7012},
    )
    assert both.status_code == 403, both.text

    with SessionLocal() as db:
        changed = db.get(Message, message_id)
        changed.reply_to = 7012
        db.commit()

    moved = client.patch(
        f"/api/messages/{message_id}",
        headers=ADMIN,
        json={"user_id": 43},
    )
    assert moved.status_code == 403, moved.text

    ok = client.patch(
        f"/api/messages/{message_id}",
        headers=ADMIN,
        json={"user_id": 42, "reply_to": 7012},
    )
    assert ok.status_code == 200, ok.text


def test_voice_upload_auth_validation_and_ownership():
    _seed_user(42, 1)
    _seed_user(43, 2)
    client = _client()
    blob = b"0123456789" * 100

    unauthenticated = client.post(
        "/api/messages/voice",
        params={"user_id": 42, "direction": "uplink"},
        content=blob,
        headers={"content-type": "audio/webm"},
    )
    assert unauthenticated.status_code == 401

    other_user = client.post(
        "/api/messages/voice",
        params={"user_id": 43, "direction": "uplink"},
        content=blob,
        headers={**CIV42, "content-type": "audio/webm"},
    )
    assert other_user.status_code == 403

    unsupported = client.post(
        "/api/messages/voice",
        params={"user_id": 42, "direction": "uplink"},
        content=blob,
        headers={**CIV42, "content-type": "text/plain"},
    )
    assert unsupported.status_code == 415

    accepted = client.post(
        "/api/messages/voice",
        params={"user_id": 42, "direction": "uplink"},
        content=blob,
        headers={**CIV42, "content-type": "audio/webm;codecs=opus"},
    )
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["user_id"] == 42


# ---------------------------------------------------------------------------
# Debug lab lockdown / cleanup
# ---------------------------------------------------------------------------


def test_debug_routes_and_page_are_disabled_by_default():
    client = _client(ADMIN)
    assert client.get("/api/debug/export").status_code == 404
    assert client.get("/api/debug/export", headers=ADMIN).status_code == 404
    assert client.get("/debug").status_code == 404
    assert client.get("/static/debug.html").status_code == 404


def test_debug_page_requires_debug_flag_and_admin_token(monkeypatch):
    monkeypatch.setattr(main, "DEBUG", True)
    client = _client()
    assert client.get("/debug").status_code == 401
    assert client.get("/debug", headers=RESPONDER).status_code == 403
    assert client.get("/debug", headers=CIV42).status_code == 403
    admin = client.get("/debug", headers=ADMIN)
    assert admin.status_code == 200
    assert "admin bearer token required" in admin.text
    assert "no auth" not in admin.text
    assert "/static/debug.html" not in admin.text


def test_debug_router_requires_admin_for_all_endpoints():
    app = FastAPI()
    app.include_router(debug_router)
    client = TestClient(app)

    for label, headers in (
        ("missing", {}),
        ("invalid", {"Authorization": "Bearer nope"}),
        ("responder", RESPONDER),
        ("civilian", CIV42),
    ):
        expected = 401 if label in {"missing", "invalid"} else 403
        for path in ("/api/debug/export",):
            response = client.get(path, headers=headers)
            assert response.status_code == expected, (label, path, response.text)
        response = client.post("/api/debug/reset", headers=headers)
        assert response.status_code == expected, (label, response.text)
    assert client.get("/api/debug/export", headers=ADMIN).status_code == 200


def test_debug_reset_clears_all_tables_and_voice_files(isolated_security_env):
    now = datetime.now(timezone.utc)
    audio_file = isolated_security_env / "cleanup.webm"
    audio_file.write_bytes(b"voice")
    with SessionLocal() as db:
        user = User(user_id=42, name="Reset User", phone="", origin=1, first_seen=now, last_seen=now)
        db.add(user)
        db.flush()
        report = Report(
            msg_id=9001,
            attempt=0,
            user_id=42,
            origin=1,
            path=[1],
            category=1,
            people=1,
            needs=0,
            location="Test",
            message="Reset test",
            status="received",
            resolved=False,
            priority=2,
            created_at=now,
        )
        db.add(report)
        db.flush()
        node = Node(node_id=1, role=1, status="online", path=[1], last_seen=now)
        db.add(node)
        message = Message(
            msg_id=9002,
            direction="uplink",
            user_id=42,
            reply_to=0,
            target_node=1,
            path=[1],
            sender="Civilian",
            text="Voice",
            status="received",
            created_at=now,
        )
        message.audio = VoiceMessage(
            storage_name="cleanup.webm",
            content_type="audio/webm",
            size_bytes=5,
            duration_ms=1000,
            created_at=now,
        )
        db.add(message)
        responder = Responder(
            name="Responder",
            specialisation="medical_ems",
            availability="ASSIGNED",
            lat=12.97,
            lon=77.59,
            gps_updated_at=now,
            created_at=now,
        )
        db.add(responder)
        db.flush()
        db.add(
            Assignment(
                report_id=report.id,
                responder_id=responder.id,
                active=True,
                distance_m=100,
                duration_s=60,
                score=80,
                explanation="test",
                route_geometry=[],
                assigned_at=now,
            )
        )
        facility = EmergencyFacility(
            source_ref="test/facility/1",
            name="Test Hospital",
            category="hospital",
            lat=12.97,
            lon=77.59,
            address="",
            phone="",
            website="",
            email="",
            source="test",
            created_at=now,
        )
        db.add(facility)
        db.flush()
        db.add(
            Dispatch(
                report_id=report.id,
                facility_id=facility.id,
                responder_category="hospital",
                status="dispatch_initiated",
                distance_m=100,
                duration_s=60,
                route_geometry=[],
                simulated=True,
                created_at=now,
                updated_at=now,
            )
        )
        db.add(
            NetworkEvent(
                event_type="test",
                entity_type="node",
                node_id=1,
                message="test",
                details={},
                created_at=now,
            )
        )
        db.add(OutboundFrame(frame=b"frame", created_at=now))
        db.commit()

    app = FastAPI()
    app.include_router(debug_router)
    client = TestClient(app)

    response = client.post("/api/debug/reset", headers=ADMIN)
    assert response.status_code == 200, response.text

    with SessionLocal() as db:
        for model in (
            User,
            Report,
            Node,
            Message,
            VoiceMessage,
            Responder,
            Assignment,
            EmergencyFacility,
            Dispatch,
            NetworkEvent,
            OutboundFrame,
        ):
            assert db.query(model).count() == 0, model.__name__
    assert not audio_file.exists()


# ---------------------------------------------------------------------------
# Message ID allocation / collision safety
# ---------------------------------------------------------------------------


def test_unique_message_id_skips_existing_rows(monkeypatch):
    _seed_user(42, 1)
    _seed_message(12345, 42)
    values = iter([12344, 12344, 54320])  # candidates: 12345 (collision x2), 54321
    monkeypatch.setattr(messages_route.secrets, "randbelow", lambda n: next(values))
    with SessionLocal() as db:
        assert messages_route._new_unique_msg_id(db) == 54321


def test_send_message_allocates_non_colliding_id(monkeypatch):
    _seed_user(42, 1)
    _seed_message(777, 42)
    values = iter([776, 888 - 1])  # candidate 777 collides; then 888
    monkeypatch.setattr(messages_route.secrets, "randbelow", lambda n: next(values))
    client = _client()
    response = client.post(
        "/api/messages/send",
        headers=RESPONDER,
        json={"user_id": 42, "text": "hello"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["msg_id"] == 888


def test_create_message_duplicate_msg_id_rejected():
    _seed_user(42, 1)
    _seed_message(555, 42)
    client = _client()
    response = client.post(
        "/api/messages",
        headers=RESPONDER,
        json={"msg_id": 555, "direction": "downlink", "user_id": 42, "text": "dupe"},
    )
    assert response.status_code == 409


# ---------------------------------------------------------------------------
# Packet handler integrity / spoofing
# ---------------------------------------------------------------------------


def test_duplicate_report_from_other_user_or_origin_is_ignored():
    _seed_user(42, 1)
    _seed_user(43, 2)
    pkt = ReportPkt(
        type="report",
        msg_id=3001,
        attempt=0,
        origin=1,
        path=[1],
        user_id=42,
        category=1,
        severity=1,
        people=1,
        needs=0,
        gps=None,
        name="A",
        phone="",
        location="Here",
        message="Help",
    )
    packet_handler.handle_uplink(pkt)
    spoof = pkt.model_copy(update={"origin": 2, "user_id": 43, "message": "Spoofed"})
    packet_handler.handle_uplink(spoof)
    with SessionLocal() as db:
        rows = db.query(Report).filter(Report.msg_id == 3001).all()
        assert len(rows) == 1
        assert rows[0].user_id == 42
        assert rows[0].origin == 1
        assert rows[0].message == "Help"


def test_duplicate_user_reply_from_other_user_or_origin_is_ignored():
    _seed_user(42, 1)
    _seed_user(43, 2)
    pkt = UserReply(
        type="user_reply",
        msg_id=3002,
        attempt=0,
        origin=1,
        path=[1],
        user_id=42,
        reply_to=0,
        text="Original",
    )
    packet_handler.handle_uplink(pkt)
    spoof = pkt.model_copy(update={"origin": 2, "user_id": 43, "text": "Spoofed"})
    packet_handler.handle_uplink(spoof)
    with SessionLocal() as db:
        rows = db.query(Message).filter(Message.msg_id == 3002).all()
        assert len(rows) == 1
        assert rows[0].user_id == 42
        assert rows[0].target_node == 1
        assert rows[0].text == "Original"


def test_msg_ack_requires_matching_target_node_and_user():
    _seed_user(42, 1)
    _seed_user(43, 2)
    message_id = _seed_message(4001, 42, direction="downlink", target_node=1, status="pending")

    wrong_node = MsgAck(type="msg_ack", acked_msg_id=4001, origin=2, user_id=42)
    packet_handler.handle_uplink(wrong_node)
    with SessionLocal() as db:
        assert db.get(Message, message_id).status == "pending"

    wrong_user = MsgAck(type="msg_ack", acked_msg_id=4001, origin=1, user_id=43)
    packet_handler.handle_uplink(wrong_user)
    with SessionLocal() as db:
        assert db.get(Message, message_id).status == "pending"

    valid = MsgAck(type="msg_ack", acked_msg_id=4001, origin=1, user_id=42)
    packet_handler.handle_uplink(valid)
    with SessionLocal() as db:
        assert db.get(Message, message_id).status == "delivered"


def test_audio_meta_and_chunk_spoofing_and_idempotency(isolated_security_env):
    _seed_user(42, 1)
    _seed_user(43, 2)
    meta = AudioMeta(
        type="audio_meta",
        msg_id=5001,
        origin=1,
        path=[1],
        user_id=42,
        target_node=1,
        reply_to=0,
        codec=1,
        chunk_count=2,
        duration_s=2,
    )
    packet_handler.handle_uplink(meta)

    # Duplicate metadata from a different identity must not overwrite.
    spoof_meta = meta.model_copy(update={"origin": 2, "user_id": 43})
    packet_handler.handle_uplink(spoof_meta)
    with SessionLocal() as db:
        messages = db.query(Message).filter(Message.msg_id == 5001).all()
        assert len(messages) == 1
        assert messages[0].user_id == 42
        voice = db.query(VoiceMessage).filter(VoiceMessage.mesh_voice_id == 5001).one()
        storage_name = voice.storage_name
        path = isolated_security_env / storage_name
        assert path.exists()

    chunk0 = AudioChunk(
        type="audio_chunk",
        msg_id=5002,
        origin=1,
        path=[1],
        user_id=42,
        voice_id=5001,
        chunk_index=0,
        data=b"a" * 240,
    )
    # Wrong user/origin are rejected.
    packet_handler.handle_uplink(chunk0.model_copy(update={"origin": 2, "user_id": 43}))
    # Out-of-range chunk index is rejected.
    packet_handler.handle_uplink(chunk0.model_copy(update={"chunk_index": 2}))
    with SessionLocal() as db:
        voice = db.query(VoiceMessage).filter(VoiceMessage.mesh_voice_id == 5001).one()
        assert not voice.received_chunks
        assert voice.size_bytes == 0
        message = db.query(Message).filter(Message.msg_id == 5001).one()
        assert message.status == "receiving"

    packet_handler.handle_uplink(chunk0)
    chunk1 = chunk0.model_copy(update={"chunk_index": 1, "data": b"b" * 100})
    packet_handler.handle_uplink(chunk1)
    # Replaying an already received chunk is idempotent.
    packet_handler.handle_uplink(chunk0)
    with SessionLocal() as db:
        voice = db.query(VoiceMessage).filter(VoiceMessage.mesh_voice_id == 5001).one()
        message = db.query(Message).filter(Message.msg_id == 5001).one()
        assert sorted(voice.received_chunks) == [0, 1]
        assert voice.size_bytes == 340
        assert message.status == "received"
    assert path.stat().st_size == 340


# ---------------------------------------------------------------------------
# Dispatch lifecycle and assignment release
# ---------------------------------------------------------------------------


def _mock_route(monkeypatch):
    def fake_route(origin_lat, origin_lon, dest_lat, dest_lon):
        return osrm.RoadRoute(
            distance_m=1000.0,
            duration_s=300.0,
            geometry=[[origin_lat, origin_lon], [dest_lat, dest_lon]],
        )

    monkeypatch.setattr(osrm, "get_road_route", fake_route)


def _seed_facility(source_ref: str, category: str = "hospital") -> int:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        facility = EmergencyFacility(
            source_ref=source_ref,
            name=f"Test {category}",
            category=category,
            lat=12.9750,
            lon=77.5980,
            address="Test",
            phone="",
            website="",
            email="",
            source="test",
            created_at=now,
        )
        db.add(facility)
        db.commit()
        return facility.id


def test_dispatch_duplicate_prevention_and_status_transitions(monkeypatch):
    _mock_route(monkeypatch)
    facility_id = _seed_facility("test/hospital/1")
    client = _client()
    report = client.post("/api/reports", headers=ADMIN, json=_report_payload(6001)).json()

    assert client.post(f"/api/reports/{report['id']}/dispatches", headers=RESPONDER, json={"facility_id": facility_id}).status_code == 403

    created = client.post(
        f"/api/reports/{report['id']}/dispatches",
        headers=ADMIN,
        json={"facility_id": facility_id},
    )
    assert created.status_code == 201, created.text
    dispatch_id = created.json()["id"]
    assert created.json()["status"] == "dispatch_initiated"

    duplicate = client.post(
        f"/api/reports/{report['id']}/dispatches",
        headers=ADMIN,
        json={"facility_id": facility_id},
    )
    assert duplicate.status_code == 409

    invalid = client.patch(
        f"/api/dispatches/{dispatch_id}",
        headers=ADMIN,
        json={"status": "not-a-status"},
    )
    assert invalid.status_code == 422

    completed = client.patch(
        f"/api/dispatches/{dispatch_id}",
        headers=ADMIN,
        json={"status": "completed"},
    )
    assert completed.status_code == 200
    assert completed.json()["status"] == "completed"

    # Same status is idempotent.
    same = client.patch(
        f"/api/dispatches/{dispatch_id}",
        headers=ADMIN,
        json={"status": "completed"},
    )
    assert same.status_code == 200

    # Terminal state cannot transition back.
    reverse = client.patch(
        f"/api/dispatches/{dispatch_id}",
        headers=ADMIN,
        json={"status": "in_progress"},
    )
    assert reverse.status_code == 409

    # Once completed, a new dispatch is allowed.
    created_again = client.post(
        f"/api/reports/{report['id']}/dispatches",
        headers=ADMIN,
        json={"facility_id": facility_id},
    )
    assert created_again.status_code == 201, created_again.text


def test_dispatch_rejects_wrong_facility_category(monkeypatch):
    _mock_route(monkeypatch)
    wrong_id = _seed_facility("test/fire/1", category="fire_station")
    client = _client()
    report = client.post("/api/reports", headers=ADMIN, json=_report_payload(6002)).json()
    response = client.post(
        f"/api/reports/{report['id']}/dispatches",
        headers=ADMIN,
        json={"facility_id": wrong_id},
    )
    assert response.status_code == 400


def test_assignment_release_on_endpoint_resolve_and_delete(monkeypatch):
    _mock_route(monkeypatch)
    client = _client()

    def create_responder(name: str) -> int:
        response = client.post(
            "/api/responders",
            headers=ADMIN,
            json={
                "name": name,
                "specialisation": "medical_ems",
                "availability": "AVAILABLE",
                "lat": 12.9750,
                "lon": 77.5980,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    responder_id = create_responder("Medic One")
    report = client.post("/api/reports", headers=ADMIN, json=_report_payload(7001)).json()
    report_id = report["id"]

    assigned = client.post(
        f"/api/reports/{report_id}/assignments",
        headers=ADMIN,
        json={"responder_id": responder_id},
    )
    assert assigned.status_code == 201, assigned.text
    assert assigned.json()["active"] is True
    assert assigned.json()["responder"]["availability"] == "ASSIGNED"

    # Duplicate active assignment for report or responder is rejected.
    assert client.post(
        f"/api/reports/{report_id}/assignments",
        headers=ADMIN,
        json={"responder_id": responder_id},
    ).status_code == 409
    other_report = client.post("/api/reports", headers=ADMIN, json=_report_payload(7002)).json()
    assert client.post(
        f"/api/reports/{other_report['id']}/assignments",
        headers=ADMIN,
        json={"responder_id": responder_id},
    ).status_code == 409

    # Only admins may release an assignment.
    assert client.delete(f"/api/reports/{report_id}/assignment", headers=RESPONDER).status_code == 403
    released = client.delete(f"/api/reports/{report_id}/assignment", headers=ADMIN)
    assert released.status_code == 204, released.text
    responders = client.get("/api/responders", headers=RESPONDER).json()
    assert next(item for item in responders if item["id"] == responder_id)["availability"] == "AVAILABLE"
    assert client.get(f"/api/reports/{report_id}/assignment", headers=RESPONDER).json() is None
    assert client.delete(f"/api/reports/{report_id}/assignment", headers=ADMIN).status_code == 404

    # Resolving a report releases its active assignment.
    assert client.post(
        f"/api/reports/{report_id}/assignments",
        headers=ADMIN,
        json={"responder_id": responder_id},
    ).status_code == 201
    resolved = client.patch(f"/api/reports/{report_id}", headers=ADMIN, json={"resolved": True})
    assert resolved.status_code == 200
    assert resolved.json()["resolved"] is True
    assert client.get(f"/api/reports/{report_id}/assignment", headers=RESPONDER).json() is None
    responders = client.get("/api/responders", headers=RESPONDER).json()
    assert next(item for item in responders if item["id"] == responder_id)["availability"] == "AVAILABLE"

    # Deleting a report releases its responder and removes assignment rows.
    assert client.post(
        f"/api/reports/{other_report['id']}/assignments",
        headers=ADMIN,
        json={"responder_id": responder_id},
    ).status_code == 201
    assert client.delete(f"/api/reports/{other_report['id']}", headers=ADMIN).status_code == 204
    responders = client.get("/api/responders", headers=RESPONDER).json()
    assert next(item for item in responders if item["id"] == responder_id)["availability"] == "AVAILABLE"
    with SessionLocal() as db:
        assert db.query(Assignment).filter(Assignment.report_id == other_report["id"]).count() == 0


# ---------------------------------------------------------------------------
# Prompt path traversal / AI admin boundaries
# ---------------------------------------------------------------------------


def test_prompt_store_rejects_path_traversal_and_bad_names(tmp_path, monkeypatch):
    monkeypatch.setattr(prompt_store, "PROMPTS_DIR", tmp_path / "prompts")
    valid = prompt_store.save("safe_prompt-1", "Hello {{who}}")
    assert valid is None
    assert prompt_store.load("safe_prompt-1") == "Hello {{who}}"
    assert prompt_store.render("safe_prompt-1", who="World") == "Hello World"
    assert prompt_store.list_prompts() == ["safe_prompt-1"]

    for bad in (
        "../secret",
        "..\\secret",
        "a/b",
        "a\\b",
        ".hidden",
        "",
        "with space",
        "x" * 65,
        "file.md",
    ):
        with pytest.raises(ValueError):
            prompt_store.load(bad)
        with pytest.raises(ValueError):
            prompt_store.save(bad, "nope")
    assert not (tmp_path / "secret.md").exists()


def test_ai_prompt_routes_are_admin_only_and_validate_names():
    client = _client()
    for headers in ({}, RESPONDER, CIV42):
        expected = 401 if not headers else 403
        assert client.get("/api/ai/prompts", headers=headers).status_code == expected
        assert client.get("/api/ai/prompts/missing", headers=headers).status_code == expected
        assert client.put("/api/ai/prompts/missing", headers=headers, json={"content": "x"}).status_code == expected

    assert client.get("/api/ai/prompts", headers=ADMIN).status_code == 200
    assert client.get("/api/ai/prompts/does_not_exist", headers=ADMIN).status_code == 404
    bad_name = client.put("/api/ai/prompts/bad.name", headers=ADMIN, json={"content": "x"})
    assert bad_name.status_code == 422, bad_name.text
    assert client.get("/api/ai/brief", headers=CIV42).status_code == 403


# ---------------------------------------------------------------------------
# Alembic startup behavior
# ---------------------------------------------------------------------------


def _alembic_head() -> str:
    config = AlembicConfig(str(ROOT / "alembic.ini"))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


def _alembic_version() -> str:
    with engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def test_prepare_database_upgrades_fresh_db_to_head_and_is_idempotent():
    Base.metadata.drop_all(bind=engine)
    main._prepare_database()
    tables = set(inspect(engine).get_table_names())
    expected = set(Base.metadata.tables)
    assert expected.issubset(tables)
    assert "alembic_version" in tables
    assert _alembic_version() == _alembic_head()
    # Running startup preparation again on a stamped head DB is a no-op upgrade.
    main._prepare_database()
    assert _alembic_version() == _alembic_head()


def test_prepare_database_stamps_complete_unstamped_schema():
    assert "alembic_version" not in set(inspect(engine).get_table_names())
    main._prepare_database()
    assert _alembic_version() == _alembic_head()


def test_prepare_database_refuses_incomplete_unstamped_schema():
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
        conn.exec_driver_sql("DROP TABLE IF EXISTS responders")
    with pytest.raises(RuntimeError, match="no Alembic version"):
        main._prepare_database()


def test_prepare_database_supports_percent_in_database_url(tmp_path, monkeypatch):
    db_path = tmp_path / "percent%encoded.db"
    url = f"sqlite:///{db_path.as_posix()}"
    custom_engine = create_engine(url)
    monkeypatch.setattr(main, "engine", custom_engine)
    monkeypatch.setattr(database, "DATABASE_URL", url)
    try:
        main._prepare_database()
        with custom_engine.connect() as conn:
            version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert version == _alembic_head()
    finally:
        custom_engine.dispose()
