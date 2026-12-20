"""Road-routing adapter for responder assignment.

By default routing is fully local: it reads the bundled Bengaluru road graph
derived from the offline PMTiles archive (see ``services.local_routing``) and
never opens a network connection. Setting ``ROAD_ROUTING_BACKEND=osrm`` or an
explicit ``OSRM_BASE_URL`` selects the optional external OSRM client instead.

Only real routed responses are accepted. There is deliberately no straight-line
fallback: if routing is unavailable or returns an invalid payload the caller
gets :class:`OsrmError` and must surface a failure to the dispatcher.
"""
from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

DEFAULT_OSRM_BASE_URL = "https://router.project-osrm.org"
DEFAULT_OSRM_TIMEOUT_SECONDS = 8.0


class OsrmError(RuntimeError):
    """Raised when OSRM cannot produce a valid road route."""


@dataclass(frozen=True)
class RoadRoute:
    distance_m: float
    duration_s: float
    # GeoJSON LineString order converted to [lat, lon] for Leaflet.
    geometry: list[list[float]]


def road_routing_backend() -> str:
    """Return ``local`` (default offline graph) or ``osrm`` (external server)."""
    configured = (os.getenv("ROAD_ROUTING_BACKEND") or "").strip().lower()
    if configured in {"local", "offline"}:
        return "local"
    if configured in {"osrm", "external"}:
        return "osrm"
    # Preserve explicit OSRM endpoint configuration as an opt-in override.
    if (os.getenv("OSRM_BASE_URL") or "").strip():
        return "osrm"
    return "local"


def osrm_base_url() -> str:
    return (os.getenv("OSRM_BASE_URL") or DEFAULT_OSRM_BASE_URL).strip().rstrip("/")


def osrm_timeout_seconds() -> float:
    raw = os.getenv("OSRM_TIMEOUT_SECONDS", str(DEFAULT_OSRM_TIMEOUT_SECONDS))
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_OSRM_TIMEOUT_SECONDS
    return value if math.isfinite(value) and value > 0 else DEFAULT_OSRM_TIMEOUT_SECONDS


def _get_json(url: str, timeout: float) -> Any:
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "net0-portal/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise OsrmError(f"Routing service returned HTTP {status}.")
            body = response.read().decode("utf-8")
    except OsrmError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise OsrmError("Routing service is unreachable.") from exc
    try:
        return json.loads(body)
    except (TypeError, ValueError) as exc:
        raise OsrmError("Routing service returned invalid JSON.") from exc


def _finite_non_negative(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OsrmError(f"Routing service returned an invalid {field}.")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise OsrmError(f"Routing service returned an invalid {field}.")
    return number


def _valid_coordinate(value: Any, limit: float) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    number = float(value)
    return math.isfinite(number) and abs(number) <= limit


def parse_osrm_route(payload: Any) -> RoadRoute:
    if not isinstance(payload, dict) or payload.get("code") != "Ok":
        raise OsrmError("Routing service could not find a road route.")
    routes = payload.get("routes")
    if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
        raise OsrmError("Routing service returned no road route.")

    route = routes[0]
    distance_m = _finite_non_negative(route.get("distance"), "distance")
    duration_s = _finite_non_negative(route.get("duration"), "duration")

    geometry = route.get("geometry")
    if not isinstance(geometry, dict) or geometry.get("type") != "LineString":
        raise OsrmError("Routing service returned no route geometry.")
    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, list) or len(coordinates) < 2:
        raise OsrmError("Routing service returned an incomplete route geometry.")

    points: list[list[float]] = []
    for pair in coordinates:
        if not isinstance(pair, (list, tuple)) or len(pair) < 2:
            raise OsrmError("Routing service returned an invalid route coordinate.")
        lon, lat = pair[0], pair[1]
        if not _valid_coordinate(lat, 90) or not _valid_coordinate(lon, 180):
            raise OsrmError("Routing service returned an invalid route coordinate.")
        points.append([float(lat), float(lon)])

    return RoadRoute(distance_m=distance_m, duration_s=duration_s, geometry=points)


def get_road_route(
    origin_lat: float,
    origin_lon: float,
    destination_lat: float,
    destination_lon: float,
) -> RoadRoute:
    """Fetch a driving route between two GPS points from the configured OSRM server."""
    values = (origin_lat, origin_lon, destination_lat, destination_lon)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
        raise OsrmError("Invalid coordinates for road routing.")
    if not all(math.isfinite(float(value)) for value in values):
        raise OsrmError("Invalid coordinates for road routing.")
    if abs(float(origin_lat)) > 90 or abs(float(destination_lat)) > 90:
        raise OsrmError("Invalid coordinates for road routing.")
    if abs(float(origin_lon)) > 180 or abs(float(destination_lon)) > 180:
        raise OsrmError("Invalid coordinates for road routing.")

    if road_routing_backend() == "local":
        from services import local_routing

        try:
            local_route = local_routing.get_local_road_route(
                float(origin_lat),
                float(origin_lon),
                float(destination_lat),
                float(destination_lon),
            )
        except local_routing.LocalRoutingError as exc:
            raise OsrmError(str(exc)) from exc
        except Exception as exc:  # never crash assignment on a graph read problem
            raise OsrmError("Local road routing is unavailable.") from exc
        return RoadRoute(
            distance_m=local_route.distance_m,
            duration_s=local_route.duration_s,
            geometry=local_route.geometry,
        )

    # OSRM expects lon,lat;lon,lat in the path.
    coordinates = (
        f"{float(origin_lon):.6f},{float(origin_lat):.6f};"
        f"{float(destination_lon):.6f},{float(destination_lat):.6f}"
    )
    url = (
        f"{osrm_base_url()}/route/v1/driving/{coordinates}"
        "?overview=full&geometries=geojson&alternatives=false&steps=false"
    )
    return parse_osrm_route(_get_json(url, osrm_timeout_seconds()))
