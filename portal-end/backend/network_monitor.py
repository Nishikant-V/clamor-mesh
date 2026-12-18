"""Network intelligence helpers: RSSI quality, topology, and gateway BLE events.

All values exposed here come from existing telemetry (Node rows written by
heartbeats and esp_manager's live BLE connection state). Nothing is inferred
or fabricated when a field is missing.
"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from database import SessionLocal, utcnow
from models.network_event import NetworkEvent
from models.node import Node
from packets.serial_schema import GATEWAY_ID, MAX_NEIGHBORS

logger = logging.getLogger(__name__)

# -- RSSI classification (dBm) --
RSSI_EXCELLENT_MIN = -50
RSSI_GOOD_MIN = -60
RSSI_FAIR_MIN = -70

ROLE_LABELS = {
    1: "Relay",
    2: "Access",
    3: "Gateway",
}

GATEWAY_CONNECTED_EVENT = "gateway_ble_connected"
GATEWAY_DISCONNECTED_EVENT = "gateway_ble_disconnected"


def normalize_rssi(value: object) -> int | None:
    """Return a usable RSSI value in dBm, or None when it is missing/invalid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    rssi = int(value)
    # 0 dBm is not a meaningful ESP-NOW RSSI reading; treat it as unavailable.
    if rssi >= 0 or rssi < -128:
        return None
    return rssi


def rssi_quality(value: object) -> str:
    """Classify RSSI into excellent/good/fair/weak/unavailable."""
    rssi = normalize_rssi(value)
    if rssi is None:
        return "unavailable"
    if rssi >= RSSI_EXCELLENT_MIN:
        return "excellent"
    if rssi >= RSSI_GOOD_MIN:
        return "good"
    if rssi >= RSSI_FAIR_MIN:
        return "fair"
    return "weak"


def role_label(role: int | None) -> str:
    if role is None:
        return "Unknown"
    return ROLE_LABELS.get(int(role), f"Role {role}")


def serialize_neighbors(raw_neighbors: object) -> list[dict]:
    """Normalize stored neighbor telemetry, preserving missing RSSI as None."""
    if not isinstance(raw_neighbors, list):
        return []
    result: list[dict] = []
    for entry in raw_neighbors[:MAX_NEIGHBORS]:
        if isinstance(entry, dict):
            neighbor_id = entry.get("id")
            raw_rssi = entry.get("rssi")
        else:
            neighbor_id = getattr(entry, "id", None)
            raw_rssi = getattr(entry, "rssi", None)
        if isinstance(neighbor_id, bool) or not isinstance(neighbor_id, int):
            continue
        if neighbor_id < 1 or neighbor_id > 254:
            continue
        rssi = normalize_rssi(raw_rssi)
        result.append(
            {
                "id": neighbor_id,
                "rssi": rssi,
                "quality": rssi_quality(rssi),
            }
        )
    return result


def serialize_node(node: Node) -> dict:
    return {
        "node_id": node.node_id,
        "role": node.role,
        "role_label": role_label(node.role),
        "status": node.status,
        "online": node.status == "online",
        "last_seen": node.last_seen,
        "uptime_s": node.uptime_s,
        "clients": node.clients,
        "path": node.path,
        "tx": node.tx,
        "rx": node.rx,
        "battery": node.battery,
        "neighbors": serialize_neighbors(node.neighbors),
        "observed_only": False,
    }


def _observed_only_node(node_id: int) -> dict:
    return {
        "node_id": node_id,
        "role": None,
        "role_label": "Unknown",
        "status": "unknown",
        "online": False,
        "last_seen": None,
        "uptime_s": None,
        "clients": None,
        "path": None,
        "tx": None,
        "rx": None,
        "battery": None,
        "neighbors": [],
        "observed_only": True,
    }


def build_topology(db: Session) -> dict:
    """Build a topology from actual node rows and their reported neighbours."""
    nodes = db.query(Node).order_by(Node.node_id).all()
    node_rows = [serialize_node(node) for node in nodes]
    known_ids = {node.node_id for node in nodes}

    # pair key -> {"observations": [...], "rssi": best_rssi}
    pairs: dict[tuple[int, int], dict] = {}
    observed_ids: set[int] = set()

    for node in nodes:
        neighbors = serialize_neighbors(node.neighbors)
        for neighbor in neighbors:
            neighbor_id = neighbor["id"]
            if neighbor_id == node.node_id:
                continue
            observed_ids.add(neighbor_id)
            source, target = sorted((node.node_id, neighbor_id))
            pair = pairs.setdefault(
                (source, target),
                {"observations": [], "rssi": None},
            )
            pair["observations"].append(
                {
                    "from": node.node_id,
                    "to": neighbor_id,
                    "rssi": neighbor["rssi"],
                    "quality": neighbor["quality"],
                }
            )
            rssi = neighbor["rssi"]
            if rssi is not None and (pair["rssi"] is None or rssi > pair["rssi"]):
                pair["rssi"] = rssi

    for observed_id in sorted(observed_ids - known_ids):
        node_rows.append(_observed_only_node(observed_id))

    node_rows.sort(key=lambda item: (item["observed_only"], item["node_id"]))

    links = []
    for (source, target), data in sorted(pairs.items()):
        best_rssi = data["rssi"]
        links.append(
            {
                "source": source,
                "target": target,
                "rssi": best_rssi,
                "quality": rssi_quality(best_rssi),
                "observations": data["observations"],
            }
        )

    return {
        "nodes": node_rows,
        "links": links,
        "generated_at": utcnow(),
    }


def record_network_event(
    db: Session,
    event_type: str,
    entity_type: str,
    message: str,
    *,
    node_id: int | None = None,
    details: dict | None = None,
) -> NetworkEvent:
    """Stage a network event on the caller's session (committed by caller)."""
    event = NetworkEvent(
        event_type=event_type,
        entity_type=entity_type,
        node_id=node_id,
        message=message,
        details=details,
        created_at=utcnow(),
    )
    db.add(event)
    return event


def latest_gateway_event(db: Session) -> NetworkEvent | None:
    return (
        db.query(NetworkEvent)
        .filter(NetworkEvent.entity_type == "gateway")
        .order_by(NetworkEvent.id.desc())
        .first()
    )


def record_gateway_ble_state(connected: bool) -> bool:
    """Persist a gateway BLE connect/disconnect transition once.

    Returns True when a new event was written. Repeated calls with the same
    state are ignored so event history has no duplicates.
    """
    event_type = GATEWAY_CONNECTED_EVENT if connected else GATEWAY_DISCONNECTED_EVENT
    message = "Gateway BLE connected" if connected else "Gateway BLE disconnected"

    db = SessionLocal()
    try:
        last = latest_gateway_event(db)
        if last is not None and last.event_type == event_type:
            return False
        record_network_event(
            db,
            event_type,
            "gateway",
            message,
            node_id=None,
            details={"gateway_id": GATEWAY_ID, "ble_connected": connected},
        )
        db.commit()
        return True
    except Exception:
        db.rollback()
        logger.exception("Failed to record gateway BLE state event")
        return False
    finally:
        db.close()


def reconcile_gateway_ble_state_on_startup() -> bool:
    """Close a stale 'connected' history entry left by a previous process."""
    db = SessionLocal()
    try:
        last = latest_gateway_event(db)
        if last is None or last.event_type != GATEWAY_CONNECTED_EVENT:
            return False
        record_network_event(
            db,
            GATEWAY_DISCONNECTED_EVENT,
            "gateway",
            "Gateway BLE disconnected",
            node_id=None,
            details={"gateway_id": GATEWAY_ID, "ble_connected": False, "reason": "backend_startup"},
        )
        db.commit()
        return True
    except Exception:
        db.rollback()
        logger.exception("Failed to reconcile gateway BLE state on startup")
        return False
    finally:
        db.close()


def serialize_event(event: NetworkEvent) -> dict:
    return {
        "id": event.id,
        "event_type": event.event_type,
        "entity_type": event.entity_type,
        "node_id": event.node_id,
        "message": event.message,
        "details": event.details,
        "created_at": event.created_at,
    }


def serialize_gateway_event(event: NetworkEvent | None) -> dict | None:
    if event is None:
        return None
    return serialize_event(event)
