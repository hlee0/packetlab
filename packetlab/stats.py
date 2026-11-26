"""Per-flow receive statistics: loss, reordering, duplicates, latency, jitter, throughput.

flow = (transport protocol, sender address)
- TCP: one connection is one flow.
- UDP: one sender run uses one socket (= one source port), so the same source address means the same flow.
So when the sender runs again and seq restarts from 0, it is counted as a separate new flow.

The asyncio thread in server.py writes and the dashboard (http.server fallback thread) may read,
so StatsHub is protected by a lock.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from itertools import islice

from . import protocol
from .protocol import Packet

LATENCY_WINDOW = 1000  # number of recent latency samples used for p95
RATE_WINDOW_NS = 1_000_000_000  # throughput is measured over the last 1 second
MAX_FLOWS = 32  # drop old flows so memory does not keep growing
SAMPLE_LIMIT = 20_000  # per-packet (seq, latency) samples kept for the dashboard chart

PROTO_NAMES = {protocol.PROTO_TCP: "tcp", protocol.PROTO_UDP: "udp"}


class FlowStats:
    def __init__(self, proto: int, peer) -> None:
        self.proto = proto
        self.peer = peer
        self.received = 0  # unique packets, excluding duplicates
        self.duplicates = 0
        self.reordered = 0
        self.max_seq = -1
        self.bytes = 0
        self.jitter_ns = 0.0
        self.last_recv_ns: int | None = None
        self._seen: set[int] = set()
        self._latency_sum_ns = 0
        self._recent_latency: deque[int] = deque(maxlen=LATENCY_WINDOW)
        self._last_transit: int | None = None
        self._rate_window: deque[tuple[int, int]] = deque()  # (receive time, byte count)
        self._samples: deque[tuple[int, float]] = deque(maxlen=SAMPLE_LIMIT)  # (seq, latency ms)
        self.sample_total = 0  # samples added so far (including ones pushed out of the deque)

    def add(self, seq: int, send_ts_ns: int, recv_ts_ns: int, nbytes: int) -> None:
        if seq in self._seen:
            # With UDP the network can duplicate a datagram so it arrives twice. For TCP the kernel filters these.
            self.duplicates += 1
            return
        self._seen.add(seq)

        if seq < self.max_seq:
            # A smaller seq arrived after a larger one: reordering.
            # UDP does not guarantee order, so this can happen. The packet fills a hole we had counted as "lost".
            self.reordered += 1
        else:
            self.max_seq = seq

        self.received += 1
        self.bytes += nbytes
        self.last_recv_ns = recv_ts_ns

        transit = recv_ts_ns - send_ts_ns  # one-way latency, since both ends use the same Mac's clock
        self._latency_sum_ns += transit
        self._recent_latency.append(transit)

        # RFC 3550 (RTP) jitter: exponential average (1/16) of |D|, the latency difference of consecutive packets
        if self._last_transit is not None:
            d = abs(transit - self._last_transit)
            self.jitter_ns += (d - self.jitter_ns) / 16
        self._last_transit = transit

        self._rate_window.append((recv_ts_ns, nbytes))
        self._samples.append((seq, round(transit / 1e6, 3)))
        self.sample_total += 1

    @property
    def flow_id(self) -> str:
        return f"{self.peer[0]}:{self.peer[1]}" if self.peer else "?"

    def samples_since(self, n: int) -> list[tuple[int, float]]:
        """Samples added after the n-th one. Ones already pushed out of the deque are skipped."""
        first = self.sample_total - len(self._samples)  # index of the sample at the front of the deque
        return list(islice(self._samples, max(n, first) - first, None))

    @property
    def expected(self) -> int:
        # seq starts at 0 and goes up by 1, so (largest seq seen + 1) packets should have arrived.
        # Limitation: if the very last packets are lost, we never learn they existed, so they are not counted.
        return self.max_seq + 1

    @property
    def lost(self) -> int:
        return self.expected - self.received

    def snapshot(self, now_ns: int) -> dict:
        while self._rate_window and self._rate_window[0][0] < now_ns - RATE_WINDOW_NS:
            self._rate_window.popleft()
        window_bytes = sum(n for _, n in self._rate_window)

        return {
            "proto": PROTO_NAMES[self.proto],
            "peer": self.flow_id if self.peer else None,
            "received": self.received,
            "expected": self.expected,
            "lost": self.lost,
            "loss_rate": self.lost / self.expected if self.expected else 0.0,
            "duplicates": self.duplicates,
            "reordered": self.reordered,
            "max_seq": self.max_seq,
            "bytes": self.bytes,
            "latency_avg_ms": _ms(self._latency_sum_ns / self.received) if self.received else None,
            "latency_p95_ms": _ms(_percentile(self._recent_latency, 0.95)),
            "jitter_ms": _ms(self.jitter_ns),
            "pps": len(self._rate_window),
            "mbps": window_bytes * 8 / 1e6,
            "idle_s": (now_ns - self.last_recv_ns) / 1e9 if self.last_recv_ns else None,
        }


class StatsHub:
    """Holds stats for all flows and shows the 'most recent flow' per protocol on the dashboard."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flows: dict[tuple, FlowStats] = {}
        self._latest: dict[int, tuple] = {}
        self._tcp_info: dict[tuple, dict] = {}  # TCP flow sender address -> kernel counters reported by the sender

    def record(self, transport_proto: int, pkt: Packet, recv_ts_ns: int, peer) -> None:
        # Classify by the socket the packet actually arrived on (transport_proto), not the header's proto field.
        key = (transport_proto, peer)
        with self._lock:
            flow = self._flows.get(key)
            if flow is None:
                flow = self._flows[key] = FlowStats(transport_proto, peer)
                self._evict_old()
            self._latest[transport_proto] = key
            flow.add(pkt.seq, pkt.send_ts_ns, recv_ts_ns, protocol.HEADER_SIZE + len(pkt.payload))

    def record_tcp_info(self, peer: tuple, info: dict) -> None:
        """Store TCP kernel counters sent by the sender over the control channel (cumulative, so the latest overwrites)."""
        with self._lock:
            self._tcp_info.pop(peer, None)
            self._tcp_info[peer] = info  # re-insert so it becomes the newest entry in dict order
            while len(self._tcp_info) > MAX_FLOWS:
                del self._tcp_info[next(iter(self._tcp_info))]

    def snapshot(self, now_ns: int | None = None) -> dict:
        now = time.time_ns() if now_ns is None else now_ns
        with self._lock:
            out = {"flows": len(self._flows)}
            for proto, name in PROTO_NAMES.items():
                key = self._latest.get(proto)
                out[name] = self._flows[key].snapshot(now) if key else None
            if out["tcp"] is not None:
                info = self._tcp_info.get(self._latest[protocol.PROTO_TCP][1])
                out["tcp"]["tcp_info"] = dict(info) if info else None
            return out

    def samples(self, name: str, flow_id: str | None, since: int) -> tuple[str | None, int, list]:
        """Return samples after the `since`-th one from the most recent flow of protocol `name`.

        If the flow changed (different flow_id), start from the beginning. Returns (flow id, sample total, samples)
        """
        proto = {v: k for k, v in PROTO_NAMES.items()}[name]
        with self._lock:
            key = self._latest.get(proto)
            if key is None:
                return None, 0, []
            flow = self._flows[key]
            if flow.flow_id != flow_id:
                since = 0
            return flow.flow_id, flow.sample_total, flow.samples_since(since)

    def _evict_old(self) -> None:
        latest = set(self._latest.values())
        for key in list(self._flows):  # dicts keep insertion order, so the front holds the oldest flows
            if len(self._flows) <= MAX_FLOWS:
                break
            if key not in latest:
                del self._flows[key]
                if key[0] == protocol.PROTO_TCP:
                    self._tcp_info.pop(key[1], None)


def _percentile(values, q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[max(0, math.ceil(q * len(s)) - 1)]  # nearest-rank method


def _ms(ns: float | None) -> float | None:
    return None if ns is None else ns / 1e6
