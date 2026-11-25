import asyncio
import socket
import time

import pytest

from packetlab import protocol as p
from packetlab.sender import connect_tcp, send_tcp
from packetlab.tcp_receiver import read_packet, start_tcp_server


def _pkt_bytes(seq, size=10):
    return p.encode(p.Packet(p.PROTO_TCP, seq, 1000 + seq, b"x" * size))


def _reader_with(*chunks, eof=True):
    """StreamReader에 바이트 조각을 직접 넣어, 네트워크가 데이터를 어떻게 잘라 보내는지 흉내 낸다."""
    r = asyncio.StreamReader()
    for c in chunks:
        r.feed_data(c)
    if eof:
        r.feed_eof()
    return r


def _run_read(*chunks, all_packets=True):
    """이벤트 루프 안에서 reader를 만들어 읽는다 (StreamReader는 실행 중인 루프가 필요)."""
    async def run():
        r = _reader_with(*chunks)
        return await (_read_all(r) if all_packets else read_packet(r))
    return asyncio.run(run())


async def _read_all(reader):
    out = []
    while (pkt := await read_packet(reader)) is not None:
        out.append(pkt)
    return out


# --- 프레이밍 ---------------------------------------------------------------

def test_coalesced_packets_are_split():
    """패킷 3개가 한 덩어리로 붙어서 도착한 경우."""
    assert [x.seq for x in _run_read(_pkt_bytes(0) + _pkt_bytes(1) + _pkt_bytes(2))] == [0, 1, 2]


def test_fragmented_packet_is_reassembled():
    """패킷 하나가 1바이트씩 쪼개져서 도착한 경우."""
    data = _pkt_bytes(7, size=50)

    async def run():
        r = asyncio.StreamReader()
        task = asyncio.create_task(read_packet(r))
        for b in data:
            r.feed_data(bytes([b]))
            await asyncio.sleep(0)
        r.feed_eof()
        return await task
    pkt = asyncio.run(run())
    assert pkt.seq == 7 and len(pkt.payload) == 50


def test_boundary_straddling_chunks():
    """패킷 경계와 상관없이 잘린 조각들 (헤더 중간과 payload 중간에서 잘림)."""
    data = _pkt_bytes(0) + _pkt_bytes(1) + _pkt_bytes(2)
    chunks = [data[:5], data[5:23], data[23:40], data[40:]]
    assert [x.seq for x in _run_read(*chunks)] == [0, 1, 2]


def test_clean_eof_returns_none():
    assert _run_read(all_packets=False) is None


@pytest.mark.parametrize("cut", [5, p.HEADER_SIZE + 3])  # 헤더 중간 / payload 중간
def test_eof_mid_packet_raises(cut):
    with pytest.raises(p.ProtocolError, match="connection closed"):
        _run_read(_pkt_bytes(0)[:cut], all_packets=False)


# --- 실제 소켓 ---------------------------------------------------------------

async def _with_server(body):
    received = []
    server = await start_tcp_server(lambda pkt, t, peer: received.append((pkt, t)), port=0)
    port = server.sockets[0].getsockname()[1]
    try:
        await body(port, received)
    finally:
        server.close()
        await server.wait_closed()
    return received


async def _wait_for(cond, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("시간 초과")
        await asyncio.sleep(0.01)


def test_1000_packets_arrive_in_order():
    async def body(port, received):
        assert await send_tcp("127.0.0.1", port, count=1000, rate=0, size=100) == 1000
        await _wait_for(lambda: len(received) == 1000)

    received = asyncio.run(_with_server(body))
    assert [pkt.seq for pkt, _ in received] == list(range(1000))
    for pkt, recv_ts in received:
        assert pkt.proto == p.PROTO_TCP
        assert len(pkt.payload) == 100
        assert recv_ts >= pkt.send_ts_ns


def test_rate_limits_sending():
    async def body(port, received):
        t0 = time.monotonic()
        await send_tcp("127.0.0.1", port, count=20, rate=200, size=0)
        # 패킷 20개를 초당 200개로 보내면, 마지막 패킷은 19/200 = 0.095초 뒤에 나간다
        assert time.monotonic() - t0 >= 0.09
        await _wait_for(lambda: len(received) == 20)
    asyncio.run(_with_server(body))


def test_sender_disables_nagle():
    async def body(port, received):
        _, w = await connect_tcp("127.0.0.1", port)
        assert w.get_extra_info("socket").getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) != 0
        w.close()
        await w.wait_closed()
    asyncio.run(_with_server(body))


def test_bad_client_is_dropped_and_server_keeps_working():
    async def body(port, received):
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(b"\xde\xad" + b"\x00" * (p.HEADER_SIZE - 2))  # magic이 틀린 헤더
        await w.drain()
        assert await asyncio.wait_for(r.read(), 2) == b""  # 서버가 연결을 닫음 (EOF)
        w.close()
        await w.wait_closed()

        await send_tcp("127.0.0.1", port, count=5, rate=0, size=0)
        await _wait_for(lambda: len(received) == 5)

    received = asyncio.run(_with_server(body))
    assert [pkt.seq for pkt, _ in received] == [0, 1, 2, 3, 4]
