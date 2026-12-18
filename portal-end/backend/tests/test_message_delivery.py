"""Reliable downlink delivery lifecycle tests (pending/sent/delivered/failed)."""
from __future__ import annotations

import os
import struct
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="net0-delivery-tests-"))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{(_TMP / 'test.db').as_posix()}")
os.environ.setdefault("AUDIO_STORAGE_DIR", str(_TMP / "audio"))
os.environ.setdefault("ENABLE_BLE", "0")
os.environ.setdefault("SEED_DEMO_DATA", "0")
os.environ.setdefault("DEBUG", "0")

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from database import Base, SessionLocal, engine  # noqa: E402
from models import Message, User  # noqa: E402
from packets import packet_codec, packet_handler  # noqa: E402
from packets.serial_schema import AudioChunk, AudioMeta, MsgAck  # noqa: E402
from routes import messages as messages_route  # noqa: E402

main.ENABLE_BLE = False


@pytest.fixture(autouse=True)
def isolated_delivery_env(tmp_path, monkeypatch):
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(messages_route, "AUDIO_STORAGE_DIR", tmp_path / "audio")
    monkeypatch.setattr(packet_handler, "MESH_AUDIO_DIR", tmp_path / "audio")
    monkeypatch.setenv("MESSAGE_DELIVERY_TIMEOUT_S", "60")
    queued: list[bytes] = []
    state = {"connected": True}

    def fake_queue(framed: bytes) -> bool:
        if not state["connected"]:
            return False
        queued.append(framed)
        return True

    monkeypatch.setattr(messages_route, "queue_downlink", fake_queue)
    yield queued, state


@pytest.fixture
def client():
    return TestClient(main.app)


def _add_user(user_id: int = 42, origin: int = 1) -> None:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.add(
            User(
                user_id=user_id,
                name="Test Civilian",
                phone="",
                origin=origin,
                first_seen=now,
                last_seen=now,
            )
        )
        db.commit()


def _send(client: TestClient, text: str = "Stay calm") -> dict:
    response = client.post(
        "/api/messages/send",
        json={"user_id": 42, "text": text, "sender": "Portal"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _msg_ack(msg: dict, *, origin: int = 1, user_id: int = 42) -> MsgAck:
    return MsgAck(
        type="msg_ack",
        acked_msg_id=msg["msg_id"],
        origin=origin,
        user_id=user_id,
        stage=1,
    )


def _age_message(message_id: int, seconds: int = 120) -> None:
    with SessionLocal() as db:
        row = db.get(Message, message_id)
        row.created_at = datetime.now(timezone.utc) - timedelta(seconds=seconds)
        db.commit()


def _unpack_audio_frame(framed: bytes):
    length = struct.unpack_from("<H", framed, 0)[0]
    payload = framed[2 : 2 + length]
    assert length == len(payload) == packet_codec._AUDIO_MESH_PACKET.size
    return packet_codec._AUDIO_MESH_PACKET.unpack(payload)


def test_send_status_tracks_gateway_queue_not_delivery(client, isolated_delivery_env):
    _add_user()
    queued, state = isolated_delivery_env
    sent = _send(client)
    assert sent["status"] == "sent"
    assert len(queued) == 1

    state["connected"] = False
    pending = _send(client, "Queued while offline")
    assert pending["status"] == "pending"
    assert len(queued) == 1


def test_msg_ack_validates_message_user_and_target(client, isolated_delivery_env):
    _add_user()
    sent = _send(client)

    # Unknown message id.
    packet_handler.handle_uplink(
        MsgAck(type="msg_ack", acked_msg_id=0xDEADBEEF, origin=1, user_id=42, stage=1),
        lambda framed: True,
    )
    assert client.get(f"/api/messages/{sent['id']}").json()["status"] == "sent"

    # Wrong user id.
    packet_handler.handle_uplink(_msg_ack(sent, user_id=99), lambda framed: True)
    assert client.get(f"/api/messages/{sent['id']}").json()["status"] == "sent"

    # Wrong target node.
    packet_handler.handle_uplink(_msg_ack(sent, origin=2), lambda framed: True)
    assert client.get(f"/api/messages/{sent['id']}").json()["status"] == "sent"

    # Correct ACK marks delivered.
    packet_handler.handle_uplink(_msg_ack(sent), lambda framed: True)
    assert client.get(f"/api/messages/{sent['id']}").json()["status"] == "delivered"

    # Duplicate ACK is harmless.
    packet_handler.handle_uplink(_msg_ack(sent), lambda framed: True)
    assert client.get(f"/api/messages/{sent['id']}").json()["status"] == "delivered"


def test_timeout_marks_expired_failed_but_never_downgrades_delivered(client, isolated_delivery_env):
    _add_user()
    delivered = _send(client, "Delivered message")
    pending_fail = _send(client, "Never acknowledged")
    packet_handler.handle_uplink(_msg_ack(delivered), lambda framed: True)

    _age_message(delivered["id"])
    _age_message(pending_fail["id"])

    failed_count = packet_handler.expire_delivery_timeouts()
    assert failed_count == 1

    with SessionLocal() as db:
        assert db.get(Message, delivered["id"]).status == "delivered"
        assert db.get(Message, pending_fail["id"]).status == "failed"

    # Re-running the sweep is idempotent and still leaves delivered alone.
    assert packet_handler.expire_delivery_timeouts() == 0
    assert client.get(f"/api/messages/{delivered['id']}").json()["status"] == "delivered"
    assert client.get(f"/api/messages/{pending_fail['id']}").json()["status"] == "failed"


def test_flush_pending_messages_after_gateway_reconnect(client, isolated_delivery_env):
    _add_user()
    queued, state = isolated_delivery_env
    state["connected"] = False
    pending = _send(client, "Held for gateway")
    assert pending["status"] == "pending"

    # Still disconnected: stays pending.
    assert packet_handler.flush_pending_messages(lambda framed: False) == 0
    assert client.get(f"/api/messages/{pending['id']}").json()["status"] == "pending"

    sent_frames: list[bytes] = []
    assert packet_handler.flush_pending_messages(lambda framed: sent_frames.append(framed) or True) == 1
    assert len(sent_frames) == 1
    assert struct.unpack_from("<H", sent_frames[0], 0)[0] == len(sent_frames[0]) - 2
    assert client.get(f"/api/messages/{pending['id']}").json()["status"] == "sent"

    # Already sent, so a second flush does not duplicate it.
    assert packet_handler.flush_pending_messages(lambda framed: True) == 0


def test_retry_failed_message_is_safe_and_gets_new_id(client, isolated_delivery_env):
    _add_user()
    queued, _state = isolated_delivery_env
    original = _send(client, "Retry me")
    _age_message(original["id"])
    packet_handler.expire_delivery_timeouts()
    assert client.get(f"/api/messages/{original['id']}").json()["status"] == "failed"

    before = len(queued)
    response = client.post(f"/api/messages/{original['id']}/retry")
    assert response.status_code == 200, response.text
    retried = response.json()
    assert retried["id"] == original["id"]
    assert retried["status"] == "sent"
    assert retried["msg_id"] != original["msg_id"]
    assert len(queued) == before + 1

    # A second retry of the same row is rejected rather than duplicating it.
    assert client.post(f"/api/messages/{original['id']}/retry").status_code == 409

    with SessionLocal() as db:
        assert db.query(Message).filter(Message.direction == "downlink").count() == 1

    # Only genuinely failed messages can be retried.
    packet_handler.handle_uplink(
        MsgAck(
            type="msg_ack",
            acked_msg_id=retried["msg_id"],
            origin=1,
            user_id=42,
            stage=1,
        ),
        lambda framed: True,
    )
    assert client.post(f"/api/messages/{original['id']}/retry").status_code == 409


def test_retry_failed_voice_message_resends_notification(client, isolated_delivery_env):
    _add_user()
    queued, state = isolated_delivery_env
    state["connected"] = False
    response = client.post(
        "/api/messages/voice?user_id=42&direction=downlink&duration_ms=3000",
        content=b"x" * 512,
        headers={"content-type": "audio/webm"},
    )
    assert response.status_code == 201, response.text
    msg = response.json()
    assert msg["status"] == "pending"

    _age_message(msg["id"])
    packet_handler.expire_delivery_timeouts()
    assert client.get(f"/api/messages/{msg['id']}").json()["status"] == "failed"

    state["connected"] = True
    retry = client.post(f"/api/messages/{msg['id']}/retry")
    assert retry.status_code == 200, retry.text
    retried = retry.json()
    assert retried["status"] == "sent"
    assert retried["msg_id"] != msg["msg_id"]
    payload = queued[-1]
    length = struct.unpack_from("<H", payload, 0)[0]
    body = payload[2 : 2 + length]
    assert length == packet_codec._AUDIO_MESH_PACKET.size
    fields = packet_codec._AUDIO_MESH_PACKET.unpack(body)
    assert fields[2] == packet_codec.PKT_AUDIO_META
    assert fields[3] == retried["msg_id"]


def test_framed_uplink_ack_is_decoded_and_marks_delivered(client, isolated_delivery_env):
    _add_user()
    sent = _send(client)

    # Build the actual on-wire frame a node sends, split it across two BLE
    # chunks, decode it with the production decoder, and dispatch it.
    body = packet_codec._MSG_ACK.pack(
        packet_codec.PKT_MSG_ACK,
        sent["msg_id"],
        1,
        42,
        1,
    )
    framed = packet_codec.frame_packet(body)
    buffer = bytearray()
    payloads = packet_codec.feed_frames(buffer, framed[:3])
    payloads += packet_codec.feed_frames(buffer, framed[3:])
    assert len(payloads) == 1
    decoded = packet_codec.decode_uplink(payloads[0])
    assert isinstance(decoded, MsgAck)
    assert decoded.acked_msg_id == sent["msg_id"]
    assert decoded.origin == 1
    assert decoded.user_id == 42

    packet_handler.handle_uplink(decoded, lambda frame: True)
    assert client.get(f"/api/messages/{sent['id']}").json()["status"] == "delivered"


def test_restart_preserves_pending_messages_and_flushes_them(client, isolated_delivery_env):
    _add_user()
    _queued, state = isolated_delivery_env
    state["connected"] = False
    pending = _send(client, "Survive restart")
    assert pending["status"] == "pending"

    # Simulate a backend process restart: discard pooled DB connections and
    # repeat the startup schema check against the same persisted database.
    engine.dispose()
    Base.metadata.create_all(bind=engine)
    assert client.get(f"/api/messages/{pending['id']}").json()["status"] == "pending"

    sent_frames: list[bytes] = []

    def send_downlink(framed: bytes) -> bool:
        sent_frames.append(framed)
        return True

    assert packet_handler.flush_pending_messages(send_downlink) == 1
    assert len(sent_frames) == 1
    length = struct.unpack_from("<H", sent_frames[0], 0)[0]
    payload = sent_frames[0][2 : 2 + length]
    assert payload[0] == packet_codec.PKT_MESSAGE
    assert b"Survive restart" in payload
    assert client.get(f"/api/messages/{pending['id']}").json()["status"] == "sent"


def test_restart_processes_expired_timeouts_without_downgrading_delivered(
    client, isolated_delivery_env
):
    _add_user()
    delivered = _send(client, "Acked before restart")
    expired = _send(client, "Expires while backend is down")
    packet_handler.handle_uplink(_msg_ack(delivered), lambda frame: True)
    _age_message(delivered["id"])
    _age_message(expired["id"])

    engine.dispose()
    Base.metadata.create_all(bind=engine)

    assert packet_handler.expire_delivery_timeouts() == 1
    with SessionLocal() as db:
        assert db.get(Message, delivered["id"]).status == "delivered"
        assert db.get(Message, expired["id"]).status == "failed"

    # The failed row survives a second simulated restart and is retryable.
    engine.dispose()
    Base.metadata.create_all(bind=engine)
    assert packet_handler.expire_delivery_timeouts() == 0
    assert client.get(f"/api/messages/{expired['id']}").json()["status"] == "failed"
    assert client.post(f"/api/messages/{expired['id']}/retry").status_code == 200


def test_retry_failed_mesh_voice_resends_ordered_chunks(client, isolated_delivery_env):
    _add_user()
    queued, state = isolated_delivery_env
    state["connected"] = False
    blob = b"OggS" + bytes(range(256)) * 40
    response = client.post(
        "/api/messages/voice?user_id=42&direction=downlink&duration_ms=6000&transport=mesh",
        content=blob,
        headers={"content-type": "audio/ogg;codecs=opus"},
    )
    assert response.status_code == 201, response.text
    msg = response.json()
    assert msg["status"] == "pending"

    _age_message(msg["id"])
    packet_handler.expire_delivery_timeouts()
    assert client.get(f"/api/messages/{msg['id']}").json()["status"] == "failed"

    state["connected"] = True
    queued.clear()
    retry = client.post(f"/api/messages/{msg['id']}/retry")
    assert retry.status_code == 200, retry.text
    retried = retry.json()
    assert retried["status"] == "sent"
    assert retried["msg_id"] != msg["msg_id"]

    expected_chunks = (len(blob) + 239) // 240
    assert len(queued) == expected_chunks + 1
    meta = _unpack_audio_frame(queued[0])
    assert meta[2] == packet_codec.PKT_AUDIO_META
    assert meta[3] == retried["msg_id"]
    assert meta[12] == expected_chunks
    assert meta[16] == 6

    rebuilt = bytearray()
    for index, framed in enumerate(queued[1:]):
        fields = _unpack_audio_frame(framed)
        assert fields[2] == packet_codec.PKT_AUDIO_CHUNK
        assert fields[9] == retried["msg_id"]
        assert fields[16] == index
        count = fields[12]
        rebuilt.extend(fields[21][:count])
    assert bytes(rebuilt) == blob

    audio = client.get(f"/api/messages/{retried['id']}/audio")
    assert audio.status_code == 200
    assert audio.content == blob


def test_uplink_mesh_voice_chunks_out_of_order_and_duplicate(client, isolated_delivery_env):
    _add_user()
    payload = b"WEBM" + bytes(range(256)) * 2  # 516 bytes -> 3 chunks
    voice_id = 0x1234ABCD
    acks: list[bytes] = []

    def fake_downlink(framed: bytes) -> bool:
        acks.append(framed)
        return True

    packet_handler.handle_uplink(
        AudioMeta(
            type="audio_meta",
            msg_id=voice_id,
            origin=1,
            path=[1],
            user_id=42,
            target_node=0,
            reply_to=0,
            codec=1,
            chunk_count=3,
            duration_s=6,
        ),
        fake_downlink,
    )

    # Deliver chunk 2 first, then chunk 0, a duplicate chunk 2, and chunk 1.
    for index in (2, 0, 2, 1):
        packet_handler.handle_uplink(
            AudioChunk(
                type="audio_chunk",
                msg_id=0x4000 + index,
                origin=1,
                path=[1],
                user_id=42,
                voice_id=voice_id,
                chunk_index=index,
                data=payload[index * 240 : (index + 1) * 240],
            ),
            fake_downlink,
        )
        with SessionLocal() as db:
            row = db.query(Message).filter(Message.msg_id == voice_id).one()
            if index == 2:
                assert row.status == "receiving"

    with SessionLocal() as db:
        row = db.query(Message).filter(Message.msg_id == voice_id).one()
        assert row.status == "received"
        assert row.audio.expected_chunks == 3
        assert row.audio.received_chunks == [0, 1, 2]
        assert row.audio.size_bytes == len(payload)

    audio = client.get(f"/api/messages/{voice_id}/audio")
    assert audio.status_code == 200
    assert audio.content == payload

    # Metadata plus every chunk attempt (including the duplicate) was ACKed.
    assert len(acks) == 5


def test_text_messaging_still_works_alongside_voice(client, isolated_delivery_env):
    _add_user()
    queued, _state = isolated_delivery_env
    voice = client.post(
        "/api/messages/voice?user_id=42&direction=downlink&duration_ms=2000",
        content=b"x" * 512,
        headers={"content-type": "audio/webm"},
    )
    assert voice.status_code == 201
    assert voice.json()["status"] == "sent"

    text = _send(client, "Plain text after voice")
    assert text["status"] == "sent"
    assert text["audio"] is None
    assert len(queued) == 2
    packet_handler.handle_uplink(_msg_ack(text), lambda frame: True)
    assert client.get(f"/api/messages/{text['id']}").json()["status"] == "delivered"
