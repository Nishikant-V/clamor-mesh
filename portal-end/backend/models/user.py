from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from database import Base, utcnow
from packets.serial_schema import NAME_MAX, PHONE_MAX


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(NAME_MAX), default="")
    phone: Mapped[str] = mapped_column(String(PHONE_MAX), default="")
    origin: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    reports: Mapped[list["Report"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    messages: Mapped[list["Message"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


def upsert_user(
    db: Session,
    user_id: int,
    name: str = "",
    phone: str = "",
    origin: int | None = None,
) -> User:
    """Create or update a User row.

    On create: sets all supplied fields.
    On update: overwrites name/phone/origin only when non-empty / not None,
    and always bumps last_seen.
    """
    user = db.get(User, user_id)
    if user is None:
        user = User(
            user_id=user_id,
            name=name,
            phone=phone,
            origin=origin,
            first_seen=utcnow(),
            last_seen=utcnow(),
        )
        db.add(user)
        return user

    if name:
        user.name = name
    if phone:
        user.phone = phone
    if origin is not None:
        user.origin = origin
    user.last_seen = utcnow()
    return user
