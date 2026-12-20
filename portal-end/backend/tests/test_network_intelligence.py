"""Network intelligence tests: monitoring, topology/RSSI, events, and BLE status."""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="net0-network-tests-"))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{(_TMP / 'test.db').as_posix()}")
os.environ.setdefault("AUDIO_STORAGE_DIR", str(_TMP / "audio"))
os.environ.setdefault("ENABLE_BLE", "0")
os.environ.setdefault("SEED_DEMO_DATA", "0")
os.environ.setdefault("DEBUG", "0")

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from database import Base, SessionLocal, engine, utcnow  # noqa: E402
from models import NetworkEvent, Node  # noqa: E402
from network_monitor import (  # noqa: E402
    reconcile_gateway_ble_state_on_startup,
    record_gateway_ble_state,
    rssi_quality,
)
from packets import esp_manager, packet_handler  # noqa: E402
from packets.serial_schema import Heartbeat, Neighbor, Role  # noqa: E402

main.ENABLE_BLE = False


@pytest.fixture(autouse=True)
def isolated_network_env():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    packet_handler._packet_log.clear()
    yield
    packet_handler._packet_log.clear()


@pytest.fixture
def client():
    return TestClient(main.app, headers={"Authorization": f"Bearer {os.environ['CLAMOR_ADMIN_TOKEN']}"})


def _heartbeat(
    node: int = 1,
    *,
    neighbors: list[Neighbor] | None = None,
    role: Role = Role.ACCESS,
    clients: int = 2,
    uptime_s: int = 120,
    tx: int = 10,
    rx: int = 5,
    battery: int | None = 80,
) -> Heartbeat:
    return Heartbeat(
        type="heartbeat",
        node=node,
        role=role,
        clients=clients,
        path=[node],
        uptime_s=uptime_s,
        tx=tx,
        rx=rx,
        battery=battery,
        neighbors=neighbors or [],
    )


def test_rssi_quality_classification():
    assert rssi_quality(None) == "unavailable"
    assert rssi_quality("bad") == "unavailable"
    assert rssi_quality(0) == "unavailable"
    assert rssi_quality(-50) == "excellent"
    assert rssi_quality(-51) == "good"
    assert rssi_quality(-60) == "good"
    assert rssi_quality(-61) == "fair"
    assert rssi_quality(-70) == "fair"
    assert rssi_quality(-71) == "weak"
    assert rssi_quality(-95) == "weak"


def test_heartbeat_updates_monitoring_topology_and_stats(client, monkeypatch):
    monkeypatch.setattr(esp_manager, "is_ble_connected", lambda: False)

    packet_handler.handle_uplink(
        _heartbeat(
            1,
            neighbors=[
                Neighbor(id=2, rssi=-48),
                Neighbor(id=3, rssi=-72),
            ],
            role=Role.RELAY,
            clients=3,
            uptime_s=456,
            tx=77,
            rx=42,
            battery=91,
        )
    )

    nodes = client.get("/api/network/nodes").json()
    assert len(nodes) == 1
    node = nodes[0]
    assert node["node_id"] == 1
    assert node["role"] == int(Role.RELAY)
    assert node["role_label"] == "Relay"
    assert node["status"] == "online"
    assert node["online"] is True
    assert node["clients"] == 3
    assert node["uptime_s"] == 456
    assert node["tx"] == 77
    assert node["rx"] == 42
    assert node["battery"] == 91
    assert node["last_seen"] is not None
    assert node["observed_only"] is False
    assert node["neighbors"] == [
        {"id": 2, "rssi": -48, "quality": "excellent"},
        {"id": 3, "rssi": -72, "quality": "weak"},
    ]

    topology = client.get("/api/network/topology").json()
    by_id = {item["node_id"]: item for item in topology["nodes"]}
    assert set(by_id) == {1, 2, 3}
    assert by_id[1]["observed_only"] is False
    # Neighbour IDs observed in telemetry without their own heartbeat are
    # surfaced as observed-only, with no fabricated telemetry.
    assert by_id[2]["observed_only"] is True
    assert by_id[2]["status"] == "unknown"
    assert by_id[2]["battery"] is None
    assert by_id[2]["last_seen"] is None

    links = {(link["source"], link["target"]): link for link in topology["links"]}
    assert set(links) == {(1, 2), (1, 3)}
    assert links[(1, 2)]["rssi"] == -48
    assert links[(1, 2)]["quality"] == "excellent"
    assert links[(1, 2)]["observations"] == [
        {"from": 1, "to": 2, "rssi": -48, "quality": "excellent"}
    ]
    assert links[(1, 3)]["quality"] == "weak"

    stats = client.get("/api/network/stats").json()
    assert stats["nodes_total"] == 1
    assert stats["nodes_online"] == 1
    assert stats["nodes_offline"] == 0
    assert stats["observed_connections"] == 2
    assert stats["gateway"]["gateway_id"] == 0
    assert stats["gateway"]["ble_connected"] is False
    assert stats["gateway"]["ble_enabled"] is False
    assert stats["packets"]["recent_total"] == 1
    assert stats["packets"]["uplink"] == 1
    assert stats["packets"]["by_type"] == {"heartbeat": 1}


def test_node_online_offline_reconnect_events_are_deduplicated(client):
    packet_handler.handle_uplink(_heartbeat(1))
    packet_handler.handle_uplink(_heartbeat(1))

    with SessionLocal() as db:
        events = db.query(NetworkEvent).order_by(NetworkEvent.id).all()
        assert [event.event_type for event in events] == ["node_online"]
        assert events[0].node_id == 1
        assert events[0].entity_type == "node"

    # Make the node stale and run the same sweep the background task uses.
    with SessionLocal() as db:
        node = db.get(Node, 1)
        node.last_seen = utcnow() - timedelta(seconds=packet_handler.HEARTBEAT_TIMEOUT_S + 5)
        db.commit()

    assert packet_handler.mark_stale_nodes_offline() == 1
    assert packet_handler.mark_stale_nodes_offline() == 0
    with SessionLocal() as db:
        assert db.get(Node, 1).status == "offline"
        types = [e.event_type for e in db.query(NetworkEvent).order_by(NetworkEvent.id).all()]
        assert types == ["node_online", "node_offline"]

    # Heartbeat after offline is a reconnection, recorded once.
    packet_handler.handle_uplink(_heartbeat(1, uptime_s=10))
    packet_handler.handle_uplink(_heartbeat(1, uptime_s=20))
    with SessionLocal() as db:
        assert db.get(Node, 1).status == "online"
        types = [e.event_type for e in db.query(NetworkEvent).order_by(NetworkEvent.id).all()]
        assert types == ["node_online", "node_offline", "node_reconnected"]

    history = client.get("/api/network/events?limit=2").json()
    assert history["total"] == 3
    assert history["limit"] == 2
    assert history["offset"] == 0
    assert [event["event_type"] for event in history["events"]] == [
        "node_reconnected",
        "node_offline",
    ]
    assert history["events"][0]["node_id"] == 1

    older = client.get("/api/network/events?limit=2&offset=2").json()
    assert [event["event_type"] for event in older["events"]] == ["node_online"]

    filtered = client.get("/api/network/events?event_type=node_offline").json()
    assert filtered["total"] == 1
    assert filtered["events"][0]["event_type"] == "node_offline"
    assert filtered["events"][0]["details"]["reason"] == "heartbeat_timeout"


def test_topology_merges_reciprocal_links_and_marks_missing_rssi(client):
    packet_handler.handle_uplink(
        _heartbeat(
            1,
            neighbors=[
                Neighbor(id=2, rssi=-60),
                Neighbor(id=1, rssi=-30),  # self link must be ignored
            ],
        )
    )
    packet_handler.handle_uplink(
        _heartbeat(
            2,
            neighbors=[
                Neighbor(id=1, rssi=-55),
                Neighbor(id=3, rssi=-65),
            ],
        )
    )

    topology = client.get("/api/network/topology").json()
    links = {(link["source"], link["target"]): link for link in topology["links"]}
    assert set(links) == {(1, 2), (2, 3)}

    merged = links[(1, 2)]
    assert merged["rssi"] == -55
    assert merged["quality"] == "good"
    assert len(merged["observations"]) == 2
    assert {obs["from"] for obs in merged["observations"]} == {1, 2}

    assert links[(2, 3)]["rssi"] == -65
    assert links[(2, 3)]["quality"] == "fair"

    # Remove reciprocal readings and leave one neighbour without RSSI data.
    response = client.patch("/api/nodes/1", json={"neighbors": []})
    assert response.status_code == 200
    with SessionLocal() as db:
        node2 = db.get(Node, 2)
        node2.neighbors = [{"id": 1}]
        db.commit()

    topology = client.get("/api/network/topology").json()
    assert len(topology["links"]) == 1
    link = topology["links"][0]
    assert (link["source"], link["target"]) == (1, 2)
    assert link["rssi"] is None
    assert link["quality"] == "unavailable"
    assert link["observations"][0]["rssi"] is None

    node2 = next(item for item in topology["nodes"] if item["node_id"] == 2)
    assert node2["neighbors"] == [{"id": 1, "rssi": None, "quality": "unavailable"}]


def test_gateway_ble_transitions_persist_once_and_reconcile_on_startup(client, monkeypatch):
    assert record_gateway_ble_state(True) is True
    assert record_gateway_ble_state(True) is False
    assert record_gateway_ble_state(False) is True
    assert record_gateway_ble_state(False) is False

    events = client.get("/api/network/events?event_type=gateway_ble_connected").json()
    assert events["total"] == 1
    assert events["events"][0]["entity_type"] == "gateway"
    assert events["events"][0]["node_id"] is None

    all_events = client.get("/api/network/events").json()
    assert [e["event_type"] for e in all_events["events"]] == [
        "gateway_ble_disconnected",
        "gateway_ble_connected",
    ]

    # Startup reconciliation closes a persisted "connected" state left behind
    # by a previous backend process, but is a no-op after a disconnect.
    assert record_gateway_ble_state(True) is True
    assert reconcile_gateway_ble_state_on_startup() is True
    assert reconcile_gateway_ble_state_on_startup() is False

    all_events = client.get("/api/network/events").json()
    latest = all_events["events"][0]
    assert latest["event_type"] == "gateway_ble_disconnected"
    assert latest["details"]["reason"] == "backend_startup"
    assert all_events["total"] == 4

    monkeypatch.setattr(esp_manager, "is_ble_connected", lambda: True)
    stats = client.get("/api/network/stats").json()
    assert stats["gateway"]["ble_connected"] is True
    assert stats["gateway"]["last_event"]["event_type"] == "gateway_ble_disconnected"
    assert client.get("/api/nodes/gateway").json()["ble_connected"] is True


def test_binary_heartbeat_telemetry_decode_and_ingest(client):
    """Layout written by gateway backend_codec.h round-trips through the codec."""
    from packets import packet_codec

    path = bytes([1, 0, 0, 0, 0, 0, 0, 0])
    payload = packet_codec._HEARTBEAT_HDR.pack(
        packet_codec.PKT_HEARTBEAT,
        1,
        int(Role.ACCESS),
        3,          # clients
        1,
        path,
        456,        # uptime_s
        77,         # tx
        42,         # rx
        91,         # battery
        2,          # neighbour_count
    )
    payload += packet_codec._NEIGHBOR.pack(2, -48)
    payload += packet_codec._NEIGHBOR.pack(3, -72)

    pkt = packet_codec.decode_uplink(payload)
    packet_handler.handle_uplink(pkt)

    node = client.get("/api/network/nodes").json()[0]
    assert node["clients"] == 3
    assert node["uptime_s"] == 456
    assert node["tx"] == 77
    assert node["rx"] == 42
    assert node["battery"] == 91
    assert node["neighbors"] == [
        {"id": 2, "rssi": -48, "quality": "excellent"},
        {"id": 3, "rssi": -72, "quality": "weak"},
    ]


def test_existing_node_and_packet_endpoints_still_work(client):
    packet_handler.handle_uplink(_heartbeat(1, neighbors=[Neighbor(id=2, rssi=-58)]))

    nodes = client.get("/api/nodes").json()
    assert len(nodes) == 1
    assert nodes[0]["node_id"] == 1
    assert nodes[0]["neighbors"] == [{"id": 2, "rssi": -58}]

    packets = client.get("/api/nodes/packets?limit=10").json()
    assert len(packets) == 1
    assert packets[0]["type"] == "heartbeat"
    assert packets[0]["origin"] == 1

    stats = client.get("/api/stats").json()
    assert stats["nodes_total"] == 1
    assert stats["nodes_online"] == 1
    assert stats["nodes_offline"] == 0

    # Validation still applies to the new event API.
    assert client.get("/api/network/events?limit=500").status_code == 422
