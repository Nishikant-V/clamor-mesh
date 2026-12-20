"""Deterministic responder filtering and ranking for Smart Responder Assignment.

Ranking uses three explicit components (no Gemini/AI):
  * 40% specialisation match with the report's required responder skills
  * 40% ETA from OSRM road duration (fastest eligible responder scores 1.0)
  * 20% availability (all ranked responders are AVAILABLE, so 1.0)

Only responders who are AVAILABLE, have valid GPS coordinates, have a fresh GPS
timestamp, and have no active assignment are considered.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy.orm import Session

from models.report import Report
from models.responder import Assignment, Responder
from packets.serial_schema import Category
from services import osrm

DEFAULT_GPS_STALE_SECONDS = 300

WEIGHT_SPECIALISATION = 0.40
WEIGHT_ETA = 0.40
WEIGHT_AVAILABILITY = 0.20

SUPPORTED_SPECIALISATIONS = (
    "medical_ems",
    "fire_rescue",
    "law_enforcement",
    "technical_sar",
    "humanitarian_care",
    "coast_guard",
)

SPECIALISATION_LABELS = {
    "medical_ems": "Medical / EMS",
    "fire_rescue": "Fire / Rescue",
    "law_enforcement": "Law Enforcement",
    "technical_sar": "Technical SAR",
    "humanitarian_care": "Humanitarian Care",
    "coast_guard": "Coast Guard",
}

# Mirrors the portal's existing category -> crew mapping (ai/dispatcher.py).
SPECIALISATION_BY_CATEGORY: dict[int, tuple[str, ...]] = {
    int(Category.MEDICAL): ("medical_ems",),
    int(Category.TRAPPED): ("technical_sar",),
    int(Category.FIRE): ("fire_rescue",),
    int(Category.FLOOD): ("coast_guard",),
    int(Category.STRUCTURAL): ("technical_sar",),
    int(Category.SECURITY): ("law_enforcement",),
    int(Category.HAZMAT): ("fire_rescue",),
    int(Category.OTHER): ("humanitarian_care",),
    int(Category.UNKNOWN): ("humanitarian_care",),
}


class ResponderAssignmentError(RuntimeError):
    """Base error for assignment-service failures."""


class ReportLocationError(ResponderAssignmentError):
    """The report has no usable GPS coordinates."""


class RoutingUnavailableError(ResponderAssignmentError):
    """OSRM did not produce any usable road route."""


@dataclass(frozen=True)
class RankedCandidate:
    responder: Responder
    distance_m: float
    duration_s: float
    score: float
    explanation: str
    route_geometry: list[list[float]]

    @property
    def eta_minutes(self) -> int:
        return max(1, int(math.ceil(self.duration_s / 60.0)))


def gps_stale_seconds() -> int:
    raw = os.getenv("RESPONDER_GPS_STALE_SECONDS", str(DEFAULT_GPS_STALE_SECONDS))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_GPS_STALE_SECONDS
    return value if value > 0 else DEFAULT_GPS_STALE_SECONDS


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def valid_coordinates(lat: object, lon: object) -> bool:
    if isinstance(lat, bool) or isinstance(lon, bool):
        return False
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return False
    lat_f = float(lat)
    lon_f = float(lon)
    return (
        math.isfinite(lat_f)
        and math.isfinite(lon_f)
        and abs(lat_f) <= 90
        and abs(lon_f) <= 180
    )


def report_coordinates(report: Report) -> tuple[float, float] | None:
    if not valid_coordinates(report.gps_lat, report.gps_lon):
        return None
    return float(report.gps_lat), float(report.gps_lon)


def is_gps_stale(responder: Responder, now: datetime | None = None) -> bool:
    updated = as_utc(responder.gps_updated_at)
    if updated is None:
        return True
    current = now or utcnow()
    age = (current - updated).total_seconds()
    return age > gps_stale_seconds()


def responder_is_eligible(
    responder: Responder,
    db: Session | None = None,
    *,
    now: datetime | None = None,
) -> bool:
    if (responder.availability or "").upper() != "AVAILABLE":
        return False
    if not valid_coordinates(responder.lat, responder.lon):
        return False
    if is_gps_stale(responder, now):
        return False
    if db is not None:
        active = (
            db.query(Assignment.id)
            .filter(Assignment.responder_id == responder.id, Assignment.active.is_(True))
            .first()
        )
        if active is not None:
            return False
    return True


def required_specialisations(report: Report) -> list[str]:
    values: list[str] = []
    for item in (report.ai_responders or []) + (report.cluster_responders or []):
        if isinstance(item, str) and item in SUPPORTED_SPECIALISATIONS and item not in values:
            values.append(item)
    if values:
        return values
    try:
        category = int(report.category)
    except (TypeError, ValueError):
        category = 0
    return list(SPECIALISATION_BY_CATEGORY.get(category, ("humanitarian_care",)))


def eligible_responders(db: Session, *, now: datetime | None = None) -> list[Responder]:
    rows = db.query(Responder).order_by(Responder.id.asc()).all()
    return [row for row in rows if responder_is_eligible(row, db, now=now)]


def _explanation(
    *,
    specialisation_match: bool,
    eta_minutes: int,
    fastest: bool,
    availability: str,
) -> str:
    if specialisation_match:
        skill = "Specialisation match"
    else:
        skill = "Specialisation mismatch"
    eta = f"ETA {eta_minutes} min"
    if fastest:
        eta += " (fastest)"
    return f"{skill}; {eta}; {availability.lower()}"


def build_ranked_candidates(
    db: Session,
    report: Report,
    *,
    now: datetime | None = None,
    route_loader: Callable[[float, float, float, float], osrm.RoadRoute] | None = None,
) -> list[RankedCandidate]:
    """Fetch OSRM routes and rank all eligible responders deterministically."""
    origin = report_coordinates(report)
    if origin is None:
        raise ReportLocationError("This emergency report does not have valid GPS coordinates.")

    candidates = eligible_responders(db, now=now)
    if not candidates:
        return []

    loader = route_loader or osrm.get_road_route
    required = set(required_specialisations(report))
    raw: list[tuple[Responder, osrm.RoadRoute]] = []
    routing_errors: list[Exception] = []

    for responder in candidates:
        try:
            route = loader(
                float(responder.lat),
                float(responder.lon),
                origin[0],
                origin[1],
            )
            if not isinstance(route, osrm.RoadRoute):
                raise osrm.OsrmError("Routing service returned an invalid route.")
            if not route.geometry or len(route.geometry) < 2:
                raise osrm.OsrmError("Routing service returned an incomplete route geometry.")
        except (osrm.OsrmError, ValueError, TypeError) as exc:
            routing_errors.append(exc)
            continue
        raw.append((responder, route))

    if not raw:
        error = routing_errors[-1] if routing_errors else None
        detail = str(error) if error else "Routing service is unreachable."
        raise RoutingUnavailableError(detail)

    durations = [route.duration_s for _, route in raw]
    min_duration = min(durations)
    max_duration = max(durations)
    span = max_duration - min_duration

    ranked: list[RankedCandidate] = []
    for responder, route in raw:
        specialisation_match = responder.specialisation in required
        if span <= 0:
            eta_score = 1.0
        else:
            eta_score = max(0.0, min(1.0, (max_duration - route.duration_s) / span))
        availability_score = 1.0 if (responder.availability or "").upper() == "AVAILABLE" else 0.0
        score = round(
            (
                WEIGHT_SPECIALISATION * (1.0 if specialisation_match else 0.0)
                + WEIGHT_ETA * eta_score
                + WEIGHT_AVAILABILITY * availability_score
            )
            * 100.0,
            1,
        )
        eta_minutes = max(1, int(math.ceil(route.duration_s / 60.0)))
        fastest = abs(route.duration_s - min_duration) <= 1e-6
        ranked.append(
            RankedCandidate(
                responder=responder,
                distance_m=route.distance_m,
                duration_s=route.duration_s,
                score=score,
                explanation=_explanation(
                    specialisation_match=specialisation_match,
                    eta_minutes=eta_minutes,
                    fastest=fastest,
                    availability=responder.availability,
                ),
                route_geometry=[[float(point[0]), float(point[1])] for point in route.geometry],
            )
        )

    ranked.sort(key=lambda item: (-item.score, item.duration_s, item.distance_m, item.responder.id))
    return ranked


def find_candidate(candidates: list[RankedCandidate], responder_id: int) -> RankedCandidate | None:
    return next((item for item in candidates if item.responder.id == responder_id), None)


def active_assignment_for_report(db: Session, report_id: int) -> Assignment | None:
    return (
        db.query(Assignment)
        .filter(Assignment.report_id == report_id, Assignment.active.is_(True))
        .order_by(Assignment.assigned_at.desc(), Assignment.id.desc())
        .first()
    )


def active_assignment_for_responder(db: Session, responder_id: int) -> Assignment | None:
    return (
        db.query(Assignment)
        .filter(Assignment.responder_id == responder_id, Assignment.active.is_(True))
        .order_by(Assignment.assigned_at.desc(), Assignment.id.desc())
        .first()
    )


def release_assignment(db: Session, assignment: Assignment) -> Assignment:
    """Deactivate an assignment and free its responder if no other active work remains."""
    assignment.active = False
    db.flush()
    responder = db.get(Responder, assignment.responder_id)
    if responder is not None and (responder.availability or "").upper() == "ASSIGNED":
        if active_assignment_for_responder(db, responder.id) is None:
            responder.availability = "AVAILABLE"
    return assignment


def release_active_assignment(db: Session, report_id: int) -> Assignment | None:
    assignment = active_assignment_for_report(db, report_id)
    if assignment is None:
        return None
    return release_assignment(db, assignment)
