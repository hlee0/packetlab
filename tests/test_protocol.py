import struct

import pytest

from packetlab import protocol as p


def test_header_is_18_bytes():
    assert p.HEADER_SIZE == 18
    assert p.MAX_PAYLOAD == 1200 - 18


def test_roundtrip():
    pkt = p.Packet(proto=p.PROTO_UDP, seq=42, send_ts_ns=1_700_000_000_123_456_789, payload=b"abc")
    assert p.decode(p.encode(pkt)) == pkt


def test_roundtrip_extremes():
    pkt = p.Packet(p.PROTO_TCP, p.MAX_SEQ, 2**64 - 1, b"\x00" * p.MAX_PAYLOAD)
    data = p.encode(pkt)
    assert len(data) == p.MAX_PACKET_SIZE
    assert p.decode(data) == pkt


def test_exact_byte_layout_is_big_endian():
    pkt = p.Packet(p.PROTO_UDP, seq=1, send_ts_ns=0x0102030405060708, payload=b"Z")
    assert p.encode(pkt) == (
        b"\x50\x4c"                          # magic "PL"
        b"\x01"                              # version
        b"\x01"                              # proto = UDP
        b"\x00\x00\x00\x01"                  # seq = 1 (most significant byte first)
        b"\x01\x02\x03\x04\x05\x06\x07\x08"  # send_ts_ns
        b"\x00\x01"                          # payload_len = 1
        b"Z"
    )


def test_make_packet_uses_current_time():
    before = p.time.time_ns()
    pkt = p.make_packet(p.PROTO_TCP, seq=7, payload_size=100)
    after = p.time.time_ns()
    assert before <= pkt.send_ts_ns <= after
    assert len(pkt.payload) == 100
    assert p.make_packet(p.PROTO_TCP, 0, now_ns=5).send_ts_ns == 5


def test_decode_header_for_tcp_framing():
    data = p.encode(p.Packet(p.PROTO_TCP, 3, 99, b"x" * 10))
    h = p.decode_header(data[: p.HEADER_SIZE])
    assert h == p.Header(p.PROTO_TCP, 3, 99, 10)


def _raw_header(magic=p.MAGIC, version=p.VERSION, proto=p.PROTO_UDP, seq=0, ts=0, plen=0):
    return struct.pack(p.HEADER_FORMAT, magic, version, proto, seq, ts, plen)


@pytest.mark.parametrize(
    "data, msg",
    [
        (_raw_header(magic=0xDEAD), "magic"),
        (_raw_header(version=2), "version"),
        (_raw_header(proto=9), "proto"),
        (_raw_header(plen=p.MAX_PAYLOAD + 1), "payload_len"),
    ],
)
def test_decode_header_rejects_bad_fields(data, msg):
    with pytest.raises(p.ProtocolError, match=msg):
        p.decode_header(data)


def test_decode_header_requires_exact_size():
    with pytest.raises(p.ProtocolError):
        p.decode_header(_raw_header() + b"x")


def test_decode_rejects_short_data():
    with pytest.raises(p.ProtocolError, match="shorter than header"):
        p.decode(b"\x50\x4c\x01")


@pytest.mark.parametrize("payload", [b"", b"abcd"])  # header says 3 bytes, but there are 0 or 4
def test_decode_rejects_length_mismatch(payload):
    with pytest.raises(p.ProtocolError, match="length mismatch"):
        p.decode(_raw_header(plen=3) + payload)


@pytest.mark.parametrize(
    "pkt",
    [
        p.Packet(5, 0, 0),
        p.Packet(p.PROTO_TCP, -1, 0),
        p.Packet(p.PROTO_TCP, p.MAX_SEQ + 1, 0),
        p.Packet(p.PROTO_TCP, 0, 2**64),
        p.Packet(p.PROTO_TCP, 0, 0, b"x" * (p.MAX_PAYLOAD + 1)),
    ],
)
def test_encode_rejects_out_of_range(pkt):
    with pytest.raises(p.ProtocolError):
        p.encode(pkt)
