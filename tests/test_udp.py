import asyncio
import socket
import time

from packetlab import protocol as p
from packetlab.sender import send_both, send_udp
from packetlab.stats import StatsHub
from packetlab.tcp_receiver import start_tcp_server
from packetlab.udp_receiver import start_udp_server


async def _wait_for(cond, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.01)


async def _with_udp_server(body):
    received = []
    transport, proto = await start_udp_server(
        lambda pkt, t, peer: received.append((pkt, t, peer)), port=0
    )
    port = transport.get_extra_info("sockname")[1]
    try:
        await body(port, received, proto)
    finally:
        transport.close()
    return received


def test_udp_1000_packets_on_loopback():
    async def body(port, received, _):
        # loopback never touches a real network, so without injected loss there is practically no loss
        assert await send_udp("127.0.0.1", port, count=1000, rate=0, size=100) == 1000
        await _wait_for(lambda: len(received) == 1000)

    received = asyncio.run(_with_udp_server(body))
    assert sorted(pkt.seq for pkt, _, _ in received) == list(range(1000))
    assert len({peer for _, _, peer in received}) == 1  # one socket = one source address
    assert all(pkt.proto == p.PROTO_UDP and t >= pkt.send_ts_ns for pkt, t, _ in received)


def test_bad_datagram_is_ignored():
    async def body(port, received, proto):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(b"garbage", ("127.0.0.1", port))
        await send_udp("127.0.0.1", port, count=3, rate=0, size=0)
        await _wait_for(lambda: len(received) == 3)
        await _wait_for(lambda: proto.bad_datagrams == 1)
    asyncio.run(_with_udp_server(body))


def test_udp_send_to_closed_port_does_not_raise():
    """UDP has no connection check, so sending succeeds even with no receiver."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]  # open and close briefly to get a port nobody is using
    assert asyncio.run(send_udp("127.0.0.1", closed_port, count=5, rate=0, size=0)) == 5


def test_send_both_feeds_stats_hub():
    async def run():
        hub = StatsHub()
        tcp = await start_tcp_server(lambda pkt, t, peer: hub.record(p.PROTO_TCP, pkt, t, peer), port=0)
        udp, _ = await start_udp_server(lambda pkt, t, peer: hub.record(p.PROTO_UDP, pkt, t, peer), port=0)
        tcp_port = tcp.sockets[0].getsockname()[1]
        udp_port = udp.get_extra_info("sockname")[1]
        try:
            assert await send_both("127.0.0.1", tcp_port, udp_port, count=200, rate=2000, size=50) == (200, 200)

            def done():
                s = hub.snapshot()
                return all(s[k] and s[k]["received"] == 200 for k in ("tcp", "udp"))
            await _wait_for(done)
            return hub.snapshot()
        finally:
            udp.close()
            tcp.close()
            await tcp.wait_closed()

    snap = asyncio.run(run())
    for name in ("tcp", "udp"):
        s = snap[name]
        assert (s["received"], s["lost"], s["duplicates"]) == (200, 0, 0)
        assert s["latency_avg_ms"] is not None
    assert snap["tcp"]["reordered"] == 0
