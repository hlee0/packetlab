import pytest

from packetlab import protocol as p
from packetlab.stats import MAX_FLOWS, FlowStats, StatsHub

PEER = ("127.0.0.1", 50000)
SEC = 1_000_000_000


def _flow(arrivals, proto=p.PROTO_UDP):
    """arrivals: list of (seq, send_ns, recv_ns), added in arrival order."""
    f = FlowStats(proto, PEER)
    for seq, s, r in arrivals:
        f.add(seq, s, r)
    return f


def test_in_order_no_loss():
    f = _flow([(i, i * 10, i * 10 + 1_000_000) for i in range(5)])
    snap = f.snapshot(now_ns=100)
    assert (snap["received"], snap["lost"]) == (5, 0)
    assert snap["loss_rate"] == 0
    assert snap["latency_avg_ms"] == pytest.approx(1.0)


def test_gap_counts_as_loss():
    f = _flow([(0, 0, 1), (1, 0, 1), (4, 0, 1)])  # 2 and 3 lost
    assert (f.expected, f.received, f.lost) == (5, 3, 2)
    assert f.snapshot(0)["loss_rate"] == pytest.approx(0.4)


def test_late_packet_fills_gap():
    f = _flow([(0, 0, 1), (2, 0, 1), (1, 0, 1)])  # 1 arrives after 2
    assert f.lost == 0
    assert f.max_seq == 2


def test_duplicate_is_not_counted_twice():
    f = _flow([(0, 0, 1), (1, 0, 1), (1, 0, 1)])
    assert (f.received, f.lost) == (2, 0)


def test_p95_latency():
    # 100 samples with latency 1..100ms -> nearest-rank p95 = 95ms
    f = _flow([(i, 0, (i + 1) * 1_000_000) for i in range(100)])
    assert f.snapshot(0)["latency_p95_ms"] == pytest.approx(95.0)


def test_idle_time_since_last_packet():
    f = _flow([(0, 0, 0), (1, 0, SEC)])
    assert f.snapshot(now_ns=SEC + SEC // 2)["idle_s"] == pytest.approx(0.5)


def test_empty_flow_snapshot():
    snap = FlowStats(p.PROTO_TCP, PEER).snapshot(0)
    assert snap["received"] == 0 and snap["loss_rate"] == 0
    assert snap["latency_avg_ms"] is None and snap["latency_p95_ms"] is None


def _pkt(seq):
    return p.Packet(p.PROTO_UDP, seq, 0, b"x" * 10)


def test_hub_separates_flows_by_transport_and_peer():
    hub = StatsHub()
    hub.record(p.PROTO_TCP, _pkt(0), 1, ("127.0.0.1", 1))
    hub.record(p.PROTO_UDP, _pkt(0), 1, ("127.0.0.1", 1))
    hub.record(p.PROTO_UDP, _pkt(1), 1, ("127.0.0.1", 1))
    snap = hub.snapshot(now_ns=1)
    assert snap["flows"] == 2
    # whatever the header's proto field (UDP) says, packets received on the TCP socket count as TCP
    assert snap["tcp"]["received"] == 1
    assert snap["udp"]["received"] == 2


def test_hub_shows_latest_flow_after_sender_restart():
    hub = StatsHub()
    for seq in range(10):
        hub.record(p.PROTO_UDP, _pkt(seq), 1, ("127.0.0.1", 1))
    hub.record(p.PROTO_UDP, _pkt(0), 1, ("127.0.0.1", 2))  # sender restarted -> new source port
    snap = hub.snapshot(now_ns=1)
    assert snap["udp"]["peer"] == "127.0.0.1:2"
    assert snap["udp"]["received"] == 1
    assert snap["tcp"] is None


def test_hub_evicts_old_flows():
    hub = StatsHub()
    for port in range(MAX_FLOWS + 10):
        hub.record(p.PROTO_UDP, _pkt(0), 1, ("127.0.0.1", port))
    snap = hub.snapshot(now_ns=1)
    assert snap["flows"] == MAX_FLOWS
    assert snap["udp"]["peer"] == f"127.0.0.1:{MAX_FLOWS + 9}"
