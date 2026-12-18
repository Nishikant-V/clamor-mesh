from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import Base, utcnow
from packets.serial_schema import REPLY_MSG_MAX, SENDER_MAX


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("msg_id", name="uq_messages_msg_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    msg_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    direction: Mapped[str] = mapped_column(String(8))

    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.user_id"), nullable=True, index=True
    )
    reply_to: Mapped[int] = mapped_column(Integer, default=0, index=True)
    target_node: Mapped[int | None] = mapped_column(Integer, nullable=True)
    path: Mapped[list | None] = mapped_column(JSON, nullable=True)

    sender: Mapped[str] = mapped_column(String(SENDER_MAX), default="")
    text: Mapped[str] = mapped_column(String(REPLY_MSG_MAX))

    status: Mapped[str] = mapped_column(String(16), default="pending")
    # Downlink voice delivery transport ("http" metadata notification or
    # "mesh" chunked ESP-NOW fallback), preserved so retries use the same path.
    transport: Mapped[str | None] = mapped_column(String(8), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped["User | None"] = relationship(back_populates="messages")
    audio: Mapped["VoiceMessage | None"] = relationship(
        back_populates="message", cascade="all, delete-orphan", uselist=False
    )


class VoiceMessage(Base):
    """Audio attachment stored alongside a chat message.

    The recording itself is kept on the configured filesystem volume. Keeping
    only its opaque filename and playback details in the database means this
    works with PostgreSQL without putting large blobs in the database.
    """

    __tablename__ = "voice_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), unique=True, index=True
    )
    storage_name: Mapped[str] = mapped_column(String(96), unique=True)
    content_type: Mapped[str] = mapped_column(String(80))
    size_bytes: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Set only for audio arriving through the mesh. They make chunk reassembly
    # durable across backend restarts without retaining audio in RAM.
    mesh_voice_id: Mapped[int | None] = mapped_column(Integer, unique=True, nullable=True, index=True)
    expected_chunks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    received_chunks: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    message: Mapped["Message"] = relationship(back_populates="audio")
