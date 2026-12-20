from datetime import datetime

from sqlalchemy import DateTime, Integer, LargeBinary
from sqlalchemy.orm import Mapped, mapped_column

from database import Base, utcnow


class OutboundFrame(Base):
    """Durable queue for downlink BLE frames accepted for transmission.

    Frames are inserted when the backend accepts a downlink for a connected
    gateway and removed only after the BLE write succeeds. On restart the queue
    is restored, so a crash before transmission does not drop acks/messages.
    """

    __tablename__ = "outbound_frames"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    frame: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, index=True
    )
