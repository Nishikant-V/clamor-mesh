"""
Binary wire format for net0 packets over BLE.

Mirrors packed little-endian C structs (packets.h style).
Each BLE frame is:

    uint16_t length;   // bytes that follow
    uint8_t  payload[length];

payload[0] is the packet type. Fixed-width fields use
struct packing; strings are null-padded char arrays.
"""
from __future__ import annotations

import struct
from typing import Union

from packets.serial_schema import (
    LOCATION_MAX,
    MAX_HOPS,
    MAX_NEIGHBORS,
    NAME_MAX,
    PHONE_MAX,
    REPLY_MSG_MAX,
    REPORT_MSG_MAX,
    SENDER_MAX,
    Ack,
    AudioChunk,
    AudioMeta,
    Category,
    GATEWAY_ID,
    Gps,
    Heartbeat,
    Message,
    MsgAck,
    Neighbor,
    Report,
    Role,
    Severity,
    UserReply,
)

# -- packet types --
PKT_REPORT = 1
PKT_USER_REPLY = 2
PKT_HEARTBEAT = 3
PKT_ACK = 4
PKT_MESSAGE = 5
PKT_MSG_ACK = 6
PKT_AUDIO_META = 7
PKT_AUDIO_CHUNK = 8

# -- framing --
FRAME_HEADER = struct.Struct("<H")
BATTERY_UNKNOWN = 255

# -- uplink layouts --
# type, msg_id, attempt, origin, path_len, path[8],
# user_id, category, severity, people, needs,
# has_gps, lat, lon, accuracy_m
_REPORT_HDR = struct.Struct(
    f"<B I B B B {MAX_HOPS}s H B B B B B f f H"
)
_REPORT_NAME = struct.Struct(f"<{NAME_MAX}s")
_REPORT_PHONE = struct.Struct(f"<{PHONE_MAX}s")
_REPORT_LOCATION = struct.Struct(f"<{LOCATION_MAX}s")
_REPORT_MESSAGE = struct.Struct(f"<{REPORT_MSG_MAX}s")

# type, msg_id, attempt, origin, path_len, path[8],
# user_id, reply_to
_USER_REPLY_HDR = struct.Struct(
    f"<B I B B B {MAX_HOPS}s H I"
)
_USER_REPLY_TEXT = struct.Struct(f"<{REPLY_MSG_MAX}s")

# type, node, role, clients, path_len, path[8],
# uptime_s, tx, rx, battery, neighbor_count
_HEARTBEAT_HDR = struct.Struct(
    f"<B B B B B {MAX_HOPS}s I H H B B"
)
_NEIGHBOR = struct.Struct("<Bb")

# Packed firmware Packet used only for staged ESP-NOW audio forwarding. Normal
# BLE traffic keeps its compact per-type layouts above.
_AUDIO_MESH_PACKET = struct.Struct("<HBBIBBBBHIBBBBffHB8s32s64s400s")
NET0_MAGIC = 0x4E30
NET0_VERSION = 7

# -- downlink layouts --
_MSG_ACK = struct.Struct("<B I B H B")
_ACK = struct.Struct("<B B H I")
_MESSAGE_HDR = struct.Struct("<B B H I")
_MESSAGE_SENDER = struct.Struct(f"<{SENDER_MAX}s")
_MESSAGE_TEXT = struct.Struct(f"<{REPLY_MSG_MAX}s")
_MESSAGE_ID = struct.Struct("<I")

AUDIO_CHUNK_BYTES = 240  # mirrors AUDIO_CHUNK_MAX; length occupies uint8 people
AUDIO_CODEC_WEBM_OPUS = 1
AUDIO_CODEC_OGG_OPUS = 2
AUDIO_CODEC_M4A = 3

UplinkPacket = Union[Report, UserReply, Heartbeat, MsgAck, AudioMeta, AudioChunk]
DownlinkPacket = Union[Ack, Message]


# -- helpers --
def _decode_c_string(raw: bytes) -> str:

    return raw.split(b"\x00", 1)[0].decode(
        "utf-8",
        errors="replace"
    )


def _encode_c_string(value: str, size: int) -> bytes:

    encoded = value.encode("utf-8")[: size - 1]
    return encoded.ljust(size, b"\x00")


def _decode_path(raw: bytes, path_len: int) -> list[int]:

    if path_len < 1 or path_len > MAX_HOPS:
        raise ValueError(
            f"invalid path_len: {path_len}"
        )

    return list(raw[:path_len])


def _encode_path(path: list[int]) -> tuple[int, bytes]:

    if not path or len(path) > MAX_HOPS:
        raise ValueError(
            f"invalid path length: {len(path)}"
        )

    raw = bytes(path) + bytes(MAX_HOPS - len(path))

    return len(path), raw


# -- framing --
def frame_packet(payload: bytes) -> bytes:

    return FRAME_HEADER.pack(len(payload)) + payload


def feed_frames(
    buffer: bytearray,
    chunk: bytes
) -> list[bytes]:
    """
    Append a BLE notification chunk and return
    any complete payloads that can be peeled off.
    """

    buffer.extend(chunk)
    payloads: list[bytes] = []

    while True:

        if len(buffer) < FRAME_HEADER.size:
            break

        (length,) = FRAME_HEADER.unpack_from(buffer, 0)
        total = FRAME_HEADER.size + length

        if length == 0 or length > 2048:
            # corrupt frame — drop one byte and resync
            del buffer[0]
            continue

        if len(buffer) < total:
            break

        payloads.append(
            bytes(buffer[FRAME_HEADER.size: total])
        )

        del buffer[:total]

    return payloads


# -- uplink decode --
def decode_uplink(payload: bytes) -> UplinkPacket:

    if not payload:
        raise ValueError("empty payload")

    if len(payload) == _AUDIO_MESH_PACKET.size:
        magic, version, pkt_type = struct.unpack_from("<HBB", payload, 0)
        if magic == NET0_MAGIC and version == NET0_VERSION and pkt_type in (PKT_AUDIO_META, PKT_AUDIO_CHUNK):
            return _decode_audio_mesh_packet(payload)

    pkt_type = payload[0]

    if pkt_type == PKT_REPORT:
        return _decode_report(payload)

    if pkt_type == PKT_USER_REPLY:
        return _decode_user_reply(payload)

    if pkt_type == PKT_HEARTBEAT:
        return _decode_heartbeat(payload)

    if pkt_type == PKT_MSG_ACK:
        if len(payload) < _MSG_ACK.size:
            raise ValueError(f"msg_ack too short: {len(payload)} < {_MSG_ACK.size}")
        _, acked_msg_id, origin, user_id, stage = _MSG_ACK.unpack_from(payload, 0)
        return MsgAck(
            type="msg_ack",
            acked_msg_id=acked_msg_id,
            origin=origin,
            user_id=user_id,
            stage=stage,
        )

    raise ValueError(
        f"unknown uplink type: {pkt_type}"
    )


def _decode_audio_mesh_packet(payload: bytes) -> AudioMeta | AudioChunk:
    (
        _magic, _version, pkt_type, msg_id, _attempt, origin, _last_hop, _ttl,
        user_id, ref_id, target, category, people, _has_gps, _lat, _lon,
        accuracy_m, path_len, path_raw, _name, _location, message,
    ) = _AUDIO_MESH_PACKET.unpack(payload)
    path = _decode_path(path_raw, path_len)
    if pkt_type == PKT_AUDIO_META:
        return AudioMeta(
            type="audio_meta", msg_id=msg_id, origin=origin, path=path,
            user_id=user_id, target_node=target, reply_to=ref_id, codec=category,
            chunk_count=people, duration_s=accuracy_m,
        )
    data_len = min(people, len(message))
    return AudioChunk(
        type="audio_chunk", msg_id=msg_id, origin=origin, path=path,
        user_id=user_id, voice_id=ref_id, chunk_index=accuracy_m,
        data=message[:data_len],
    )


def _decode_report(payload: bytes) -> Report:

    expected = (
        _REPORT_HDR.size
        + _REPORT_NAME.size
        + _REPORT_PHONE.size
        + _REPORT_LOCATION.size
        + _REPORT_MESSAGE.size
    )

    if len(payload) < expected:
        raise ValueError(
            f"report too short: {len(payload)} < {expected}"
        )

    offset = 0

    (
        pkt_type,
        msg_id,
        attempt,
        origin,
        path_len,
        path_raw,
        user_id,
        category,
        severity,
        people,
        needs,
        has_gps,
        lat,
        lon,
        accuracy_m,
    ) = _REPORT_HDR.unpack_from(payload, offset)

    offset += _REPORT_HDR.size

    name = _decode_c_string(
        _REPORT_NAME.unpack_from(payload, offset)[0]
    )
    offset += _REPORT_NAME.size

    phone = _decode_c_string(
        _REPORT_PHONE.unpack_from(payload, offset)[0]
    )
    offset += _REPORT_PHONE.size

    location = _decode_c_string(
        _REPORT_LOCATION.unpack_from(payload, offset)[0]
    )
    offset += _REPORT_LOCATION.size

    message = _decode_c_string(
        _REPORT_MESSAGE.unpack_from(payload, offset)[0]
    )

    gps = None

    if has_gps:
        gps = Gps(
            lat=lat,
            lon=lon,
            accuracy_m=accuracy_m
        )

    return Report(
        type="report",
        msg_id=msg_id,
        attempt=attempt,
        origin=origin,
        path=_decode_path(path_raw, path_len),
        user_id=user_id,
        category=Category(category),
        severity=Severity(severity),
        people=people,
        needs=needs,
        gps=gps,
        name=name,
        phone=phone,
        location=location,
        message=message,
    )


def _decode_user_reply(payload: bytes) -> UserReply:

    expected = _USER_REPLY_HDR.size + _USER_REPLY_TEXT.size

    if len(payload) < expected:
        raise ValueError(
            f"user_reply too short: {len(payload)} < {expected}"
        )

    (
        pkt_type,
        msg_id,
        attempt,
        origin,
        path_len,
        path_raw,
        user_id,
        reply_to,
    ) = _USER_REPLY_HDR.unpack_from(payload, 0)

    text = _decode_c_string(
        _USER_REPLY_TEXT.unpack_from(
            payload,
            _USER_REPLY_HDR.size
        )[0]
    )

    return UserReply(
        type="user_reply",
        msg_id=msg_id,
        attempt=attempt,
        origin=origin,
        path=_decode_path(path_raw, path_len),
        user_id=user_id,
        reply_to=reply_to,
        text=text,
    )


def _decode_heartbeat(payload: bytes) -> Heartbeat:

    if len(payload) < _HEARTBEAT_HDR.size:
        raise ValueError(
            f"heartbeat too short: {len(payload)}"
        )

    (
        pkt_type,
        node,
        role,
        clients,
        path_len,
        path_raw,
        uptime_s,
        tx,
        rx,
        battery_raw,
        neighbor_count,
    ) = _HEARTBEAT_HDR.unpack_from(payload, 0)

    if neighbor_count > MAX_NEIGHBORS:
        raise ValueError(
            f"too many neighbors: {neighbor_count}"
        )

    neighbors_size = neighbor_count * _NEIGHBOR.size
    expected = _HEARTBEAT_HDR.size + neighbors_size

    if len(payload) < expected:
        raise ValueError(
            f"heartbeat neighbors truncated: {len(payload)} < {expected}"
        )

    neighbors: list[Neighbor] = []
    offset = _HEARTBEAT_HDR.size

    for _ in range(neighbor_count):

        neighbor_id, rssi = _NEIGHBOR.unpack_from(
            payload,
            offset
        )

        neighbors.append(
            Neighbor(
                id=neighbor_id,
                rssi=rssi
            )
        )

        offset += _NEIGHBOR.size

    battery = None if battery_raw == BATTERY_UNKNOWN else battery_raw

    return Heartbeat(
        type="heartbeat",
        node=node,
        role=Role(role),
        clients=clients,
        path=_decode_path(path_raw, path_len),
        uptime_s=uptime_s,
        tx=tx,
        rx=rx,
        battery=battery,
        neighbors=neighbors,
    )


# -- downlink encode --
def encode_downlink(pkt: DownlinkPacket) -> bytes:

    if isinstance(pkt, Ack):
        return _ACK.pack(
            PKT_ACK,
            pkt.target_node,
            pkt.user_id,
            pkt.acked_msg_id,
        )

    if isinstance(pkt, Message):
        return (
            _MESSAGE_HDR.pack(
                PKT_MESSAGE,
                pkt.target_node,
                pkt.user_id,
                pkt.reply_to,
            )
            + _MESSAGE_SENDER.pack(
                _encode_c_string(pkt.sender, SENDER_MAX)
            )
            + _MESSAGE_TEXT.pack(
                _encode_c_string(pkt.text, REPLY_MSG_MAX)
            )
            + (_MESSAGE_ID.pack(pkt.msg_id) if pkt.msg_id else b"")
        )

    raise TypeError(
        f"unsupported downlink packet: {type(pkt)}"
    )


def _audio_codec(content_type: str) -> int:
    return {
        "audio/ogg": AUDIO_CODEC_OGG_OPUS,
        "audio/mp4": AUDIO_CODEC_M4A,
    }.get(content_type, AUDIO_CODEC_WEBM_OPUS)


def encode_audio_notification(
    *, voice_id: int, target_node: int, user_id: int, reply_to: int,
    content_type: str, duration_ms: int | None,
) -> bytes:
    """Encode metadata only (zero chunks): audio itself stays on the laptop.

    The civilian portal uses the notification to show the voice message and
    fetches the recording over HTTP from the backend. This keeps ESP-NOW
    traffic to one fixed-size packet instead of a full recording.
    """
    duration_s = min(65535, max(0, (duration_ms or 0) // 1000))
    return _pack_audio_mesh_packet(
        pkt_type=PKT_AUDIO_META, msg_id=voice_id, origin=GATEWAY_ID,
        target=target_node, user_id=user_id, ref_id=reply_to,
        category=_audio_codec(content_type), people=0, accuracy_m=duration_s,
    )


def encode_audio_downlink(
    *, voice_id: int, target_node: int, user_id: int, reply_to: int,
    content_type: str, duration_ms: int | None, audio: bytes,
) -> list[bytes]:
    """Encode bounded mesh voice metadata and chunks for the offline fallback."""
    codec = _audio_codec(content_type)
    chunks = [audio[offset:offset + AUDIO_CHUNK_BYTES] for offset in range(0, len(audio), AUDIO_CHUNK_BYTES)]
    if not chunks or len(chunks) > 255:
        raise ValueError("voice recording exceeds mesh chunk limit")
    duration_s = min(65535, max(0, (duration_ms or 0) // 1000))
    frames = [_pack_audio_mesh_packet(
        pkt_type=PKT_AUDIO_META, msg_id=voice_id, origin=GATEWAY_ID,
        target=target_node, user_id=user_id, ref_id=reply_to, category=codec,
        people=len(chunks), accuracy_m=duration_s,
    )]
    for index, chunk in enumerate(chunks):
        chunk_id = (voice_id + index + 1) & 0xFFFFFFFF or index + 1
        frames.append(_pack_audio_mesh_packet(
            pkt_type=PKT_AUDIO_CHUNK, msg_id=chunk_id, origin=GATEWAY_ID,
            target=target_node, user_id=user_id, ref_id=voice_id, category=codec,
            people=len(chunk), accuracy_m=index, message=chunk,
        ))
    return frames


def _pack_audio_mesh_packet(
    *, pkt_type: int, msg_id: int, origin: int, target: int, user_id: int,
    ref_id: int, category: int, people: int, accuracy_m: int, message: bytes = b"",
) -> bytes:
    path = bytes([origin]) + bytes(MAX_HOPS - 1)
    return _AUDIO_MESH_PACKET.pack(
        NET0_MAGIC, NET0_VERSION, pkt_type, msg_id, 0, origin, origin, 6,
        user_id, ref_id, target, category, people, 0, 0.0, 0.0, accuracy_m,
        1, path, bytes(NAME_MAX), bytes(LOCATION_MAX), message.ljust(AUDIO_CHUNK_BYTES, b"\0"),
    )
