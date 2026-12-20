"""Voice messaging regression tests.

Covers the laptop-stored HTTP audio path, the lightweight ESP-NOW metadata
notification, the preserved chunked offline fallback and two-way delivery
states.
"""
from __future__ import annotations

import asyncio
import os
import struct
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Configure an isolated DB/storage before importing the app modules.
_TMP = Path(tempfile.mkdtemp(prefix="net0-voice-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["AUDIO_STORAGE_DIR"] = str(_TMP / "audio")
os.environ["ENABLE_BLE"] = "0"
os.environ["SEED_DEMO_DATA"] = "0"
os.environ["DEBUG"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from auth import Principal  # noqa: E402
from database import Base, SessionLocal, engine  # noqa: E402
from models import Message, Report, User  # noqa: E402
from packets import packet_codec, packet_handler  # noqa: E402
from packets.serial_schema import AudioChunk, AudioMeta, MsgAck  # noqa: E402
from routes import messages as messages_route  # noqa: E402

# ai/llm.py reloads .env with override=True while main is imported.
main.ENABLE_BLE = False


@pytest.fixture(autouse=True)
def isolated_voice_env(tmp_path, monkeypatch):
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(messages_route, "AUDIO_STORAGE_DIR", tmp_path / "audio")
    monkeypatch.setattr(packet_handler, "MESH_AUDIO_DIR", tmp_path / "audio")
    queued: list[bytes] = []

    def fake_queue(framed: bytes) -> bool:
        queued.append(framed)
        return True

    monkeypatch.setattr(messages_route, "queue_downlink", fake_queue)
    yield queued


@pytest.fixture
def client():
    return TestClient(main.app, headers={"Authorization": f"Bearer {os.environ['CLAMOR_ADMIN_TOKEN']}"})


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


def _add_report(msg_id: int, user_id: int = 42, origin: int = 1) -> None:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.add(
            Report(
                msg_id=msg_id,
                attempt=0,
                user_id=user_id,
                origin=origin,
                path=[origin],
                category=1,
                people=1,
                needs=0,
                location="Test location",
                message="Need help",
                status="received",
                resolved=False,
                priority=1,
                created_at=now,
            )
        )
        db.commit()


def _unpack_audio_frame(framed: bytes):
    length = struct.unpack_from("<H", framed, 0)[0]
    payload = framed[2:]
    assert length == len(payload) == packet_codec._AUDIO_MESH_PACKET.size
    return packet_codec._AUDIO_MESH_PACKET.unpack(payload)


def _audio_url(path: str, **params) -> str:
    if not params:
        return path
    query = "&".join(f"{key}={value}" for key, value in params.items())
    return f"{path}?{query}"


def test_six_second_http_upload_is_stored_and_sends_notification_only(
    client, isolated_voice_env, tmp_path
):
    _add_user()
    # 6 s of default browser Opus (~128 kbps) is ~96 KB — above the old
    # 255 x 240 B = 61,200 B mesh chunk cap that caused the 413 rejection.
    blob = b"\x1aE\xdf\xa3" + bytes(range(256)) * 384
    assert len(blob) > 255 * 240

    response = client.post(
        _audio_url(
            "/api/messages/voice",
            user_id=42,
            direction="downlink",
            sender="Portal",
            duration_ms=6000,
        ),
        content=blob,
        headers={"content-type": "audio/webm;codecs=opus"},
    )
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["status"] == "sent"
    assert data["audio"]["size_bytes"] == len(blob)
    assert data["audio"]["duration_ms"] == 6000

    # Exactly one lightweight metadata packet, no audio chunks.
    assert len(isolated_voice_env) == 1
    fields = _unpack_audio_frame(isolated_voice_env[0])
    assert fields[2] == packet_codec.PKT_AUDIO_META
    assert fields[3] == data["msg_id"]  # same message ID as the DB row
    assert fields[8] == 42
    assert fields[10] == 1  # target node = user's origin
    assert fields[11] == packet_codec.AUDIO_CODEC_WEBM_OPUS
    assert fields[12] == 0  # chunk_count = 0 -> notification only
    assert fields[16] == 6  # duration seconds

    stored = list((tmp_path / "audio").iterdir())
    assert len(stored) == 1
    assert stored[0].read_bytes() == blob

    # Retrieval works by database ID and by over-the-air msg_id (used by the
    # civilian portal after receiving the notification).
    for ident in (data["id"], data["msg_id"]):
        audio = client.get(f"/api/messages/{ident}/audio")
        assert audio.status_code == 200
        assert audio.content == blob
        assert audio.headers["content-type"].startswith("audio/webm")
        assert audio.headers["accept-ranges"] == "bytes"

    partial = client.get(
        f"/api/messages/{data['id']}/audio", headers={"Range": "bytes=0-99"}
    )
    assert partial.status_code == 206
    assert partial.content == blob[:100]


def test_mesh_fallback_still_sends_chunked_audio(client, isolated_voice_env):
    _add_user()
    blob = b"OggS" + b"\x02" * (18 * 1024)
    response = client.post(
        _audio_url(
            "/api/messages/voice",
            user_id=42,
            direction="downlink",
            duration_ms=6000,
            transport="mesh",
        ),
        content=blob,
        headers={"content-type": "audio/ogg;codecs=opus"},
    )
    assert response.status_code == 201, response.text
    expected_chunks = (len(blob) + 239) // 240
    assert len(isolated_voice_env) == expected_chunks + 1

    meta = _unpack_audio_frame(isolated_voice_env[0])
    assert meta[2] == packet_codec.PKT_AUDIO_META
    assert meta[11] == packet_codec.AUDIO_CODEC_OGG_OPUS
    assert meta[12] == expected_chunks
    assert meta[16] == 6

    first_chunk = _unpack_audio_frame(isolated_voice_env[1])
    assert first_chunk[2] == packet_codec.PKT_AUDIO_CHUNK
    assert first_chunk[9] == meta[3]  # ref_id = voice/message ID
    assert first_chunk[16] == 0  # chunk index
    assert first_chunk[12] == 240  # byte count
    assert first_chunk[21][:240] == blob[:240]

    audio = client.get(f"/api/messages/{response.json()['id']}/audio")
    assert audio.status_code == 200
    assert audio.content == blob


def test_mesh_fallback_rejects_oversized_without_persisting(
    client, isolated_voice_env, tmp_path
):
    _add_user()
    blob = b"\x00" * (255 * 240 + 1)
    response = client.post(
        _audio_url(
            "/api/messages/voice",
            user_id=42,
            direction="downlink",
            duration_ms=6000,
            transport="mesh",
        ),
        content=blob,
        headers={"content-type": "audio/webm"},
    )
    assert response.status_code == 413
    assert "mesh" in response.json()["detail"].lower()
    assert isolated_voice_env == []
    with SessionLocal() as db:
        assert db.query(Message).count() == 0
    audio_dir = tmp_path / "audio"
    assert not audio_dir.exists() or not any(audio_dir.iterdir())


def test_direct_http_uplink_voice_is_stored_and_listed(
    client, isolated_voice_env
):
    _add_user()
    blob = b"OggS" + b"\x03" * 20000
    response = client.post(
        _audio_url(
            "/api/messages/voice",
            user_id=42,
            direction="uplink",
            sender="Civilian",
            duration_ms=6000,
        ),
        content=blob,
        headers={"content-type": "audio/ogg;codecs=opus"},
    )
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["direction"] == "uplink"
    assert data["status"] == "received"
    assert data["msg_id"] is not None
    assert isolated_voice_env == []  # no mesh traffic needed for direct HTTP

    audio = client.get(f"/api/messages/{data['msg_id']}/audio")
    assert audio.status_code == 200
    assert audio.content == blob

    listed = client.get("/api/messages/upstream/42").json()
    assert any(
        m["id"] == data["id"] and m["audio"]["size_bytes"] == len(blob)
        for m in listed
    )


def test_uplink_mesh_audio_reassembles_and_acks(client, tmp_path):
    _add_user()
    payload = b"WEBM" + bytes(range(256)) * 2
    voice_id = 0x12345678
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
    with SessionLocal() as db:
        msg = db.query(Message).filter(Message.msg_id == voice_id).one()
        assert msg.status == "receiving"
        assert msg.audio is not None
        assert msg.audio.expected_chunks == 3

    chunk_ids = []
    for index in range(3):
        chunk_msg_id = 0x2000 + index
        chunk_ids.append(chunk_msg_id)
        packet_handler.handle_uplink(
            AudioChunk(
                type="audio_chunk",
                msg_id=chunk_msg_id,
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
        msg = db.query(Message).filter(Message.msg_id == voice_id).one()
        assert msg.status == "received"
        assert msg.audio.size_bytes == len(payload)

    audio = client.get(f"/api/messages/{voice_id}/audio")
    assert audio.status_code == 200
    assert audio.content == payload

    # Meta + each chunk were acknowledged (4 PKT_ACK frames).
    assert len(acks) == 4
    acked_ids = set()
    for framed in acks:
        payload_len = struct.unpack_from("<H", framed, 0)[0]
        body = framed[2 : 2 + payload_len]
        acked_ids.add(struct.unpack_from("<I", body, 4)[0])
    assert acked_ids == {voice_id, *chunk_ids}
    assert list((tmp_path / "audio").iterdir())


def test_downlink_notification_ack_marks_message_delivered(
    client, isolated_voice_env
):
    _add_user()
    response = client.post(
        _audio_url(
            "/api/messages/voice",
            user_id=42,
            direction="downlink",
            duration_ms=6000,
        ),
        content=b"x" * 1000,
        headers={"content-type": "audio/webm"},
    )
    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "sent"

    packet_handler.handle_uplink(
        MsgAck(
            type="msg_ack",
            acked_msg_id=data["msg_id"],
            origin=1,
            user_id=42,
            stage=1,
        ),
        lambda framed: True,
    )

    message = client.get(f"/api/messages/{data['id']}").json()
    assert message["status"] == "delivered"


def test_voice_upload_validates_type_and_empty_body(client, isolated_voice_env):
    _add_user()
    bad_type = client.post(
        _audio_url("/api/messages/voice", user_id=42, direction="downlink"),
        content=b"hello",
        headers={"content-type": "text/plain"},
    )
    assert bad_type.status_code == 415

    empty = client.post(
        _audio_url("/api/messages/voice", user_id=42, direction="downlink"),
        content=b"",
        headers={"content-type": "audio/webm"},
    )
    assert empty.status_code == 400


def test_voice_upload_rejects_another_users_report_and_keeps_own_association(
    client, isolated_voice_env, tmp_path
):
    _add_user(42, origin=1)
    _add_user(43, origin=2)
    _add_report(700001, user_id=43, origin=2)

    rejected = client.post(
        _audio_url(
            "/api/messages/voice",
            user_id=42,
            direction="uplink",
            sender="Civilian",
            reply_to=700001,
        ),
        content=b"OggS" + b"\x01" * 500,
        headers={"content-type": "audio/ogg;codecs=opus"},
    )
    assert rejected.status_code == 403
    assert "own SOS" in rejected.json()["detail"]
    assert isolated_voice_env == []
    audio_dir = tmp_path / "audio"
    assert not audio_dir.exists() or not any(audio_dir.iterdir())
    with SessionLocal() as db:
        assert db.query(Message).count() == 0

    _add_report(700002, user_id=42, origin=1)
    accepted = client.post(
        _audio_url(
            "/api/messages/voice",
            user_id=42,
            direction="uplink",
            sender="Civilian",
            reply_to=700002,
        ),
        content=b"OggS" + b"\x02" * 500,
        headers={"content-type": "audio/ogg;codecs=opus"},
    )
    assert accepted.status_code == 201, accepted.text
    data = accepted.json()
    assert data["reply_to"] == 700002
    assert data["sender"] == "Civilian"
    assert data["audio"]["size_bytes"] == 504
    assert "storage_name" not in data["audio"]
    assert len(list((tmp_path / "audio").iterdir())) == 1

    unrelated = client.post(
        _audio_url(
            "/api/messages/voice",
            user_id=42,
            direction="uplink",
            sender="Civilian",
            reply_to=0,
        ),
        content=b"webm-unrelated",
        headers={"content-type": "audio/webm"},
    )
    assert unrelated.status_code == 201, unrelated.text
    scoped = client.get("/api/messages?user_id=42&reply_to=700002").json()
    assert [row["id"] for row in scoped] == [data["id"]]
    assert client.get("/api/messages?user_id=43&reply_to=700002").json() == []


def test_voice_retrieval_is_user_scoped_and_blocks_bad_storage_names(
    client, isolated_voice_env, tmp_path
):
    _add_user(42, origin=1)
    _add_user(43, origin=2)
    blob = b"\x1aE\xdf\xa3" + b"\x03" * 1200
    response = client.post(
        _audio_url(
            "/api/messages/voice",
            user_id=42,
            direction="uplink",
            duration_ms=2500,
        ),
        content=blob,
        headers={"content-type": "audio/webm;codecs=opus"},
    )
    assert response.status_code == 201, response.text
    data = response.json()

    for ident in (data["id"], data["msg_id"]):
        allowed = client.get(f"/api/messages/{ident}/audio?user_id=42")
        assert allowed.status_code == 200
        assert allowed.content == blob
        assert allowed.headers["cache-control"] == "private, no-store"
        assert allowed.headers["x-content-type-options"] == "nosniff"
        hidden = client.get(f"/api/messages/{ident}/audio?user_id=43")
        assert hidden.status_code == 404
        assert "unavailable" not in hidden.text.lower()

    outside = tmp_path / "outside.webm"
    outside.write_bytes(b"not-inside-storage")
    with SessionLocal() as db:
        message = db.get(Message, data["id"])
        message.audio.storage_name = "../outside.webm"
        db.commit()
    traversal = client.get(f"/api/messages/{data['id']}/audio?user_id=42")
    assert traversal.status_code == 404

    with SessionLocal() as db:
        message = db.get(Message, data["id"])
        message.audio.storage_name = "missing.webm"
        db.commit()
    missing = client.get(f"/api/messages/{data['id']}/audio?user_id=42")
    assert missing.status_code == 404


def test_interrupted_voice_upload_removes_partial_file_and_row(
    client, isolated_voice_env, tmp_path
):
    _add_user()

    class InterruptedRequest:
        headers = {"content-type": "audio/webm;codecs=opus"}

        async def stream(self):
            yield b"partial-audio"
            raise asyncio.CancelledError()

    with SessionLocal() as db:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(
                messages_route.upload_voice_message(
                    request=InterruptedRequest(),
                    user_id=42,
                    direction="uplink",
                    sender="Civilian",
                    reply_to=0,
                    duration_ms=1000,
                    transport="http",
                    principal=Principal(role="admin", subject="test"),
                    db=db,
                )
            )

    audio_dir = tmp_path / "audio"
    assert audio_dir.exists()
    assert not any(audio_dir.iterdir())
    assert isolated_voice_env == []
    with SessionLocal() as db:
        assert db.query(Message).count() == 0
