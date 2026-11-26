"""PacketLab packet format: bytes <-> Packet conversion.

18-byte header (network byte order = big-endian):

    offset  size  field
    0       2B    magic        0x504C ("PL")
    2       1B    version      1
    3       1B    proto        0=TCP, 1=UDP
    4       4B    seq          sequence number (uint32)
    8       8B    send_ts_ns   send time, time.time_ns() (uint64)
    16      2B    payload_len  length of the payload that follows (uint16)
    18      N B   payload      padding (to control packet size)

This module never touches sockets. The TCP/UDP receive code uses
the functions here to interpret bytes.
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass

MAGIC = 0x504C  # "PL"
VERSION = 1

PROTO_TCP = 0
PROTO_UDP = 1
_VALID_PROTOS = (PROTO_TCP, PROTO_UDP)

# "!" = network byte order (big-endian) + no padding
# H=uint16 B=uint8 B=uint8 I=uint32 Q=uint64 H=uint16
HEADER_FORMAT = "!HBBIQH"
_HEADER = struct.Struct(HEADER_FORMAT)
HEADER_SIZE = _HEADER.size  # 18

# UDP: a packet larger than the path MTU (1500B on Ethernet) gets fragmented at the IP layer.
# Losing a single fragment drops the whole datagram, so we stay well below it at 1200B.
MAX_PACKET_SIZE = 1200
MAX_PAYLOAD = MAX_PACKET_SIZE - HEADER_SIZE  # 1182

MAX_SEQ = 2**32 - 1


class ProtocolError(ValueError):
    """Raised when received bytes are not a valid PacketLab packet."""


@dataclass(frozen=True)
class Header:
    proto: int
    seq: int
    send_ts_ns: int
    payload_len: int


@dataclass(frozen=True)
class Packet:
    proto: int
    seq: int
    send_ts_ns: int
    payload: bytes = b""

    @property
    def header(self) -> Header:
        return Header(self.proto, self.seq, self.send_ts_ns, len(self.payload))


def make_packet(proto: int, seq: int, payload_size: int = 0, now_ns: int | None = None) -> Packet:
    """Build a packet to send. If now_ns is omitted, the current time is the send timestamp."""
    ts = time.time_ns() if now_ns is None else now_ns
    return Packet(proto=proto, seq=seq, send_ts_ns=ts, payload=b"\x00" * payload_size)


def encode(packet: Packet) -> bytes:
    """Packet -> bytes to send (header + payload)."""
    _check_fields(packet.proto, packet.seq, packet.send_ts_ns, len(packet.payload))
    header = _HEADER.pack(
        MAGIC, VERSION, packet.proto, packet.seq, packet.send_ts_ns, len(packet.payload)
    )
    return header + packet.payload


def decode_header(data: bytes) -> Header:
    """Interpret exactly HEADER_SIZE bytes.

    Used on the TCP receive side. TCP is a byte stream with no message boundaries,
    so we first read the 18-byte header, then read payload_len more bytes from it
    to cut out one packet (framing).
    """
    if len(data) != HEADER_SIZE:
        raise ProtocolError(f"header must be {HEADER_SIZE} bytes (got {len(data)})")
    magic, version, proto, seq, ts, payload_len = _HEADER.unpack(data)
    if magic != MAGIC:
        raise ProtocolError(f"bad magic: 0x{magic:04X}")
    if version != VERSION:
        raise ProtocolError(f"unsupported version: {version}")
    if proto not in _VALID_PROTOS:
        raise ProtocolError(f"unknown proto: {proto}")
    if payload_len > MAX_PAYLOAD:
        raise ProtocolError(f"payload_len {payload_len} > max {MAX_PAYLOAD}")
    return Header(proto, seq, ts, payload_len)


def decode(data: bytes) -> Packet:
    """Interpret all the bytes of one whole packet.

    Used on the UDP receive side. UDP preserves datagram boundaries,
    so the bytes from one recvfrom() call are exactly one packet.
    If the length in the header differs from the actual length, the data is rejected.
    """
    if len(data) < HEADER_SIZE:
        raise ProtocolError(f"shorter than header: {len(data)} bytes")
    header = decode_header(data[:HEADER_SIZE])
    expected = HEADER_SIZE + header.payload_len
    if len(data) != expected:
        raise ProtocolError(f"length mismatch: header says {expected} bytes, got {len(data)}")
    return Packet(header.proto, header.seq, header.send_ts_ns, data[HEADER_SIZE:])


def _check_fields(proto: int, seq: int, ts: int, payload_len: int) -> None:
    # struct.pack also raises struct.error when a value is out of range, but checking here
    # tells us which field is wrong.
    if proto not in _VALID_PROTOS:
        raise ProtocolError(f"unknown proto: {proto}")
    if not 0 <= seq <= MAX_SEQ:
        raise ProtocolError(f"seq out of range: {seq}")
    if not 0 <= ts < 2**64:
        raise ProtocolError(f"send_ts_ns out of range: {ts}")
    if payload_len > MAX_PAYLOAD:
        raise ProtocolError(f"payload {payload_len} bytes > max {MAX_PAYLOAD}")
