from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

FacilityCategory = Literal["hospital", "police_station", "fire_station"]
DispatchStatus = Literal["dispatch_initiated", "in_progress", "completed"]


class FacilityOut(BaseModel):
    id: int
    source_ref: str
    name: str
    category: FacilityCategory
    category_label: str
    lat: float
    lon: float
    address: str
    phone: str
    website: str
    email: str
    source: str


class NearestResponderCandidateOut(BaseModel):
    facility: FacilityOut
    facility_id: int
    name: str
    category: FacilityCategory
    category_label: str
    lat: float
    lon: float
    address: str
    phone: str
    website: str
    email: str
    distance_m: float
    duration_s: float
    eta_minutes: int
    route_geometry: list[list[float]]


class NearestRespondersResponse(BaseModel):
    report_id: int
    incident_category: str
    required_category: FacilityCategory
    required_category_label: str
    simulated: bool = True
    candidates: list[NearestResponderCandidateOut]


class DispatchCreate(BaseModel):
    facility_id: int = Field(ge=1)


class DispatchStatusUpdate(BaseModel):
    status: DispatchStatus


class DispatchOut(BaseModel):
    id: int
    report_id: int
    facility_id: int
    responder_category: FacilityCategory
    responder_category_label: str
    status: DispatchStatus
    status_label: str
    distance_m: float
    duration_s: float
    eta_minutes: int
    route_geometry: list[list[float]]
    simulated: bool
    simulation_notice: str
    created_at: datetime
    updated_at: datetime
    facility: FacilityOut
