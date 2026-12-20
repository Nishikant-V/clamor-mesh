"""Offline road routing over the bundled Bengaluru PMTiles road graph.

The graph is generated at development time from the local
``public/maps/bengaluru.pmtiles`` archive (roads layer) by
``responder-portal/scripts/build-bengaluru-road-graph.mjs``. Runtime routing
reads the bundled JSON only: no OSRM, DNS, or external HTTP request is needed.

Public entry point: :func:`get_local_road_route`, which returns a route
compatible with ``services.osrm.RoadRoute`` when wrapped by ``services.osrm``.
"""
from __future__ import annotations

import heapq
import json
import logging
import math
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

GRAPH_FORMAT = "net0-road-graph-v1"
DEFAULT_GRAPH_PATH = Path(__file__).resolve().parent.parent / "data" / "bengaluru_roads.graph.json"
DEFAULT_MAX_SNAP_METERS = 1500.0
# Mirrors the portal's urban response speed (25 mph) used for dispatch ETAs.
RESPONSE_SPEED_MPS = (25 * 1609.344) / 3600
LAT_METERS = 111_000.0
GRID_CELL_DEGREES = 0.01
BOUNDS_MARGIN_DEGREES = 0.05


class LocalRoutingError(RuntimeError):
    """Raised when the bundled local road graph cannot produce a route."""


@dataclass(frozen=True)
class LocalRoadRoute:
    distance_m: float
    duration_s: float
    geometry: list[list[float]]


def graph_path() -> Path:
    configured = (os.getenv("LOCAL_ROAD_GRAPH_PATH") or "").strip()
    return Path(configured) if configured else DEFAULT_GRAPH_PATH


def max_snap_meters() -> float:
    raw = (os.getenv("LOCAL_ROAD_MAX_SNAP_METERS") or "").strip()
    if not raw:
        return DEFAULT_MAX_SNAP_METERS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_MAX_SNAP_METERS
    return value if math.isfinite(value) and value > 0 else DEFAULT_MAX_SNAP_METERS


def _meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lon_scale = LAT_METERS * math.cos(math.radians((lat1 + lat2) / 2.0))
    return math.hypot((lat2 - lat1) * LAT_METERS, (lon2 - lon1) * lon_scale)


class RoadGraph:
    def __init__(self, payload: dict[str, Any], *, source_path: Path | None = None):
        if not isinstance(payload, dict) or payload.get("format") != GRAPH_FORMAT:
            raise LocalRoutingError("Local road graph has an unsupported format.")
        scale = payload.get("coordinate_scale")
        raw_nodes = payload.get("nodes")
        raw_edges = payload.get("edges")
        if (
            isinstance(scale, bool)
            or not isinstance(scale, (int, float))
            or not math.isfinite(float(scale))
            or float(scale) <= 0
        ):
            raise LocalRoutingError("Local road graph has an invalid coordinate scale.")
        if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
            raise LocalRoutingError("Local road graph is incomplete.")
        if len(raw_nodes) < 4 or len(raw_nodes) % 2 != 0:
            raise LocalRoutingError("Local road graph has no nodes.")
        if len(raw_edges) % 2 != 0:
            raise LocalRoutingError("Local road graph edges are malformed.")

        self.source_path = source_path
        self.source_sha256 = payload.get("source_sha256")
        node_count = len(raw_nodes) // 2
        coords: list[tuple[float, float]] = []
        for index in range(node_count):
            lat = float(raw_nodes[index * 2]) / float(scale)
            lon = float(raw_nodes[index * 2 + 1]) / float(scale)
            if not (math.isfinite(lat) and math.isfinite(lon)):
                raise LocalRoutingError("Local road graph contains invalid node coordinates.")
            coords.append((lat, lon))
        self.coords = coords

        adjacency: list[list[tuple[int, float]]] = [[] for _ in range(node_count)]
        parent = list(range(node_count))
        component_size = [1] * node_count

        def find(node: int) -> int:
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        for index in range(0, len(raw_edges), 2):
            raw_from = raw_edges[index]
            raw_to = raw_edges[index + 1]
            if (
                isinstance(raw_from, bool)
                or isinstance(raw_to, bool)
                or not isinstance(raw_from, int)
                or not isinstance(raw_to, int)
            ):
                raise LocalRoutingError("Local road graph contains an invalid edge index.")
            if not (0 <= raw_from < node_count and 0 <= raw_to < node_count):
                raise LocalRoutingError("Local road graph contains an out-of-range edge.")
            if raw_from == raw_to:
                continue
            a = coords[raw_from]
            b = coords[raw_to]
            adjacency[raw_from].append((raw_to, _meters(a[0], a[1], b[0], b[1])))
            root_a = find(raw_from)
            root_b = find(raw_to)
            if root_a != root_b:
                if component_size[root_a] < component_size[root_b]:
                    root_a, root_b = root_b, root_a
                parent[root_b] = root_a
                component_size[root_a] += component_size[root_b]
        self.adjacency = adjacency

        # Snap/route over the main road network first so tiny disconnected
        # fragments (service loops, stray stubs) cannot trap nearby points.
        roots = [find(index) for index in range(node_count)]
        sizes = [0] * node_count
        for root in roots:
            sizes[root] += 1
        main_root = max(range(node_count), key=lambda index: sizes[index])
        self.main_component = bytearray(
            1 if root == main_root else 0 for root in roots
        )

        bounds = payload.get("bounds")
        if isinstance(bounds, dict):
            try:
                self.min_lat = float(bounds["min_lat"])
                self.max_lat = float(bounds["max_lat"])
                self.min_lon = float(bounds["min_lon"])
                self.max_lon = float(bounds["max_lon"])
            except (KeyError, TypeError, ValueError) as exc:
                raise LocalRoutingError("Local road graph bounds are invalid.") from exc
        else:
            lats = [point[0] for point in coords]
            lons = [point[1] for point in coords]
            self.min_lat, self.max_lat = min(lats), max(lats)
            self.min_lon, self.max_lon = min(lons), max(lons)

        grid: dict[tuple[int, int], list[int]] = {}
        for index, (lat, lon) in enumerate(coords):
            key = (
                math.floor(lat / GRID_CELL_DEGREES),
                math.floor(lon / GRID_CELL_DEGREES),
            )
            grid.setdefault(key, []).append(index)
        self.grid = grid

    def _in_bounds(self, lat: float, lon: float) -> bool:
        margin = BOUNDS_MARGIN_DEGREES
        return (
            self.min_lat - margin <= lat <= self.max_lat + margin
            and self.min_lon - margin <= lon <= self.max_lon + margin
        )

    def _nearest_nodes(
        self,
        lat: float,
        lon: float,
        *,
        limit: int = 8,
        require_main: bool = True,
    ) -> list[tuple[float, int]]:
        center_x = math.floor(lat / GRID_CELL_DEGREES)
        center_y = math.floor(lon / GRID_CELL_DEGREES)
        nearest: list[tuple[float, int]] = []
        worst = math.inf
        for ring in range(0, 201):
            if ring > 0 and len(nearest) >= limit:
                lower_bound = (ring - 1) * GRID_CELL_DEGREES * LAT_METERS * 0.95
                if lower_bound > worst:
                    break
            for dx in range(-ring, ring + 1):
                for dy in range(-ring, ring + 1):
                    if max(abs(dx), abs(dy)) != ring:
                        continue
                    bucket = self.grid.get((center_x + dx, center_y + dy))
                    if not bucket:
                        continue
                    for index in bucket:
                        if require_main and not self.main_component[index]:
                            continue
                        node_lat, node_lon = self.coords[index]
                        current = _meters(lat, lon, node_lat, node_lon)
                        if len(nearest) < limit:
                            nearest.append((current, index))
                            nearest.sort()
                            worst = nearest[-1][0]
                        elif current < worst:
                            nearest[-1] = (current, index)
                            nearest.sort()
                            worst = nearest[-1][0]
        return nearest

    def _dijkstra(
        self, start_node: int, target_node: int
    ) -> tuple[float, list[int]] | None:
        distances: dict[int, float] = {start_node: 0.0}
        previous: dict[int, int] = {}
        queue: list[tuple[float, int]] = [(0.0, start_node)]
        while queue:
            current_cost, current = heapq.heappop(queue)
            if current_cost != distances.get(current):
                continue
            if current == target_node:
                path_indices = [target_node]
                cursor = target_node
                while cursor != start_node:
                    cursor = previous[cursor]
                    path_indices.append(cursor)
                path_indices.reverse()
                return current_cost, path_indices
            for neighbor, edge_cost in self.adjacency[current]:
                next_cost = current_cost + edge_cost
                if next_cost < distances.get(neighbor, math.inf):
                    distances[neighbor] = next_cost
                    previous[neighbor] = current
                    heapq.heappush(queue, (next_cost, neighbor))
        return None

    def route(
        self,
        origin_lat: float,
        origin_lon: float,
        dest_lat: float,
        dest_lon: float,
    ) -> LocalRoadRoute:
        values = (origin_lat, origin_lon, dest_lat, dest_lon)
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
            raise LocalRoutingError("Invalid coordinates for local road routing.")
        origin_lat_f, origin_lon_f, dest_lat_f, dest_lon_f = (float(value) for value in values)
        if not all(math.isfinite(value) for value in (origin_lat_f, origin_lon_f, dest_lat_f, dest_lon_f)):
            raise LocalRoutingError("Invalid coordinates for local road routing.")
        if abs(origin_lat_f) > 90 or abs(dest_lat_f) > 90:
            raise LocalRoutingError("Invalid coordinates for local road routing.")
        if abs(origin_lon_f) > 180 or abs(dest_lon_f) > 180:
            raise LocalRoutingError("Invalid coordinates for local road routing.")
        if not (self._in_bounds(origin_lat_f, origin_lon_f) and self._in_bounds(dest_lat_f, dest_lon_f)):
            raise LocalRoutingError("These coordinates are outside the bundled Bengaluru road graph.")

        limit = max_snap_meters()
        origin_candidates = [
            (distance, index)
            for distance, index in self._nearest_nodes(origin_lat_f, origin_lon_f)
            if distance <= limit
        ]
        dest_candidates = [
            (distance, index)
            for distance, index in self._nearest_nodes(dest_lat_f, dest_lon_f)
            if distance <= limit
        ]
        if not origin_candidates or not dest_candidates:
            # Outlying points may only have small-component roads nearby.
            origin_candidates = origin_candidates or [
                (distance, index)
                for distance, index in self._nearest_nodes(
                    origin_lat_f, origin_lon_f, require_main=False
                )
                if distance <= limit
            ]
            dest_candidates = dest_candidates or [
                (distance, index)
                for distance, index in self._nearest_nodes(
                    dest_lat_f, dest_lon_f, require_main=False
                )
                if distance <= limit
            ]
        if not origin_candidates or not dest_candidates:
            raise LocalRoutingError("No local road is within snapping distance of these coordinates.")

        pairs = sorted(
            (
                start_gap + target_gap,
                start_node,
                target_node,
                start_gap,
                target_gap,
            )
            for start_gap, start_node in origin_candidates
            for target_gap, target_node in dest_candidates
        )

        chosen: tuple[int, int, float, float, float, list[int]] | None = None
        for _, start_node, target_node, start_gap, target_gap in pairs:
            if start_node == target_node:
                chosen = (start_node, target_node, start_gap, target_gap, 0.0, [start_node])
                break
            found = self._dijkstra(start_node, target_node)
            if found is not None:
                road_distance, path_indices = found
                chosen = (
                    start_node,
                    target_node,
                    start_gap,
                    target_gap,
                    road_distance,
                    path_indices,
                )
                break
        if chosen is None:
            raise LocalRoutingError("No connected local road route was found between these coordinates.")

        start_node, target_node, start_gap, target_gap, road_distance, path_indices = chosen
        start_point = self.coords[start_node]
        target_point = self.coords[target_node]
        total_distance = start_gap + target_gap + road_distance

        geometry: list[list[float]] = [[origin_lat_f, origin_lon_f]]
        for index in path_indices:
            lat, lon = self.coords[index]
            last = geometry[-1]
            if _meters(last[0], last[1], lat, lon) >= 0.5:
                if not (
                    lat == origin_lat_f
                    and lon == origin_lon_f
                    and len(geometry) == 1
                ):
                    geometry.append([lat, lon])
        last = geometry[-1]
        if _meters(last[0], last[1], dest_lat_f, dest_lon_f) >= 0.5:
            geometry.append([dest_lat_f, dest_lon_f])
        elif len(geometry) == 1:
            geometry.append([dest_lat_f, dest_lon_f])
        # Guarantee a valid LineString even when origin and destination share a snap node.
        if len(geometry) < 2:
            geometry = [[origin_lat_f, origin_lon_f], [dest_lat_f, dest_lon_f]]
        if start_point == target_point and total_distance < 0.5:
            # Same snapped node: still report the direct stub length between exact points.
            total_distance = max(
                total_distance,
                _meters(origin_lat_f, origin_lon_f, dest_lat_f, dest_lon_f),
            )
        duration_s = total_distance / RESPONSE_SPEED_MPS
        return LocalRoadRoute(
            distance_m=float(total_distance),
            duration_s=float(duration_s),
            geometry=geometry,
        )


_graph_lock = threading.Lock()
_graph_cache: dict[str, RoadGraph] = {}


def load_graph(path: Path | None = None, *, force: bool = False) -> RoadGraph:
    resolved = (path or graph_path()).resolve()
    key = str(resolved)
    with _graph_lock:
        if not force and key in _graph_cache:
            return _graph_cache[key]
        try:
            raw = resolved.read_text(encoding="utf-8")
        except OSError as exc:
            raise LocalRoutingError("Local road graph file is unavailable.") from exc
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise LocalRoutingError("Local road graph file is not valid JSON.") from exc
        graph = RoadGraph(payload, source_path=resolved)
        _graph_cache[key] = graph
        logger.info(
            "Loaded local road graph nodes=%s source=%s",
            len(graph.coords),
            resolved,
        )
        return graph


def clear_graph_cache() -> None:
    with _graph_lock:
        _graph_cache.clear()


def get_local_road_route(
    origin_lat: float,
    origin_lon: float,
    destination_lat: float,
    destination_lon: float,
) -> LocalRoadRoute:
    graph = load_graph()
    return graph.route(origin_lat, origin_lon, destination_lat, destination_lon)
