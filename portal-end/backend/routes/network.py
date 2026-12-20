import os

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from auth import Principal, require_operator
from database import get_db, utcnow
from models.network_event import NetworkEvent
from models.node import Node
from network_monitor import (
    build_topology,
    latest_gateway_event,
    serialize_event,
    serialize_gateway_event,
    serialize_node,
)
from packets import esp_manager
from packets.packet_handler import get_packet_stats
from packets.serial_schema import GATEWAY_ID

router = APIRouter(prefix="/api/network", tags=["network"])


@router.get("/nodes")
def list_network_nodes(
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    """Node monitoring telemetry from the existing Node rows."""
    nodes = db.query(Node).order_by(Node.node_id).all()
    return [serialize_node(node) for node in nodes]


@router.get("/topology")
def get_network_topology(
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    """Live topology built from node rows and their reported neighbours."""
    return build_topology(db)


@router.get("/stats")
def get_network_stats(
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    nodes = db.query(Node).order_by(Node.node_id).all()
    topology = build_topology(db)
    total = len(nodes)
    online = sum(1 for node in nodes if node.status == "online")
    last_gateway_event = latest_gateway_event(db)

    return {
        "nodes_total": total,
        "nodes_online": online,
        "nodes_offline": total - online,
        "observed_connections": len(topology["links"]),
        "gateway": {
            "gateway_id": GATEWAY_ID,
            "ble_connected": esp_manager.is_ble_connected(),
            "ble_enabled": os.getenv("ENABLE_BLE", "0") == "1",
            "last_event": serialize_gateway_event(last_gateway_event),
        },
        "packets": get_packet_stats(),
        "generated_at": utcnow(),
    }


@router.get("/events")
def list_network_events(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    event_type: str | None = Query(None),
    _principal: Principal = Depends(require_operator),
    db: Session = Depends(get_db),
):
    """Persistent network event history, newest first."""
    query = db.query(NetworkEvent)
    if event_type:
        query = query.filter(NetworkEvent.event_type == event_type)
    total = query.count()
    events = (
        query.order_by(NetworkEvent.created_at.desc(), NetworkEvent.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "events": [serialize_event(event) for event in events],
        "total": total,
        "limit": limit,
        "offset": offset,
    }
