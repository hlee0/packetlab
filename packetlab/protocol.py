"""PacketLab 패킷 포맷: 바이트 <-> Packet 변환.

헤더 18바이트 (네트워크 바이트 순서 = 빅엔디언):

    오프셋  크기  필드
    0       2B    magic        0x504C ("PL")
    2       1B    version      1
    3       1B    proto        0=TCP, 1=UDP
    4       4B    seq          시퀀스 번호 (uint32)
    8       8B    send_ts_ns   송신 시각, time.time_ns() (uint64)
    16      2B    payload_len  뒤따르는 payload 길이 (uint16)
    18      N B   payload      패딩 (크기 조절용)

이 모듈은 소켓을 직접 다루지 않는다. TCP/UDP 수신 코드가
여기 있는 함수로 바이트를 해석한다.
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

# "!" = 네트워크 바이트 순서(빅엔디언) + 패딩 없음
# H=uint16 B=uint8 B=uint8 I=uint32 Q=uint64 H=uint16
HEADER_FORMAT = "!HBBIQH"
_HEADER = struct.Struct(HEADER_FORMAT)
HEADER_SIZE = _HEADER.size  # 18

# UDP: 패킷이 경로 MTU(이더넷 1500B)보다 크면 IP 계층에서 단편화(fragmentation)된다.
# 조각 하나만 유실돼도 데이터그램 전체가 버려지므로, 여유 있게 1200B 이하로 제한한다.
MAX_PACKET_SIZE = 1200
MAX_PAYLOAD = MAX_PACKET_SIZE - HEADER_SIZE  # 1182

MAX_SEQ = 2**32 - 1


class ProtocolError(ValueError):
    """받은 바이트가 PacketLab 패킷 형식이 아닐 때."""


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
    """송신용 패킷을 만든다. now_ns를 생략하면 지금 시각을 송신 타임스탬프로 쓴다."""
    ts = time.time_ns() if now_ns is None else now_ns
    return Packet(proto=proto, seq=seq, send_ts_ns=ts, payload=b"\x00" * payload_size)


def encode(packet: Packet) -> bytes:
    """Packet -> 전송할 바이트열 (헤더 + payload)."""
    _check_fields(packet.proto, packet.seq, packet.send_ts_ns, len(packet.payload))
    header = _HEADER.pack(
        MAGIC, VERSION, packet.proto, packet.seq, packet.send_ts_ns, len(packet.payload)
    )
    return header + packet.payload


def decode_header(data: bytes) -> Header:
    """정확히 HEADER_SIZE 바이트를 해석한다.

    TCP 수신 쪽에서 쓴다. TCP는 바이트 스트림이라 메시지 경계가 없다.
    그래서 먼저 헤더 18바이트를 읽고, 여기서 얻은 payload_len만큼 더 읽어서
    패킷 하나를 잘라낸다 (프레이밍).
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
    """패킷 하나 분량의 바이트 전체를 해석한다.

    UDP 수신 쪽에서 쓴다. UDP는 데이터그램 경계가 보존되므로
    recvfrom() 한 번에 받은 바이트가 곧 패킷 하나다.
    헤더에 적힌 길이와 실제 길이가 다르면 잘못된 데이터로 보고 거부한다.
    """
    if len(data) < HEADER_SIZE:
        raise ProtocolError(f"shorter than header: {len(data)} bytes")
    header = decode_header(data[:HEADER_SIZE])
    expected = HEADER_SIZE + header.payload_len
    if len(data) != expected:
        raise ProtocolError(f"length mismatch: header says {expected} bytes, got {len(data)}")
    return Packet(header.proto, header.seq, header.send_ts_ns, data[HEADER_SIZE:])


def _check_fields(proto: int, seq: int, ts: int, payload_len: int) -> None:
    # struct.pack도 범위를 넘으면 struct.error를 내지만, 어떤 필드가 문제인지 알 수 있게 직접 검사한다.
    if proto not in _VALID_PROTOS:
        raise ProtocolError(f"unknown proto: {proto}")
    if not 0 <= seq <= MAX_SEQ:
        raise ProtocolError(f"seq out of range: {seq}")
    if not 0 <= ts < 2**64:
        raise ProtocolError(f"send_ts_ns out of range: {ts}")
    if payload_len > MAX_PAYLOAD:
        raise ProtocolError(f"payload {payload_len} bytes > max {MAX_PAYLOAD}")
