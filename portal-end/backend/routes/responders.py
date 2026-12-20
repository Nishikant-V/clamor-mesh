from __future__ import annotations

import math

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from auth import Principal, require_admin, require_operator
from database import get_db
from models.report import Report
from models.responder import Assignment, Responder
from schemas.responder import (
    AssignmentCreate,
    AssignmentOut,
    RecommendationOut,
    ResponderCandidateOut,
    ResponderCreate,
    ResponderLocationUpdate,
    ResponderOut,
    ResponderUpdate,
)
from services import responder_assignment as service

router = APIRouter(prefix="/api", tags=["responders"])


def _get_report(db: Session, report_id: int) -> Report:
    report = db.get(Report, report_id)
    if report is None:
        report = db.query(Report).filter(Report.msg_id == report_id).first()
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    return report


def _responder_out(responder: Responder, *, now=None) -> ResponderOut:
    return ResponderOut(
        id=responder.id,
        name=responder.name,
        specialisation=responder.specialisation,
        availability=(responder.availability or "").upper(),
        lat=responder.lat,
        lon=responder.lon,
        gps_updated_at=responder.gps_updated_at,
        created_at=responder.created_at,
        gps_stale=service.is_gps_stale(responder, now)
        if service.valid_coordinates(responder.lat, responder.lon)
        else True,
    )


def _assignment_out(assignment: Assignment, responder: Responder) -> AssignmentOut:
    return AssignmentOut(
        id=assignment.id,
        report_id=assignment.report_id,
        responder_id=assignment.responder_id,
        active=assignment.active,
        distance_m=assignment.distance_m,
        duration_s=assignment.duration_s,
        eta_minutes=max(1, int(math.ceil(assignment.duration_s / 60.0))),
        score=assignment.score,
        explanation=assignment.explanation,
        route_geometry=assignment.route_geometry or [],
        assigned_at=assignment.assigned_at,
        responder=_responder_out(responder),
    )


def _candidate_out(candidate: service.RankedCandidate) -> ResponderCandidateOut:
    responder = candidate.responder
    return ResponderCandidateOut(
        responder_id=responder.id,
        name=responder.name,
        specialisation=responder.specialisation,
        availability=(responder.availability or "").upper(),
        lat=float(responder.lat),
        lon=float(responder.lon),
        gps_updated_at=responder.gps_updated_at,
        distance_m=candidate.distance_m,
        duration_s=candidate.duration_s,
        eta_minutes=candidate.eta_minutes,
        score=candidate.score,
        explanation=candidate.explanation,
        route_geometry=candidate.route_geometry,
    )


def _validate_specialisation(value: str) -> None:
    if value not in service.SUPPORTED_SPECIALISATIONS:
        raise HTTPException(
            status_code=422,
            detail=(
                "Unknown specialisation. Use one of: "
                + ", ".join(service.SUPPORTED_SPECIALISATIONS)
            ),
        )


@router.get("/responders", response_model=list[ResponderOut])
def list_responders(
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    now = service.utcnow()
    rows = db.query(Responder).order_by(Responder.id.asc()).all()
    return [_responder_out(row, now=now) for row in rows]


@router.post("/responders", response_model=ResponderOut, status_code=201)
def create_responder(
    payload: ResponderCreate,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _validate_specialisation(payload.specialisation)
    has_lat = payload.lat is not None
    has_lon = payload.lon is not None
    if has_lat != has_lon:
        raise HTTPException(status_code=422, detail="Both lat and lon are required together.")
    now = service.utcnow()
    responder = Responder(
        name=payload.name.strip(),
        specialisation=payload.specialisation,
        availability=payload.availability,
        lat=payload.lat,
        lon=payload.lon,
        gps_updated_at=now if has_lat and has_lon else None,
        created_at=now,
    )
    if not responder.name:
        raise HTTPException(status_code=422, detail="Responder name is required.")
    db.add(responder)
    db.commit()
    db.refresh(responder)
    return _responder_out(responder, now=now)


@router.patch("/responders/{responder_id}", response_model=ResponderOut)
def update_responder(
    responder_id: int,
    payload: ResponderUpdate,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    responder = db.get(Responder, responder_id)
    if responder is None:
        raise HTTPException(status_code=404, detail="Responder not found")
    data = payload.model_dump(exclude_unset=True)
    if "specialisation" in data and data["specialisation"] is not None:
        _validate_specialisation(data["specialisation"])
    if "name" in data and data["name"] is not None:
        name = data["name"].strip()
        if not name:
            raise HTTPException(status_code=422, detail="Responder name is required.")
        responder.name = name
    if data.get("specialisation") is not None:
        responder.specialisation = data["specialisation"]
    if data.get("availability") is not None:
        responder.availability = data["availability"]
    if "lat" in data or "lon" in data:
        lat = data.get("lat")
        lon = data.get("lon")
        if lat is None and lon is None:
            responder.lat = None
            responder.lon = None
            responder.gps_updated_at = None
        elif lat is None or lon is None:
            raise HTTPException(status_code=422, detail="Both lat and lon are required together.")
        else:
            responder.lat = lat
            responder.lon = lon
            responder.gps_updated_at = service.utcnow()
    db.commit()
    db.refresh(responder)
    return _responder_out(responder)


@router.post("/responders/{responder_id}/location", response_model=ResponderOut)
def update_responder_location(
    responder_id: int,
    payload: ResponderLocationUpdate,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    responder = db.get(Responder, responder_id)
    if responder is None:
        raise HTTPException(status_code=404, detail="Responder not found")
    now = service.utcnow()
    responder.lat = payload.lat
    responder.lon = payload.lon
    responder.gps_updated_at = now
    db.commit()
    db.refresh(responder)
    return _responder_out(responder, now=now)


@router.post("/reports/{report_id}/responders/recommend", response_model=RecommendationOut)
def recommend_responders(
    report_id: int,
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    report = _get_report(db, report_id)
    if service.report_coordinates(report) is None:
        raise HTTPException(
            status_code=400,
            detail="This emergency report has no valid GPS coordinates to route to.",
        )
    try:
        ranked = service.build_ranked_candidates(db, report)
    except service.ReportLocationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except service.RoutingUnavailableError as exc:
        raise HTTPException(
            status_code=502,
            detail="Routing service is unavailable right now. No responder was ranked.",
        ) from exc
    return RecommendationOut(
        report_id=report.id,
        required_specialisations=service.required_specialisations(report),
        candidates=[_candidate_out(item) for item in ranked[:3]],
    )


@router.get("/reports/{report_id}/assignment", response_model=AssignmentOut | None)
def get_report_assignment(
    report_id: int,
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    report = _get_report(db, report_id)
    assignment = service.active_assignment_for_report(db, report.id)
    if assignment is None:
        return None
    responder = db.get(Responder, assignment.responder_id)
    if responder is None:
        return None
    return _assignment_out(assignment, responder)


@router.post("/reports/{report_id}/assignments", response_model=AssignmentOut, status_code=201)
def assign_responder(
    report_id: int,
    payload: AssignmentCreate,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    report = _get_report(db, report_id)
    if service.report_coordinates(report) is None:
        raise HTTPException(
            status_code=400,
            detail="This emergency report has no valid GPS coordinates to route to.",
        )

    existing = service.active_assignment_for_report(db, report.id)
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail="This report already has an active responder assignment.",
        )

    responder = db.get(Responder, payload.responder_id)
    if responder is None:
        raise HTTPException(status_code=404, detail="Responder not found")

    if service.active_assignment_for_responder(db, responder.id) is not None:
        raise HTTPException(
            status_code=409,
            detail="This responder already has an active assignment.",
        )
    if (responder.availability or "").upper() != "AVAILABLE":
        raise HTTPException(
            status_code=409,
            detail=f"Responder is not available (currently {responder.availability}).",
        )
    if not service.valid_coordinates(responder.lat, responder.lon):
        raise HTTPException(status_code=400, detail="Responder has no valid GPS location.")
    if service.is_gps_stale(responder):
        raise HTTPException(
            status_code=400,
            detail="Responder GPS location is stale. Update the responder location first.",
        )

    try:
        ranked = service.build_ranked_candidates(db, report)
    except service.ReportLocationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except service.RoutingUnavailableError as exc:
        raise HTTPException(
            status_code=502,
            detail="Routing service is unavailable right now. No assignment was saved.",
        ) from exc

    candidate = service.find_candidate(ranked, responder.id)
    if candidate is None:
        raise HTTPException(
            status_code=502,
            detail="Could not calculate a road route for the selected responder.",
        )

    now = service.utcnow()
    assignment = Assignment(
        report_id=report.id,
        responder_id=responder.id,
        active=True,
        distance_m=candidate.distance_m,
        duration_s=candidate.duration_s,
        score=candidate.score,
        explanation=candidate.explanation,
        route_geometry=candidate.route_geometry,
        assigned_at=now,
    )
    responder.availability = "ASSIGNED"
    db.add(assignment)
    db.commit()
    db.refresh(assignment)
    db.refresh(responder)
    return _assignment_out(assignment, responder)


@router.delete("/reports/{report_id}/assignment", status_code=204)
def release_report_assignment(
    report_id: int,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Release the active responder assignment and make the responder available."""
    report = _get_report(db, report_id)
    released = service.release_active_assignment(db, report.id)
    if released is None:
        raise HTTPException(status_code=404, detail="Report has no active responder assignment.")
    db.commit()
    return None
