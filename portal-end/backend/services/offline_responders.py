"""Offline emergency-responder discovery, routing and simulated dispatch.

The facility dataset is a verified OpenStreetMap snapshot bundled with the
backend (``data/emergency_facilities.json``) and seeded into the local SQLite
``emergency_facilities`` table. Routes use the same bundled Bengaluru road
graph as the rest of the portal (``services.local_routing`` through
``services.osrm``); no network service is contacted at runtime.
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from models.emergency import Dispatch, EmergencyFacility
from models.report import Report
from packets.serial_schema import Category
from services import osrm

logger = logging.getLogger(__name__)

DATASET_PATH = Path(__file__).resolve().parent.parent / "data" / "emergency_facilities.json"
DATASET_FORMAT = "net0-emergency-facilities-v1"

FACILITY_CATEGORIES = ("hospital", "police_station", "fire_station")
FACILITY_CATEGORY_LABELS = {
    "hospital": "Hospital",
    "police_station": "Police station",
    "fire_station": "Fire station",
}
INCIDENT_CATEGORY_LABELS = {
    0: "Unknown",
    1: "Medical",
    2: "Trapped",
    3: "Fire",
    4: "Flood",
    5: "Structural",
    6: "Security",
    7: "Hazmat",
    8: "Other",
}
# Incident categories that map to a responder facility type. Trapped/SAR
# incidents are handled by the fire/rescue facilities in the bundled
# offline dataset (search-and-rescue crews correspond to fire stations there).
# Every other category raises an explicit error rather than guessing.
INCIDENT_CATEGORY_TO_FACILITY = {
    int(Category.MEDICAL): "hospital",
    int(Category.TRAPPED): "fire_station",
    int(Category.FIRE): "fire_station",
    int(Category.SECURITY): "police_station",
}
DISPATCH_STATUSES = ("dispatch_initiated", "in_progress", "completed")
DISPATCH_TRANSITIONS = {
    "dispatch_initiated": {"in_progress", "completed"},
    "in_progress": {"completed"},
    "completed": set(),
}
DISPATCH_STATUS_LABELS = {
    "dispatch_initiated": "Dispatch initiated",
    "in_progress": "Simulated response in progress",
    "completed": "Completed (simulation)",
}
DEFAULT_NEAREST_LIMIT = 5
DEFAULT_MAX_ROUTE_PROBES = 15
MAX_FALLBACK_PROBES = 45


class OfflineResponderError(RuntimeError):
    """Base error for offline emergency-responder lookup/dispatch."""

    status_code = 503


class ReportLocationError(OfflineResponderError):
    status_code = 400


class CategoryMappingError(OfflineResponderError):
    status_code = 400


class FacilityNotFoundError(OfflineResponderError):
    status_code = 404


class FacilityCategoryMismatchError(OfflineResponderError):
    status_code = 400


class NoRoutableFacilityError(OfflineResponderError):
    status_code = 404


class RouteUnavailableError(OfflineResponderError):
    status_code = 502


class InvalidDispatchStatusError(OfflineResponderError):
    status_code = 422


class InvalidDispatchTransitionError(OfflineResponderError):
    status_code = 409


class DuplicateDispatchError(OfflineResponderError):
    status_code = 409


@dataclass(frozen=True)
class RoutedFacility:
    facility: EmergencyFacility
    distance_m: float
    duration_s: float
    route_geometry: list[list[float]]

    @property
    def eta_minutes(self) -> int:
        return max(1, int(math.ceil(self.duration_s / 60.0)))


_dataset_lock = threading.Lock()
_dataset_cache: dict[str, Any] | None = None
_dataset_cache_key: tuple[str, int, int] | None = None


def dataset_path() -> Path:
    configured = (os.getenv("EMERGENCY_FACILITIES_PATH") or "").strip()
    return Path(configured) if configured else DATASET_PATH


def clear_dataset_cache() -> None:
    global _dataset_cache, _dataset_cache_key
    with _dataset_lock:
        _dataset_cache = None
        _dataset_cache_key = None


def load_dataset(path: Path | None = None) -> dict[str, Any]:
    """Load and validate the bundled facility snapshot (cached per file version)."""
    global _dataset_cache, _dataset_cache_key
    resolved = (path or dataset_path()).resolve()
    try:
        stat = resolved.stat()
    except OSError as exc:
        raise OfflineResponderError("Local emergency facility dataset is unavailable.") from exc
    key = (str(resolved), stat.st_mtime_ns, stat.st_size)
    with _dataset_lock:
        if _dataset_cache is not None and _dataset_cache_key == key:
            return _dataset_cache
        try:
            payload = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise OfflineResponderError("Local emergency facility dataset could not be read.") from exc
        if not isinstance(payload, dict) or payload.get("format") != DATASET_FORMAT:
            raise OfflineResponderError("Local emergency facility dataset has an unsupported format.")
        raw_facilities = payload.get("facilities")
        if not isinstance(raw_facilities, list) or not raw_facilities:
            raise OfflineResponderError("Local emergency facility dataset is empty.")
        facilities: list[dict[str, Any]] = []
        for item in raw_facilities:
            if not isinstance(item, dict):
                raise OfflineResponderError("Local emergency facility dataset has a malformed entry.")
            source_ref = str(item.get("source_ref") or "").strip()
            name = str(item.get("name") or "").strip()
            category = str(item.get("category") or "").strip()
            lat = item.get("lat")
            lon = item.get("lon")
            if (
                not source_ref
                or not name
                or category not in FACILITY_CATEGORIES
                or isinstance(lat, bool)
                or isinstance(lon, bool)
                or not isinstance(lat, (int, float))
                or not isinstance(lon, (int, float))
                or not math.isfinite(float(lat))
                or not math.isfinite(float(lon))
                or abs(float(lat)) > 90
                or abs(float(lon)) > 180
            ):
                raise OfflineResponderError("Local emergency facility dataset has an invalid entry.")
            facilities.append(
                {
                    "source_ref": source_ref[:64],
                    "name": name[:160],
                    "category": category,
                    "lat": float(lat),
                    "lon": float(lon),
                    "address": str(item.get("address") or "").strip()[:400],
                    "phone": str(item.get("phone") or "").strip()[:80],
                    "website": str(item.get("website") or "").strip()[:300],
                    "email": str(item.get("email") or "").strip()[:160],
                }
            )
        payload = {
            "format": DATASET_FORMAT,
            "snapshot_timestamp_utc": str(payload.get("snapshot_timestamp_utc") or ""),
            "source": str(payload.get("source") or "OpenStreetMap"),
            "facilities": facilities,
        }
        _dataset_cache = payload
        _dataset_cache_key = key
        return payload


def ensure_facilities_seeded(db: Session) -> int:
    """Insert missing bundled facilities into SQLite; returns number inserted."""
    dataset = load_dataset()
    existing = {row.source_ref: row for row in db.query(EmergencyFacility).all()}
    inserted = 0
    changed = False
    for item in dataset["facilities"]:
        row = existing.get(item["source_ref"])
        if row is None:
            row = EmergencyFacility(
                source_ref=item["source_ref"],
                name=item["name"],
                category=item["category"],
                lat=item["lat"],
                lon=item["lon"],
                address=item["address"],
                phone=item["phone"],
                website=item["website"],
                email=item["email"],
                source=dataset.get("source") or "OpenStreetMap",
            )
            db.add(row)
            existing[item["source_ref"]] = row
            inserted += 1
            changed = True
            continue
        for field in ("name", "category", "lat", "lon", "address", "phone", "website", "email"):
            value = item[field]
            if getattr(row, field) != value:
                setattr(row, field, value)
                changed = True
    if changed:
        db.commit()
    return inserted


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _valid_coordinates(lat: Any, lon: Any) -> bool:
    if isinstance(lat, bool) or isinstance(lon, bool):
        return False
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return False
    lat_f, lon_f = float(lat), float(lon)
    return (
        math.isfinite(lat_f)
        and math.isfinite(lon_f)
        and abs(lat_f) <= 90
        and abs(lon_f) <= 180
    )


def report_coordinates(report: Report) -> tuple[float, float]:
    if not _valid_coordinates(report.gps_lat, report.gps_lon):
        raise ReportLocationError(
            "This emergency report has no valid GPS coordinates to route from."
        )
    return float(report.gps_lat), float(report.gps_lon)


def effective_incident_category(report: Report) -> int:
    value = report.ai_category if report.ai_category is not None else report.category
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise CategoryMappingError("This incident has no recognised emergency category.") from exc


def required_facility_category(report: Report) -> str:
    category = effective_incident_category(report)
    facility_category = INCIDENT_CATEGORY_TO_FACILITY.get(category)
    if facility_category is None:
        if category in (int(Category.OTHER), int(Category.UNKNOWN)):
            # "Care" (humanitarian_care) has no facility category in the
            # bundled offline dataset; the smart responder assignment still
            # covers it, but the offline facility flow must say so explicitly.
            raise CategoryMappingError(
                "Care (humanitarian care) incidents have no offline facility mapping "
                "in the bundled dataset; the Smart Responder Assignment still applies."
            )
        label = INCIDENT_CATEGORY_LABELS.get(category, f"Category {category}")
        raise CategoryMappingError(
            f"No offline responder category is configured for {label} incidents. "
            "Supported incident categories are Medical, Trapped, Fire and Security."
        )
    return facility_category


def _meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat_scale = 111_000.0
    lon_scale = lat_scale * math.cos(math.radians((lat1 + lat2) / 2.0))
    return math.hypot((lat2 - lat1) * lat_scale, (lon2 - lon1) * lon_scale)


def _route_facility(
    facility: EmergencyFacility,
    incident_lat: float,
    incident_lon: float,
) -> tuple[RoutedFacility | None, str | None]:
    try:
        route = osrm.get_road_route(
            float(facility.lat),
            float(facility.lon),
            incident_lat,
            incident_lon,
        )
    except osrm.OsrmError as exc:
        return None, str(exc)
    if (
        not math.isfinite(route.distance_m)
        or not math.isfinite(route.duration_s)
        or route.distance_m < 0
        or route.duration_s < 0
        or not isinstance(route.geometry, list)
        or len(route.geometry) < 2
    ):
        return None, "Local routing returned an invalid route."
    return (
        RoutedFacility(
            facility=facility,
            distance_m=float(route.distance_m),
            duration_s=float(route.duration_s),
            route_geometry=route.geometry,
        ),
        None,
    )


def nearest_facilities(
    db: Session,
    report: Report,
    *,
    limit: int = DEFAULT_NEAREST_LIMIT,
    max_probes: int = DEFAULT_MAX_ROUTE_PROBES,
) -> tuple[str, list[RoutedFacility]]:
    """Find the nearest routable suitable facility plus practical alternatives."""
    incident_lat, incident_lon = report_coordinates(report)
    required = required_facility_category(report)
    label = FACILITY_CATEGORY_LABELS[required]
    ensure_facilities_seeded(db)

    rows = (
        db.query(EmergencyFacility)
        .filter(EmergencyFacility.category == required)
        .all()
    )
    if not rows:
        raise FacilityNotFoundError(
            f"No {label.lower()} facilities are stored in the local offline dataset."
        )

    ordered = sorted(
        rows,
        key=lambda row: (
            _meters(incident_lat, incident_lon, float(row.lat), float(row.lon)),
            row.name.casefold(),
            row.id,
        ),
    )
    candidates: list[RoutedFacility] = []
    route_errors: list[str] = []
    route_error_keys: set[str] = set()
    probed = 0
    target_probes = min(len(ordered), max(1, max_probes))
    fallback_cap = min(len(ordered), max(target_probes, MAX_FALLBACK_PROBES))
    for row in ordered:
        if probed >= target_probes and len(candidates) >= limit:
            break
        if probed >= fallback_cap:
            break
        probed += 1
        routed, error = _route_facility(row, incident_lat, incident_lon)
        if error:
            route_errors.append(error)
            continue
        if routed is not None:
            candidates.append(routed)

    if not candidates:
        reason = route_errors[-1] if route_errors else "No valid local road route was found."
        raise NoRoutableFacilityError(
            f"No {label.lower()} facility could be reached over the bundled offline road graph. "
            f"{reason}"
        )
    candidates.sort(
        key=lambda item: (
            item.distance_m,
            item.duration_s,
            item.facility.name.casefold(),
            item.facility.id,
        )
    )
    return required, candidates[: max(1, limit)]


def create_dispatch(
    db: Session,
    report: Report,
    facility_id: int,
) -> tuple[Dispatch, EmergencyFacility]:
    incident_lat, incident_lon = report_coordinates(report)
    required = required_facility_category(report)
    active_dispatch = (
        db.query(Dispatch)
        .filter(
            Dispatch.report_id == report.id,
            Dispatch.status.in_(("dispatch_initiated", "in_progress")),
        )
        .first()
    )
    if active_dispatch is not None:
        raise DuplicateDispatchError(
            "This report already has an active simulated dispatch. "
            "Complete it before creating another."
        )
    facility = db.get(EmergencyFacility, facility_id)
    if facility is None:
        raise FacilityNotFoundError("Selected emergency facility was not found in the local dataset.")
    if facility.category != required:
        raise FacilityCategoryMismatchError(
            f"Selected facility is a {FACILITY_CATEGORY_LABELS.get(facility.category, facility.category)}, "
            f"but this incident requires a {FACILITY_CATEGORY_LABELS[required]}."
        )
    try:
        route = osrm.get_road_route(
            float(facility.lat),
            float(facility.lon),
            incident_lat,
            incident_lon,
        )
    except osrm.OsrmError as exc:
        raise RouteUnavailableError(
            f"A local road route could not be calculated for the selected facility. {exc}"
        ) from exc
    now = _utcnow()
    dispatch = Dispatch(
        report_id=report.id,
        facility_id=facility.id,
        responder_category=required,
        status="dispatch_initiated",
        distance_m=float(route.distance_m),
        duration_s=float(route.duration_s),
        route_geometry=route.geometry,
        simulated=True,
        created_at=now,
        updated_at=now,
    )
    db.add(dispatch)
    db.commit()
    db.refresh(dispatch)
    db.refresh(facility)
    return dispatch, facility


def list_dispatches(db: Session, report: Report) -> list[Dispatch]:
    return (
        db.query(Dispatch)
        .filter(Dispatch.report_id == report.id)
        .order_by(Dispatch.created_at.desc(), Dispatch.id.desc())
        .all()
    )


def update_dispatch_status(db: Session, dispatch: Dispatch, status: str) -> Dispatch:
    if status not in DISPATCH_STATUSES:
        raise InvalidDispatchStatusError(
            "Unknown dispatch status. Use one of: " + ", ".join(DISPATCH_STATUSES)
        )
    current = dispatch.status if dispatch.status in DISPATCH_STATUSES else "dispatch_initiated"
    if status == current:
        return dispatch
    if status not in DISPATCH_TRANSITIONS.get(current, set()):
        raise InvalidDispatchTransitionError(
            f"Cannot change dispatch status from {current} to {status}."
        )
    dispatch.status = status
    dispatch.updated_at = _utcnow()
    db.commit()
    db.refresh(dispatch)
    return dispatch
