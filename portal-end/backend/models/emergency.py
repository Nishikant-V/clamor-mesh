"""Locally stored emergency facilities and simulated offline dispatches."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import Base, utcnow


class EmergencyFacility(Base):
    """Named hospital, police station or fire station from the offline dataset."""

    __tablename__ = "emergency_facilities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_ref: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lon: Mapped[float] = mapped_column(Float, nullable=False)
    address: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    phone: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    website: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    email: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(80), nullable=False, default="OpenStreetMap")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    dispatches: Mapped[list["Dispatch"]] = relationship(back_populates="facility")


class Dispatch(Base):
    """Persistent local dispatch simulation record for an incident and facility."""

    __tablename__ = "dispatches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"), nullable=False, index=True
    )
    facility_id: Mapped[int] = mapped_column(
        ForeignKey("emergency_facilities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    responder_category: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="dispatch_initiated", index=True
    )
    distance_m: Mapped[float] = mapped_column(Float, nullable=False)
    duration_s: Mapped[float] = mapped_column(Float, nullable=False)
    route_geometry: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow
    )

    facility: Mapped[EmergencyFacility] = relationship(back_populates="dispatches")
