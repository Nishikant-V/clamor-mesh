from __future__ import annotations

import math
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from auth import Principal, require_admin, require_operator
from database import get_db
from models.emergency import Dispatch, EmergencyFacility
from models.report import Report
from schemas.emergency import (
    DispatchCreate,
    DispatchOut,
    DispatchStatusUpdate,
    FacilityOut,
    NearestResponderCandidateOut,
    NearestRespondersResponse,
)
from services import offline_responders as service

router = APIRouter(prefix="/api", tags=["offline-responders"])

SIMULATION_NOTICE = (
    "Offline simulation only - no real hospital, police station or fire service "
    "was contacted or dispatched."
)


def _get_report(db: Session, report_id: int) -> Report:
    report = db.get(Report, report_id)
    if report is None:
        report = db.query(Report).filter(Report.msg_id == report_id).first()
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    return report


def _facility_out(facility: EmergencyFacility) -> FacilityOut:
    return FacilityOut(
        id=facility.id,
        source_ref=facility.source_ref,
        name=facility.name,
        category=facility.category,
        category_label=service.FACILITY_CATEGORY_LABELS.get(facility.category, facility.category),
        lat=float(facility.lat),
        lon=float(facility.lon),
        address=facility.address or "",
        phone=facility.phone or "",
        website=facility.website or "",
        email=facility.email or "",
        source=facility.source or "OpenStreetMap",
    )


def _eta_minutes(duration_s: float) -> int:
    return max(1, int(math.ceil(float(duration_s) / 60.0)))


def _dispatch_out(dispatch: Dispatch, facility: EmergencyFacility | None = None) -> DispatchOut:
    row = facility if facility is not None else dispatch.facility
    if row is None:
        raise HTTPException(status_code=500, detail="Dispatch facility record is missing.")
    status = dispatch.status if dispatch.status in service.DISPATCH_STATUSES else "dispatch_initiated"
    return DispatchOut(
        id=dispatch.id,
        report_id=dispatch.report_id,
        facility_id=dispatch.facility_id,
        responder_category=dispatch.responder_category,
        responder_category_label=service.FACILITY_CATEGORY_LABELS.get(
            dispatch.responder_category, dispatch.responder_category
        ),
        status=status,
        status_label=service.DISPATCH_STATUS_LABELS.get(status, status),
        distance_m=float(dispatch.distance_m),
        duration_s=float(dispatch.duration_s),
        eta_minutes=_eta_minutes(dispatch.duration_s),
        route_geometry=dispatch.route_geometry or [],
        simulated=True,
        simulation_notice=SIMULATION_NOTICE,
        created_at=dispatch.created_at,
        updated_at=dispatch.updated_at or dispatch.created_at,
        facility=_facility_out(row),
    )


def _raise(exc: service.OfflineResponderError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/facilities", response_model=list[FacilityOut])
def list_facilities(
    category: Optional[str] = Query(None),
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    if category is not None and category not in service.FACILITY_CATEGORIES:
        raise HTTPException(
            status_code=422,
            detail=(
                "Unknown facility category. Use one of: "
                + ", ".join(service.FACILITY_CATEGORIES)
            ),
        )
    try:
        service.ensure_facilities_seeded(db)
    except service.OfflineResponderError as exc:
        _raise(exc)
    query = db.query(EmergencyFacility)
    if category is not None:
        query = query.filter(EmergencyFacility.category == category)
    rows = query.order_by(
        EmergencyFacility.category.asc(),
        EmergencyFacility.name.asc(),
        EmergencyFacility.id.asc(),
    ).all()
    return [_facility_out(row) for row in rows]


@router.get("/reports/{report_id}/nearest-responders", response_model=NearestRespondersResponse)
def find_nearest_responders(
    report_id: int,
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    report = _get_report(db, report_id)
    try:
        required, candidates = service.nearest_facilities(db, report)
        incident_label = service.INCIDENT_CATEGORY_LABELS.get(
            service.effective_incident_category(report), "Unknown"
        )
    except service.OfflineResponderError as exc:
        _raise(exc)
    required_label = service.FACILITY_CATEGORY_LABELS[required]
    return NearestRespondersResponse(
        report_id=report.id,
        incident_category=incident_label,
        required_category=required,
        required_category_label=required_label,
        simulated=True,
        candidates=[
            NearestResponderCandidateOut(
                facility=_facility_out(item.facility),
                facility_id=item.facility.id,
                name=item.facility.name,
                category=item.facility.category,
                category_label=required_label,
                lat=float(item.facility.lat),
                lon=float(item.facility.lon),
                address=item.facility.address or "",
                phone=item.facility.phone or "",
                website=item.facility.website or "",
                email=item.facility.email or "",
                distance_m=item.distance_m,
                duration_s=item.duration_s,
                eta_minutes=item.eta_minutes,
                route_geometry=item.route_geometry,
            )
            for item in candidates
        ],
    )


@router.post("/reports/{report_id}/dispatches", response_model=DispatchOut, status_code=201)
def create_dispatch(
    report_id: int,
    payload: DispatchCreate,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    report = _get_report(db, report_id)
    try:
        dispatch, facility = service.create_dispatch(db, report, payload.facility_id)
    except service.OfflineResponderError as exc:
        _raise(exc)
    return _dispatch_out(dispatch, facility)


@router.get("/reports/{report_id}/dispatches", response_model=list[DispatchOut])
def list_dispatches(
    report_id: int,
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    report = _get_report(db, report_id)
    rows = service.list_dispatches(db, report)
    return [_dispatch_out(row) for row in rows]


@router.patch("/dispatches/{dispatch_id}", response_model=DispatchOut)
def update_dispatch(
    dispatch_id: int,
    payload: DispatchStatusUpdate,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    dispatch = db.get(Dispatch, dispatch_id)
    if dispatch is None:
        raise HTTPException(status_code=404, detail="Dispatch record not found")
    try:
        updated = service.update_dispatch_status(db, dispatch, payload.status)
    except service.OfflineResponderError as exc:
        _raise(exc)
    return _dispatch_out(updated)
