from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

ResponderAvailability = Literal["AVAILABLE", "ASSIGNED", "BUSY", "OFFLINE"]


class ResponderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    specialisation: str = Field(min_length=1, max_length=40)
    availability: ResponderAvailability = "AVAILABLE"
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lon: Optional[float] = Field(default=None, ge=-180, le=180)


class ResponderUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    specialisation: Optional[str] = Field(default=None, min_length=1, max_length=40)
    availability: Optional[ResponderAvailability] = None
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lon: Optional[float] = Field(default=None, ge=-180, le=180)


class ResponderLocationUpdate(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class ResponderOut(BaseModel):
    id: int
    name: str
    specialisation: str
    availability: str
    lat: float | None = None
    lon: float | None = None
    gps_updated_at: datetime | None = None
    created_at: datetime
    gps_stale: bool = False


class ResponderCandidateOut(BaseModel):
    responder_id: int
    name: str
    specialisation: str
    availability: str
    lat: float
    lon: float
    gps_updated_at: datetime | None = None
    distance_m: float
    duration_s: float
    eta_minutes: int
    score: float
    explanation: str
    route_geometry: list[list[float]]


class RecommendationOut(BaseModel):
    report_id: int
    required_specialisations: list[str]
    candidates: list[ResponderCandidateOut]


class AssignmentCreate(BaseModel):
    responder_id: int = Field(ge=1)


class AssignmentOut(BaseModel):
    id: int
    report_id: int
    responder_id: int
    active: bool
    distance_m: float
    duration_s: float
    eta_minutes: int
    score: float
    explanation: str
    route_geometry: list[list[float]]
    assigned_at: datetime
    responder: ResponderOut
