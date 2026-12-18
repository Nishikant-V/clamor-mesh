import asyncio
import logging
import time

from bleak import BleakClient, BleakScanner

from network_monitor import record_gateway_ble_state
from packets.packet_codec import decode_uplink, feed_frames
from packets.packet_handler import flush_pending_messages, handle_uplink

# -- configuration --
# bluetooth gateway connection
SERVICE_UUID = "7b2f3a91-8c64-4f2e-a7d1-91c8e7b5d421"
CHARACTERISTIC_UUID = "a12b3c45-6789-4def-8123-456789abcdef"
GATEWAY_BLE_NAME = "Gateway-Node"
SCAN_INTERVAL = 5
MAX_BLE_WRITE_CHUNK = 512
MIN_BLE_WRITE_CHUNK = 20

# -- logging --
logger = logging.getLogger(__name__)

# -- bluetooth status --
ble_client: BleakClient | None = None
ble_device = None

# -- packet queues --
_rx_buffer = bytearray()
_uplink_queue: asyncio.Queue[bytes] | None = None
_downlink_queue: asyncio.Queue[bytes] | None = None
_loop: asyncio.AbstractEventLoop | None = None


def is_ble_connected() -> bool:
    """Return True when the BLE client is currently connected to the gateway."""
    return ble_client is not None and ble_client.is_connected


# -- bluetooth --
async def find_esp32():

    logger.info("Scanning for gateway ESP32...")

    devices = await BleakScanner.discover(
        timeout=5,
        return_adv=True
    )

    for device, advertisement_data in devices.values():

        logger.debug(
            f"Found device: {device.name} | {device.address}"
        )

        service_uuids = [
            uuid.lower()
            for uuid in (advertisement_data.service_uuids or [])
        ]

        if SERVICE_UUID.lower() in service_uuids or device.name == GATEWAY_BLE_NAME:

            logger.info(
                f"Found gateway ESP32: {device.name} ({device.address})"
            )

            return device

    return None


def _on_notify(sender, data: bytearray):

    if _uplink_queue is None or _loop is None:
        return

    try:
        _loop.call_soon_threadsafe(
            _uplink_queue.put_nowait,
            bytes(data),
        )
    except RuntimeError:
        pass


def queue_downlink(framed: bytes) -> bool:
    """Queue framed downlink bytes for BLE write. Returns False if gateway is not ready."""

    if _downlink_queue is None or _loop is None or not is_ble_connected():
        return False

    try:
        _loop.call_soon_threadsafe(
            _downlink_queue.put_nowait,
            framed,
        )
    except RuntimeError:
        return False
    return True


async def _process_uplink(chunk: bytes):

    global _rx_buffer

    payloads = feed_frames(
        _rx_buffer,
        chunk
    )

    for payload in payloads:
        try:
            pkt = decode_uplink(payload)
            logger.info(
                f"Uplink {pkt.type} ({len(payload)} bytes)"
            )
            await asyncio.to_thread(
                handle_uplink,
                pkt,
                queue_downlink,
            )
        except Exception as e:
            logger.error(
                f"Failed to handle BLE payload ({len(payload)} bytes): {e}"
            )


def _downlink_chunk_size(client: BleakClient) -> int:
    mtu = getattr(client, "mtu_size", None) or 23
    return max(MIN_BLE_WRITE_CHUNK, min(MAX_BLE_WRITE_CHUNK, mtu - 3))


async def _flush_downlink(client: BleakClient):
    """Drain the downlink queue, chunking each frame to the negotiated BLE MTU."""

    if _downlink_queue is None:
        return

    chunk_size = _downlink_chunk_size(client)

    while True:
        try:
            framed = _downlink_queue.get_nowait()
        except asyncio.QueueEmpty:
            break

        try:
            for off in range(0, len(framed), chunk_size):
                await client.write_gatt_char(
                    CHARACTERISTIC_UUID,
                    framed[off:off + chunk_size],
                    response=False,
                )
                if off + chunk_size < len(framed):
                    await asyncio.sleep(0.01)

            logger.info(
                f"Sent downlink ({len(framed)} bytes, chunk={chunk_size})"
            )
            # Give the gateway loop time to move each frame (especially a
            # streamed voice recording) from BLE into the mesh radio queue.
            await asyncio.sleep(0.03)
        except Exception:
            # Put unsent/failed frame back so reconnect or caller visibility isn't silently lost.
            _downlink_queue.put_nowait(framed)
            raise


def _drain_queue(q: asyncio.Queue[bytes] | None) -> None:
    if q is None:
        return
    while True:
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            break


async def connect_to_esp32():

    global ble_client
    global ble_device
    global _rx_buffer
    global _uplink_queue
    global _downlink_queue
    global _loop

    _loop = asyncio.get_running_loop()
    _uplink_queue = asyncio.Queue()
    _downlink_queue = asyncio.Queue()

    while True:

        ble_connected_recorded = False

        try:

            device = await find_esp32()

            if device is None:

                logger.info(
                    "Gateway ESP32 not found. Retrying..."
                )

                await asyncio.sleep(
                    SCAN_INTERVAL
                )

                continue

            logger.info(
                f"Connecting to {device.name}..."
            )

            disconnected = asyncio.Event()

            def _on_disconnect(_client):
                if _loop is not None:
                    try:
                        _loop.call_soon_threadsafe(disconnected.set)
                    except RuntimeError:
                        pass

            async with BleakClient(device, disconnected_callback=_on_disconnect) as client:

                if client.is_connected:

                    ble_client = client
                    ble_device = device
                    _rx_buffer.clear()
                    _drain_queue(_uplink_queue)

                    await client.start_notify(
                        CHARACTERISTIC_UUID,
                        _on_notify,
                    )

                    ble_connected_recorded = True
                    try:
                        record_gateway_ble_state(True)
                    except Exception:
                        logger.exception("Failed to record gateway BLE connect event")

                    logger.info(
                        f"Connected to {device.name} (mtu={getattr(client, 'mtu_size', '?')})"
                    )

                    # Messages created while the gateway was disconnected stay
                    # pending in the database; flush them as soon as BLE is ready.
                    try:
                        await asyncio.to_thread(flush_pending_messages, queue_downlink)
                    except Exception:
                        logger.exception("Pending downlink flush failed")

                    next_pending_flush = time.monotonic() + 2.0

                    while client.is_connected and not disconnected.is_set():

                        try:

                            chunk = await asyncio.wait_for(
                                _uplink_queue.get(),
                                timeout=0.1,
                            )

                            await _process_uplink(chunk)

                        except asyncio.TimeoutError:
                            pass

                        if time.monotonic() >= next_pending_flush:
                            try:
                                await asyncio.to_thread(flush_pending_messages, queue_downlink)
                            except Exception:
                                logger.exception("Pending downlink flush failed")
                            next_pending_flush = time.monotonic() + 2.0

                        await _flush_downlink(client)

                    logger.warning(
                        "Gateway ESP32 disconnected."
                    )

                    try:
                        await client.stop_notify(
                            CHARACTERISTIC_UUID
                        )
                    except Exception:
                        pass

        except asyncio.CancelledError:
            raise

        except Exception as e:

            logger.error(
                f"BLE error: {e}"
            )

        finally:
            _rx_buffer.clear()
            _drain_queue(_uplink_queue)
            ble_client = None
            ble_device = None
            if ble_connected_recorded:
                try:
                    record_gateway_ble_state(False)
                except Exception:
                    logger.exception("Failed to record gateway BLE disconnect event")

        logger.info(
            "Retrying ESP32 connection..."
        )

        await asyncio.sleep(
            SCAN_INTERVAL
        )

