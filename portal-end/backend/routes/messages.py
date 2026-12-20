import logging
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from auth import (
    Principal,
    ROLE_CIVILIAN,
    ensure_user_scope,
    get_current_principal,
    is_operator,
    require_admin,
    require_operator,
)
from database import get_db
from models.message import Message, VoiceMessage
from models.report import Report
from models.user import User
from packets.esp_manager import queue_downlink
from packets.packet_codec import (
    encode_audio_downlink,
    encode_audio_notification,
    encode_downlink,
    frame_packet,
)
from packets.serial_schema import REPLY_MSG_MAX, SENDER_MAX
from packets.serial_schema import Message as DownlinkMessage
from schemas.message import MessageOut

router = APIRouter(prefix="/api/messages", tags=["messages"])
logger = logging.getLogger(__name__)

MAX_AUDIO_BYTES = int(os.getenv("MAX_AUDIO_BYTES", str(10 * 1024 * 1024)))
MESH_MAX_AUDIO_BYTES = 255 * 240
AUDIO_STORAGE_DIR = Path(
    os.getenv("AUDIO_STORAGE_DIR", str(Path(__file__).resolve().parents[1] / "storage" / "audio"))
).resolve()
_AUDIO_EXTENSIONS = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
}

MESSAGE_DIRECTIONS = ("uplink", "downlink")
MESSAGE_STATUSES = ("pending", "sent", "received", "delivered", "failed", "error")
MessageDirection = Literal["uplink", "downlink"]
MessageStatus = Literal["pending", "sent", "received", "delivered", "failed", "error"]


class MessageCreate(BaseModel):
    msg_id: Optional[int] = Field(default=None, ge=0, le=4294967295)
    direction: MessageDirection = "downlink"
    user_id: Optional[int] = Field(default=None, ge=1, le=65535)
    reply_to: int = Field(default=0, ge=0, le=4294967295)
    target_node: Optional[int] = Field(default=None, ge=0, le=255)
    path: Optional[list[int]] = None
    sender: str = Field(default="", max_length=SENDER_MAX)
    text: str = Field(min_length=1, max_length=REPLY_MSG_MAX)
    status: MessageStatus = "pending"


class MessageUpdate(BaseModel):
    direction: Optional[MessageDirection] = None
    user_id: Optional[int] = Field(default=None, ge=1, le=65535)
    reply_to: Optional[int] = Field(default=None, ge=0, le=4294967295)
    target_node: Optional[int] = Field(default=None, ge=0, le=255)
    path: Optional[list[int]] = None
    sender: Optional[str] = Field(default=None, max_length=SENDER_MAX)
    text: Optional[str] = Field(default=None, min_length=1, max_length=REPLY_MSG_MAX)
    status: Optional[MessageStatus] = None


class MessageSend(BaseModel):
    user_id: int = Field(ge=1, le=65535)
    text: str = Field(min_length=1, max_length=REPLY_MSG_MAX)
    sender: str = Field(default="Portal", max_length=SENDER_MAX)
    reply_to: Optional[int] = Field(default=None, ge=0, le=4294967295)


def _new_unique_msg_id(db: Session) -> int:
    """Generate a non-colliding over-the-air message ID."""
    for _ in range(64):
        candidate = secrets.randbelow(0x7FFFFFFF) + 1
        exists = (
            db.query(Message.id)
            .filter(Message.msg_id == candidate)
            .first()
        )
        if exists is None:
            return candidate
    raise HTTPException(status_code=503, detail="Could not allocate a unique message ID")


def _audio_content_type(value: str | None) -> str:
    """Return a safe browser audio type, ignoring optional content-type params."""
    content_type = (value or "").split(";", 1)[0].strip().lower()
    if content_type not in _AUDIO_EXTENSIONS:
        raise HTTPException(status_code=415, detail="Unsupported audio format")
    return content_type


def _voice_storage_path(storage_name: str) -> Path:
    """Resolve a database-held audio filename inside the dedicated directory."""
    if (
        not storage_name
        or Path(storage_name).name != storage_name
        or "/" in storage_name
        or "\\" in storage_name
        or storage_name in {".", ".."}
    ):
        raise HTTPException(status_code=404, detail="Voice recording is unavailable")
    root = AUDIO_STORAGE_DIR.resolve()
    path = (root / storage_name).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=404, detail="Voice recording is unavailable")
    return path


def _validate_voice_report_target(db: Session, user_id: int, reply_to: int) -> None:
    """Reject attaching a recording/message to another user's SOS report.

    A not-yet-synced report is allowed because over-the-air SOS and direct
    HTTP audio can arrive in either order. If the report is already stored,
    it must belong to the uploader.
    """
    if not reply_to:
        return
    report = db.query(Report).filter(Report.msg_id == reply_to).first()
    if report is not None and report.user_id != user_id:
        raise HTTPException(
            status_code=403,
            detail="Voice message can only reference your own SOS report",
        )


def _find_message(db: Session, message_id: int) -> Message | None:
    msg = db.get(Message, message_id)
    if msg is None:
        msg = db.query(Message).filter(Message.msg_id == message_id).first()
    return msg


@router.get("", response_model=list[MessageOut])
def list_messages(
    user_id: Optional[int] = Query(None, ge=1, le=65535),
    direction: Optional[MessageDirection] = Query(None),
    reply_to: Optional[int] = Query(None, ge=0),
    limit: int = Query(100, ge=1, le=500),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
):
    if not is_operator(principal):
        if user_id is not None and user_id != principal.user_id:
            raise HTTPException(status_code=403, detail="You can only view your own messages")
        user_id = principal.user_id
    q = db.query(Message).order_by(Message.created_at.desc())
    if user_id is not None:
        q = q.filter(Message.user_id == user_id)
    if direction is not None:
        q = q.filter(Message.direction == direction)
    if reply_to is not None:
        q = q.filter(Message.reply_to == reply_to)
    return q.limit(limit).all()


@router.post("/send", response_model=MessageOut, status_code=201)
def send_message(
    payload: MessageSend,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
):
    """Create a downlink message for a user and queue it to the gateway over BLE."""
    ensure_user_scope(principal, payload.user_id)
    user = db.get(User, payload.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.origin is None:
        raise HTTPException(
            status_code=400,
            detail="User has no origin node; cannot route downlink",
        )

    reply_to = payload.reply_to
    if reply_to is None:
        latest = (
            db.query(Report)
            .filter(Report.user_id == payload.user_id)
            .order_by(Report.created_at.desc())
            .first()
        )
        reply_to = latest.msg_id if latest is not None else 0
    _validate_voice_report_target(db, payload.user_id, reply_to)

    msg_id = _new_unique_msg_id(db)
    downlink = DownlinkMessage(
        target_node=user.origin,
        user_id=payload.user_id,
        reply_to=reply_to,
        sender=payload.sender,
        text=payload.text,
        msg_id=msg_id,
    )

    now = datetime.now(timezone.utc)
    msg = Message(
        msg_id=msg_id,
        direction="downlink",
        user_id=payload.user_id,
        reply_to=reply_to,
        target_node=user.origin,
        path=None,
        sender=payload.sender,
        text=payload.text,
        status="pending",
        created_at=now,
    )
    db.add(msg)
    db.flush()

    framed = frame_packet(encode_downlink(downlink))
    # Commit the message before queueing its durable outbound frame so the
    # queue's own DB write never waits behind this request's SQLite write lock.
    db.commit()
    msg.status = "sent" if queue_downlink(framed) else "pending"

    db.commit()
    db.refresh(msg)
    return msg


@router.post("/voice", response_model=MessageOut, status_code=201)
async def upload_voice_message(
    request: Request,
    user_id: int = Query(..., ge=1, le=65535),
    direction: Literal["uplink", "downlink"] = Query("downlink"),
    sender: str = Query("Portal", max_length=SENDER_MAX),
    reply_to: int = Query(0, ge=0, le=4294967295),
    duration_ms: int | None = Query(None, ge=0, le=60 * 60 * 1000),
    transport: str = Query("http", pattern="^(http|mesh)$"),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
):
    """Save a MediaRecorder blob and make it part of a user's conversation.

    This deliberately accepts the raw audio request body instead of multipart
    form data, keeping the browser client and server dependency footprint small.

    The recording itself is stored on the laptop (AUDIO_STORAGE_DIR) and fetched
    over HTTP. Over ESP-NOW the backend only queues a metadata notification
    (``transport=http``, the default). The older chunked mesh transfer remains
    available as an explicit offline fallback via ``transport=mesh``.
    """
    ensure_user_scope(principal, user_id)
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if direction == "downlink" and user.origin is None:
        raise HTTPException(status_code=400, detail="User has no origin node; cannot route voice")
    _validate_voice_report_target(db, user_id, reply_to)
    content_type = _audio_content_type(request.headers.get("content-type"))
    declared_size = request.headers.get("content-length")
    if declared_size and declared_size.isdigit():
        declared_bytes = int(declared_size)
        if declared_bytes > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="Audio recording is too large")
        if (
            direction == "downlink"
            and transport == "mesh"
            and declared_bytes > MESH_MAX_AUDIO_BYTES
        ):
            raise HTTPException(
                status_code=413,
                detail="Voice recording exceeds the offline mesh fallback limit",
            )

    sender_name = (sender or "").strip()
    if direction == "downlink":
        sender_name = sender_name or "Portal"
    else:
        sender_name = sender_name or (user.name or "").strip() or "Civilian"
    sender_name = sender_name[:SENDER_MAX]

    voice_id = _new_unique_msg_id(db)
    AUDIO_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    storage_name = f"{uuid4().hex}{_AUDIO_EXTENSIONS[content_type]}"
    path = AUDIO_STORAGE_DIR / storage_name
    outbound_frames: list[bytes] = []
    committed = False
    try:
        size_bytes = 0
        with path.open("xb") as output:
            async for chunk in request.stream():
                size_bytes += len(chunk)
                if size_bytes > MAX_AUDIO_BYTES:
                    raise HTTPException(status_code=413, detail="Audio recording is too large")
                output.write(chunk)
        if size_bytes == 0:
            raise HTTPException(status_code=400, detail="Audio recording is empty")
        if direction == "downlink" and transport == "mesh":
            if size_bytes > MESH_MAX_AUDIO_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="Voice recording exceeds the offline mesh fallback limit",
                )

        if direction == "downlink":
            if transport == "mesh":
                # Offline fallback: full compressed audio as bounded chunks.
                frames = encode_audio_downlink(
                    voice_id=voice_id,
                    target_node=user.origin,
                    user_id=user_id,
                    reply_to=reply_to,
                    content_type=content_type,
                    duration_ms=duration_ms,
                    audio=path.read_bytes(),
                )
                outbound_frames = [frame_packet(frame) for frame in frames]
            else:
                # Primary path: one lightweight metadata notification only.
                notification = encode_audio_notification(
                    voice_id=voice_id,
                    target_node=user.origin,
                    user_id=user_id,
                    reply_to=reply_to,
                    content_type=content_type,
                    duration_ms=duration_ms,
                )
                outbound_frames = [frame_packet(notification)]

        message = Message(
            msg_id=voice_id,
            direction=direction,
            user_id=user_id,
            reply_to=reply_to,
            target_node=user.origin if direction == "downlink" else None,
            path=None,
            sender=sender_name,
            text="Voice message",
            status="pending" if direction == "downlink" else "received",
            created_at=datetime.now(timezone.utc),
        )
        message.audio = VoiceMessage(
            storage_name=storage_name,
            content_type=content_type,
            size_bytes=size_bytes,
            duration_ms=duration_ms,
        )
        db.add(message)
        db.commit()
        committed = True
        db.refresh(message)
    except BaseException:
        # Roll back metadata and remove any partial file on invalid or
        # interrupted uploads (including client disconnects/cancellations) so
        # no orphaned rows or files remain.
        db.rollback()
        if not committed:
            path.unlink(missing_ok=True)
        raise

    if direction == "downlink":
        queued = False
        try:
            queued = all(queue_downlink(framed) for framed in outbound_frames)
        except Exception:
            logger.exception("Failed to queue voice message %s", message.id)
        message.status = "sent" if queued else "pending"
        try:
            db.commit()
            db.refresh(message)
        except Exception:
            db.rollback()
            logger.exception(
                "Voice message %s remains stored but delivery status could not be updated",
                message.id,
            )
            try:
                db.refresh(message)
            except Exception:
                pass
    return message


@router.get("/{message_id}/audio")
def get_voice_message(
    message_id: int,
    user_id: Optional[int] = Query(None, ge=1, le=65535),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
):
    message = _find_message(db, message_id)
    if not message or not message.audio:
        raise HTTPException(status_code=404, detail="Voice message not found")
    if user_id is not None and message.user_id != user_id:
        # Do not reveal whether another conversation's recording exists.
        raise HTTPException(status_code=404, detail="Voice message not found")
    if not is_operator(principal) and message.user_id != principal.user_id:
        raise HTTPException(status_code=404, detail="Voice message not found")
    path = _voice_storage_path(message.audio.storage_name)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Voice recording is unavailable")
    return FileResponse(
        path,
        media_type=message.audio.content_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _messages_for_user(
    db: Session,
    user_id: int,
    direction: str,
    limit: int,
) -> list[Message]:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return (
        db.query(Message)
        .filter(Message.user_id == user_id, Message.direction == direction)
        .order_by(Message.created_at.desc())
        .limit(limit)
        .all()
    )


@router.get("/upstream/{user_id}", response_model=list[MessageOut])
def list_upstream_messages(
    user_id: int,
    limit: int = Query(100, ge=1, le=500),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
):
    ensure_user_scope(principal, user_id)
    return _messages_for_user(db, user_id, "uplink", limit)


@router.get("/downstream/{user_id}", response_model=list[MessageOut])
def list_downstream_messages(
    user_id: int,
    limit: int = Query(100, ge=1, le=500),
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
):
    ensure_user_scope(principal, user_id)
    return _messages_for_user(db, user_id, "downlink", limit)


@router.get("/{message_id}", response_model=MessageOut)
def get_message(
    message_id: int,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
):
    msg = _find_message(db, message_id)
    if not msg or (not is_operator(principal) and msg.user_id != principal.user_id):
        raise HTTPException(status_code=404, detail="Message not found")
    return msg


@router.post("", response_model=MessageOut, status_code=201)
def create_message(
    payload: MessageCreate,
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    if payload.msg_id is not None:
        existing = db.query(Message).filter(Message.msg_id == payload.msg_id).first()
        if existing:
            raise HTTPException(status_code=409, detail=f"msg_id {payload.msg_id} already exists")
    else:
        payload = payload.model_copy(update={"msg_id": _new_unique_msg_id(db)})
    if payload.user_id is not None:
        user = db.get(User, payload.user_id)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        _validate_voice_report_target(db, payload.user_id, payload.reply_to)
    now = datetime.now(timezone.utc)
    msg = Message(
        msg_id=payload.msg_id,
        direction=payload.direction,
        user_id=payload.user_id,
        reply_to=payload.reply_to,
        target_node=payload.target_node,
        path=payload.path,
        sender=payload.sender,
        text=payload.text,
        status=payload.status,
        created_at=now,
    )
    db.add(msg)
    db.commit()
    db.refresh(msg)
    return msg


@router.patch("/{message_id}", response_model=MessageOut)
def update_message(
    message_id: int,
    payload: MessageUpdate,
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    msg = _find_message(db, message_id)
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")
    data = payload.model_dump(exclude_unset=True)
    if "user_id" in data and data["user_id"] is not None:
        user = db.get(User, data["user_id"])
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
    if "user_id" in data or "reply_to" in data:
        effective_user_id = data["user_id"] if "user_id" in data else msg.user_id
        effective_reply_to = data["reply_to"] if "reply_to" in data else msg.reply_to
        if effective_user_id is not None:
            _validate_voice_report_target(db, effective_user_id, effective_reply_to or 0)
    for k, v in data.items():
        setattr(msg, k, v)
    db.commit()
    db.refresh(msg)
    return msg


@router.delete("/{message_id}", status_code=204)
def delete_message(
    message_id: int,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    msg = _find_message(db, message_id)
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")
    audio = msg.audio
    storage_name = audio.storage_name if audio is not None else None
    db.delete(msg)
    db.commit()
    if storage_name:
        try:
            _voice_storage_path(storage_name).unlink(missing_ok=True)
        except Exception:
            logger.warning("Could not remove voice file for deleted message %s", message_id)
    return None
