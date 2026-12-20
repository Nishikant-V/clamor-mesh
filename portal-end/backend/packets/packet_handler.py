from __future__ import annotations

import logging
import os
from collections import deque
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy.orm import Session

from ai.cluster import enqueue_baseline
from database import SessionLocal, utcnow
from models.message import Message as MessageRow, VoiceMessage
from models.node import Node
from models.report import Report as ReportRow
from models.user import upsert_user
from network_monitor import record_network_event
from packets.packet_codec import encode_downlink, frame_packet
from packets.serial_schema import (
    Ack, AudioChunk, AudioMeta, Heartbeat, MsgAck, Report, UserReply,
    priority_from_category,
)

# -- configuration --
HEARTBEAT_TIMEOUT_S = 35

# -- logging --
logger = logging.getLogger(__name__)
MESH_AUDIO_DIR = Path(os.getenv("AUDIO_STORAGE_DIR", str(Path(__file__).resolve().parents[1] / "storage" / "audio"))).resolve()
_MESH_AUDIO_TYPES = {1: ("audio/webm", ".webm"), 2: ("audio/ogg", ".ogg"), 3: ("audio/mp4", ".m4a")}

# -- live packet log (in-memory ring buffer for gateway monitoring) --
_packet_log: deque[dict] = deque(maxlen=100)


def _record_packet(direction: str, pkt_type: str, msg_id: int | None, origin: int | None, status: str) -> None:
    _packet_log.appendleft({
        "ts": utcnow().isoformat(),
        "direction": direction,
        "type": pkt_type,
        "msg_id": msg_id,
        "origin": origin,
        "status": status,
    })


def get_recent_packets(limit: int = 50) -> list[dict]:
    return list(_packet_log)[: max(1, min(limit, 100))]


def get_packet_stats() -> dict:
    """Summarize recent packet activity without implying delivery success."""
    recent = list(_packet_log)
    by_type: dict[str, int] = {}
    by_direction: dict[str, int] = {}
    for entry in recent:
        pkt_type = str(entry.get("type", "unknown"))
        direction = str(entry.get("direction", "unknown"))
        by_type[pkt_type] = by_type.get(pkt_type, 0) + 1
        by_direction[direction] = by_direction.get(direction, 0) + 1
    return {
        "recent_total": len(recent),
        "window_capacity": _packet_log.maxlen or 0,
        "uplink": by_direction.get("uplink", 0),
        "downlink": by_direction.get("downlink", 0),
        "by_type": by_type,
    }


# -- public --
def handle_uplink(
    pkt: Report | UserReply | Heartbeat | MsgAck | AudioMeta | AudioChunk,
    send_downlink=None,
) -> None:

    db = SessionLocal()
    new_report_msg_id: int | None = None

    try:

        if isinstance(pkt, Heartbeat):
            _handle_heartbeat(db, pkt)

        elif isinstance(pkt, Report):
            if _handle_report(db, pkt, send_downlink):
                new_report_msg_id = pkt.msg_id

        elif isinstance(pkt, UserReply):
            _handle_user_reply(db, pkt, send_downlink)

        elif isinstance(pkt, MsgAck):
            _handle_msg_ack(db, pkt)

        elif isinstance(pkt, AudioMeta):
            _handle_audio_meta(db, pkt, send_downlink)

        elif isinstance(pkt, AudioChunk):
            _handle_audio_chunk(db, pkt, send_downlink)

        else:
            logger.warning(
                f"Unhandled uplink packet: {type(pkt)}"
            )

        db.commit()

    except Exception:

        db.rollback()
        logger.exception(
            "Failed to handle uplink packet"
        )
        raise

    finally:
        db.close()

    if new_report_msg_id is not None:
        enqueue_baseline(new_report_msg_id)


def mark_stale_nodes_offline() -> int:
    """
    Mark nodes offline when no heartbeat
    for HEARTBEAT_TIMEOUT_S seconds.
    """

    cutoff = utcnow() - timedelta(
        seconds=HEARTBEAT_TIMEOUT_S
    )

    db = SessionLocal()

    try:

        stale = (
            db.query(Node)
            .filter(
                Node.status == "online",
                Node.last_seen < cutoff,
            )
            .all()
        )

        for node in stale:
            node.status = "offline"
            record_network_event(
                db,
                "node_offline",
                "node",
                f"Node {node.node_id} went offline (heartbeat timeout)",
                node_id=node.node_id,
                details={
                    "reason": "heartbeat_timeout",
                    "timeout_s": HEARTBEAT_TIMEOUT_S,
                    "last_seen": node.last_seen.isoformat() if node.last_seen else None,
                },
            )

        db.commit()

        return len(stale)

    except Exception:

        db.rollback()
        logger.exception(
            "Failed to mark stale nodes offline"
        )
        raise

    finally:
        db.close()


def _handle_heartbeat(db: Session, pkt: Heartbeat) -> None:

    neighbors = [
        {
            "id": neighbor.id,
            "rssi": neighbor.rssi,
        }
        for neighbor in pkt.neighbors
    ]

    node = db.get(Node, pkt.node)

    if node is None:

        node = Node(
            node_id=pkt.node,
            role=int(pkt.role),
            status="online",
            clients=pkt.clients,
            path=list(pkt.path),
            uptime_s=pkt.uptime_s,
            tx=pkt.tx,
            rx=pkt.rx,
            battery=pkt.battery,
            neighbors=neighbors,
            last_seen=utcnow(),
        )

        db.add(node)
        record_network_event(
            db,
            "node_online",
            "node",
            f"Node {pkt.node} came online",
            node_id=pkt.node,
            details={"role": int(pkt.role), "first_seen": True},
        )

        logger.info(
            f"Node {pkt.node} online (new)"
        )
        _record_packet("uplink", "heartbeat", None, pkt.node, "received")

        return

    was_online = node.status == "online"

    node.role = int(pkt.role)
    node.status = "online"
    node.clients = pkt.clients
    node.path = list(pkt.path)
    node.uptime_s = pkt.uptime_s
    node.tx = pkt.tx
    node.rx = pkt.rx
    node.battery = pkt.battery
    node.neighbors = neighbors
    node.last_seen = utcnow()

    if not was_online:
        record_network_event(
            db,
            "node_reconnected",
            "node",
            f"Node {pkt.node} reconnected",
            node_id=pkt.node,
            details={"role": int(pkt.role), "previous_status": "offline"},
        )

    logger.info(
        f"Node {pkt.node} heartbeat"
    )
    _record_packet("uplink", "heartbeat", None, pkt.node, "received")


def _handle_report(
    db: Session,
    pkt: Report,
    send_downlink,
) -> bool:
    """Persist a new report. Returns True if a new row was inserted."""

    upsert_user(
        db,
        user_id=pkt.user_id,
        name=pkt.name,
        phone=pkt.phone,
        origin=pkt.origin,
    )

    existing = (
        db.query(ReportRow)
        .filter(ReportRow.msg_id == pkt.msg_id)
        .first()
    )

    if existing is not None:
        if existing.user_id != pkt.user_id or existing.origin != pkt.origin:
            logger.warning(
                "Duplicate report msg_id=%s from different origin/user; ignoring",
                pkt.msg_id,
            )
            _record_packet("uplink", "report", pkt.msg_id, pkt.origin, "unmatched")
            return False
        logger.info(
            f"Duplicate report msg_id={pkt.msg_id} (attempt={pkt.attempt})"
        )

        _send_ack(
            db,
            send_downlink,
            target_node=pkt.origin,
            user_id=pkt.user_id,
            acked_msg_id=pkt.msg_id,
        )

        return False

    gps_lat = None
    gps_lon = None
    gps_accuracy = None

    if pkt.gps is not None:
        gps_lat = pkt.gps.lat
        gps_lon = pkt.gps.lon
        gps_accuracy = pkt.gps.accuracy_m

    report = ReportRow(
        msg_id=pkt.msg_id,
        attempt=pkt.attempt,
        user_id=pkt.user_id,
        origin=pkt.origin,
        path=list(pkt.path),
        category=int(pkt.category),
        people=pkt.people,
        needs=pkt.needs,
        gps_lat=gps_lat,
        gps_lon=gps_lon,
        gps_accuracy=gps_accuracy,
        location=pkt.location,
        message=pkt.message,
        status="received",
        resolved=False,
        priority=priority_from_category(int(pkt.category)),
    )

    logger.info(
        f"Saved report msg_id={pkt.msg_id} user={pkt.user_id}"
    )

    db.add(report)
    ack_queued = _send_ack(
        db,
        send_downlink,
        target_node=pkt.origin,
        user_id=pkt.user_id,
        acked_msg_id=pkt.msg_id,
    )
    report.acked_at = utcnow() if ack_queued else None
    _record_packet("uplink", "report", pkt.msg_id, pkt.origin, "ack_queued" if ack_queued else "saved")

    return True


def _handle_user_reply(
    db: Session,
    pkt: UserReply,
    send_downlink,
) -> None:

    upsert_user(
        db,
        user_id=pkt.user_id,
        origin=pkt.origin,
    )

    existing = (
        db.query(MessageRow)
        .filter(MessageRow.msg_id == pkt.msg_id)
        .first()
    )

    if existing is not None:
        if existing.user_id != pkt.user_id or existing.target_node != pkt.origin:
            logger.warning(
                "Duplicate user_reply msg_id=%s from different origin/user; ignoring",
                pkt.msg_id,
            )
            _record_packet("uplink", "user_reply", pkt.msg_id, pkt.origin, "unmatched")
            return
        logger.info(
            f"Duplicate user_reply msg_id={pkt.msg_id} (attempt={pkt.attempt})"
        )

        _send_ack(
            db,
            send_downlink,
            target_node=pkt.origin,
            user_id=pkt.user_id,
            acked_msg_id=pkt.msg_id,
        )

        return

    message = MessageRow(
        msg_id=pkt.msg_id,
        direction="uplink",
        user_id=pkt.user_id,
        reply_to=pkt.reply_to,
        target_node=pkt.origin,
        path=list(pkt.path),
        sender="",
        text=pkt.text,
        status="received",
    )

    db.add(message)

    logger.info(
        f"Saved user_reply msg_id={pkt.msg_id} user={pkt.user_id}"
    )

    _send_ack(
        db,
        send_downlink,
        target_node=pkt.origin,
        user_id=pkt.user_id,
        acked_msg_id=pkt.msg_id,
    )


def _mesh_audio_path(storage_name: str | None) -> Path | None:
    if (
        not storage_name
        or Path(storage_name).name != storage_name
        or "/" in storage_name
        or "\\" in storage_name
        or storage_name in {".", ".."}
    ):
        return None
    root = MESH_AUDIO_DIR.resolve()
    path = (root / storage_name).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    return path


def _handle_audio_meta(db: Session, pkt: AudioMeta, send_downlink) -> None:
    """Start a durable streamed voice file; chunks are written directly to it."""
    upsert_user(db, user_id=pkt.user_id, origin=pkt.origin)
    existing = db.query(MessageRow).filter(MessageRow.msg_id == pkt.msg_id).first()
    if existing is not None:
        if existing.user_id != pkt.user_id or existing.target_node != pkt.origin:
            logger.warning(
                "Duplicate audio_meta msg_id=%s from different origin/user; ignoring",
                pkt.msg_id,
            )
            _record_packet("uplink", "audio_meta", pkt.msg_id, pkt.origin, "unmatched")
            return
        _send_ack(db, send_downlink, pkt.origin, pkt.user_id, pkt.msg_id)
        return

    content_type, extension = _MESH_AUDIO_TYPES.get(pkt.codec, _MESH_AUDIO_TYPES[1])
    MESH_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    storage_name = f"{uuid4().hex}{extension}"
    (MESH_AUDIO_DIR / storage_name).touch(exist_ok=False)
    message = MessageRow(
        msg_id=pkt.msg_id,
        direction="uplink",
        user_id=pkt.user_id,
        reply_to=pkt.reply_to,
        target_node=pkt.origin,
        path=list(pkt.path),
        sender="Civilian",
        text="Voice message",
        status="receiving",
    )
    message.audio = VoiceMessage(
        storage_name=storage_name,
        content_type=content_type,
        size_bytes=0,
        duration_ms=pkt.duration_s * 1000,
        mesh_voice_id=pkt.msg_id,
        expected_chunks=pkt.chunk_count,
        received_chunks=[],
    )
    db.add(message)
    _send_ack(db, send_downlink, pkt.origin, pkt.user_id, pkt.msg_id)
    _record_packet("uplink", "audio_meta", pkt.msg_id, pkt.origin, "receiving")


def _handle_audio_chunk(db: Session, pkt: AudioChunk, send_downlink) -> None:
    voice = db.query(VoiceMessage).filter(VoiceMessage.mesh_voice_id == pkt.voice_id).first()
    message = voice.message if voice is not None else None
    if voice is None or message is None:
        logger.warning("Audio chunk %s arrived before metadata for voice %s", pkt.msg_id, pkt.voice_id)
        return
    # Chunks must belong to the same user/origin conversation as the metadata.
    if (
        message.direction != "uplink"
        or message.user_id != pkt.user_id
        or message.target_node != pkt.origin
    ):
        logger.warning(
            "Rejected audio chunk %s for voice %s: origin/user does not match metadata",
            pkt.msg_id,
            pkt.voice_id,
        )
        _record_packet("uplink", "audio_chunk", pkt.msg_id, pkt.origin, "unmatched")
        return
    expected = voice.expected_chunks or 0
    if expected <= 0 or pkt.chunk_index >= expected:
        logger.warning("Invalid audio chunk index %s for voice %s", pkt.chunk_index, pkt.voice_id)
        return
    path = _mesh_audio_path(voice.storage_name)
    if path is None or not path.is_file():
        logger.warning("Audio storage missing for voice %s", pkt.voice_id)
        return
    try:
        received = {int(index) for index in (voice.received_chunks or [])}
    except (TypeError, ValueError):
        received = set()
    if pkt.chunk_index not in received:
        with path.open("r+b") as output:
            output.seek(pkt.chunk_index * 240)
            output.write(pkt.data)
        received.add(pkt.chunk_index)
        voice.received_chunks = sorted(received)
        voice.size_bytes = max(voice.size_bytes, pkt.chunk_index * 240 + len(pkt.data))
        if len(received) == expected:
            message.status = "received"
            _record_packet("uplink", "audio_chunk", pkt.msg_id, pkt.origin, "received")
    _send_ack(db, send_downlink, pkt.origin, pkt.user_id, pkt.msg_id)


def _handle_msg_ack(db: Session, pkt: MsgAck) -> None:
    msg = (
        db.query(MessageRow)
        .filter(MessageRow.msg_id == pkt.acked_msg_id, MessageRow.direction == "downlink")
        .first()
    )
    if msg is None:
        logger.info(f"msg_ack for unknown msg_id={pkt.acked_msg_id} from node {pkt.origin}")
        _record_packet("uplink", "msg_ack", pkt.acked_msg_id, pkt.origin, "unmatched")
        return
    if msg.target_node != pkt.origin or msg.user_id != pkt.user_id:
        logger.warning(
            "Rejected msg_ack for msg_id=%s: origin/user (%s/%s) does not match downlink (%s/%s)",
            pkt.acked_msg_id,
            pkt.origin,
            pkt.user_id,
            msg.target_node,
            msg.user_id,
        )
        _record_packet("uplink", "msg_ack", pkt.acked_msg_id, pkt.origin, "unmatched")
        return

    msg.status = "delivered"
    logger.info(f"Downlink msg_id={pkt.acked_msg_id} delivered to node {pkt.origin} (stage={pkt.stage})")
    _record_packet("uplink", "msg_ack", pkt.acked_msg_id, pkt.origin, "delivered")


def _send_ack(
    db: Session,
    send_downlink,
    target_node: int,
    user_id: int,
    acked_msg_id: int,
) -> bool:

    if send_downlink is None:
        return False

    # Persist any staged report/message state first. queue_downlink may insert a
    # durable outbound frame on its own session and must not wait behind this
    # session's SQLite write transaction.
    db.commit()

    ack = Ack(
        target_node=target_node,
        user_id=user_id,
        acked_msg_id=acked_msg_id,
    )

    framed = frame_packet(
        encode_downlink(ack)
    )

    queued = bool(send_downlink(framed))
    _record_packet("downlink", "ack", acked_msg_id, target_node, "queued" if queued else "dropped")

    if queued:
        logger.info(
            f"Queued ack msg_id={acked_msg_id} -> node {target_node}"
        )
    else:
        logger.warning(
            f"Failed to queue ack msg_id={acked_msg_id} -> node {target_node}"
        )
    return queued
