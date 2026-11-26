import asyncio
import json
import socket
import struct
import sys
import time

import pytest

from packetlab import control, tcpinfo
from packetlab import protocol as p
from packetlab.sender import send_tcp
from packetlab.stats import MAX_FLOWS, StatsHub
from packetlab.tcp_receiver import start_tcp_server

mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="TCP_CONNECTION_INFO is macOS-only")


# --- tcpinfo parsing ------------------------------------------------------------

def _fake_raw():
    u8 = (4, 6, 6, 0)
    #      options flags rto maxseg ssthresh cwnd snd_wnd sbbytes rcv_wnd rttcur srtt rttvar tfo
    u32 = (0, 0, 230, 16344, 1073725440, 12345, 400000, 77, 400000, 3, 2, 1, 0)
    #      txpk txbytes txretx_bytes rxpk rxbytes rx_ooo txretx_pk
    u64 = (100, 50000, 1800, 90, 1000, 0, 12)
    return struct.pack("=4B13I7Q", *u8, *u32, *u64)


def test_struct_size_is_112():
    assert tcpinfo.SIZE == 112


def test_parse_maps_fields():
    info = tcpinfo.parse(_fake_raw())
    assert info.state == tcpinfo.TCPS_ESTABLISHED
    assert (info.rto_ms, info.srtt_ms, info.rttvar_ms) == (230, 2, 1)
    assert (info.snd_cwnd, info.snd_sbbytes) == (12345, 77)
    assert (info.tx_packets, info.tx_bytes) == (100, 50000)
    assert (info.tx_retransmit_bytes, info.tx_retransmit_packets) == (1800, 12)
    assert (info.rx_packets, info.rx_bytes, info.rx_out_of_order_bytes) == (90, 1000, 0)


def test_parse_rejects_short_buffer():
    with pytest.raises(ValueError):
        tcpinfo.parse(b"\x00" * 50)


@mac_only
def test_read_real_socket():
    srv = socket.create_server(("127.0.0.1", 0))
    c = socket.create_connection(srv.getsockname())
    s, _ = srv.accept()
    try:
        c.sendall(b"x" * 5000)
        got = 0
        while got < 5000:
            got += len(s.recv(10000))
        info = tcpinfo.read(c)
        assert info.state == tcpinfo.TCPS_ESTABLISHED
        assert info.tx_bytes >= 5000
        assert info.tx_retransmit_packets == 0  # loopback, no loss injected
    finally:
        for x in (c, s, srv):
            x.close()


# --- control messages --------------------------------------------------------------

def test_control_roundtrip():
    info = tcpinfo.parse(_fake_raw())
    flow, d = control.decode(control.encode_tcp_info(("127.0.0.1", 50123), info))
    assert flow == ("127.0.0.1", 50123)
    assert d["tx_retransmit_packets"] == 12


@pytest.mark.parametrize(
    "msg",
    [
        b"not json",
        b"[]",
        json.dumps({"type": "other"}).encode(),
        json.dumps({"type": "tcp_info", "flow": ["h"], "info": {}}).encode(),
        json.dumps({"type": "tcp_info", "flow": ["h", "1"], "info": {}}).encode(),
        json.dumps({"type": "tcp_info", "flow": ["h", 1], "info": {"x": "str"}}).encode(),
        b"{" + b" " * control.MAX_MESSAGE + b"}",
    ],
)
def test_control_rejects_bad_messages(msg):
    with pytest.raises((ValueError, KeyError, TypeError)):
        control.decode(msg)


# --- StatsHub merge ------------------------------------------------------------

def test_hub_attaches_tcp_info_to_matching_flow_only():
    hub = StatsHub()
    hub.record(p.PROTO_TCP, p.Packet(p.PROTO_TCP, 0, 0), 1, ("127.0.0.1", 1))
    hub.record_tcp_info(("127.0.0.1", 2), {"tx_retransmit_packets": 99})  # a different flow
    assert hub.snapshot(1)["tcp"]["tcp_info"] is None
    hub.record_tcp_info(("127.0.0.1", 1), {"tx_retransmit_packets": 3})
    hub.record_tcp_info(("127.0.0.1", 1), {"tx_retransmit_packets": 5})  # cumulative -> overwrites
    assert hub.snapshot(1)["tcp"]["tcp_info"] == {"tx_retransmit_packets": 5}


def test_hub_bounds_tcp_info_entries():
    hub = StatsHub()
    for port in range(MAX_FLOWS * 2):
        hub.record_tcp_info(("127.0.0.1", port), {"tx_retransmit_packets": 0})
    assert len(hub._tcp_info) == MAX_FLOWS


# --- real send/receive + control channel ---------------------------------------------------

@mac_only
def test_sender_reports_retransmit_counter_to_server():
    async def run():
        hub = StatsHub()
        tcp = await start_tcp_server(lambda pkt, t, peer: hub.record(p.PROTO_TCP, pkt, t, peer), port=0)
        ctrl, _ = await control.start_control_server(hub.record_tcp_info, port=0)
        tcp_port = tcp.sockets[0].getsockname()[1]
        ctrl_port = ctrl.get_extra_info("sockname")[1]
        try:
            await send_tcp("127.0.0.1", tcp_port, count=300, rate=0, size=100,
                           control_addr=("127.0.0.1", ctrl_port))
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                s = hub.snapshot()["tcp"]
                if s and s["tcp_info"] and s["tcp_info"]["tx_bytes"] >= 300 * 118:
                    return s
                await asyncio.sleep(0.01)
            raise AssertionError("final report never arrived")
        finally:
            ctrl.close()
            tcp.close()
            await tcp.wait_closed()

    s = asyncio.run(run())
    info = s["tcp_info"]
    assert s["received"] == 300
    assert info["tx_bytes"] == 300 * (p.HEADER_SIZE + 100)  # final report = all bytes sent
    assert info["snd_sbbytes"] == 0  # everything ACKed before the socket closed
    assert info["tx_retransmit_packets"] == 0  # loopback, no loss injected
