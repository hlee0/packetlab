"""흐름(flow)별 수신 통계: 손실, 순서 뒤바뀜, 중복, 지연, 지터, 처리량.

흐름 = (전송 프로토콜, 송신자 주소)
- TCP: 연결 하나가 흐름 하나다.
- UDP: sender 실행 한 번이 소켓 하나(= 출발 포트 하나)를 쓰므로, 출발 주소가 같으면 같은 흐름으로 본다.
그래서 sender를 다시 실행하면 seq가 0부터 다시 시작해도 새 흐름으로 따로 집계된다.

server.py의 asyncio 스레드가 쓰고, 나중에 대시보드(http.server fallback 스레드)가 읽을 수 있으므로
StatsHub는 락으로 보호한다.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from itertools import islice

from . import protocol
from .protocol import Packet

LATENCY_WINDOW = 1000  # p95 계산에 쓰는 최근 지연 샘플 수
RATE_WINDOW_NS = 1_000_000_000  # 처리량은 최근 1초 기준
MAX_FLOWS = 32  # 오래된 흐름은 버려서 메모리가 계속 늘지 않게 한다
SAMPLE_LIMIT = 20_000  # 대시보드 그래프용으로 보관하는 패킷별 (seq, 지연) 샘플 수

PROTO_NAMES = {protocol.PROTO_TCP: "tcp", protocol.PROTO_UDP: "udp"}


class FlowStats:
    def __init__(self, proto: int, peer) -> None:
        self.proto = proto
        self.peer = peer
        self.received = 0  # 중복을 뺀 고유 패킷 수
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
        self._rate_window: deque[tuple[int, int]] = deque()  # (수신 시각, 바이트 수)
        self._samples: deque[tuple[int, float]] = deque(maxlen=SAMPLE_LIMIT)  # (seq, 지연 ms)
        self.sample_total = 0  # 지금까지 넣은 샘플 수 (deque에서 밀려난 것 포함)

    def add(self, seq: int, send_ts_ns: int, recv_ts_ns: int, nbytes: int) -> None:
        if seq in self._seen:
            # UDP는 네트워크에서 같은 데이터그램이 복제되어 두 번 올 수 있다. TCP는 커널이 걸러 준다.
            self.duplicates += 1
            return
        self._seen.add(seq)

        if seq < self.max_seq:
            # 이미 더 큰 seq를 받은 뒤에 작은 seq가 도착: 순서 뒤바뀜.
            # UDP는 순서를 보장하지 않으므로 일어날 수 있다. 이 패킷은 앞서 "손실"로 셌던 구멍을 메운다.
            self.reordered += 1
        else:
            self.max_seq = seq

        self.received += 1
        self.bytes += nbytes
        self.last_recv_ns = recv_ts_ns

        transit = recv_ts_ns - send_ts_ns  # 같은 맥의 시계를 쓰므로 단방향 지연
        self._latency_sum_ns += transit
        self._recent_latency.append(transit)

        # RFC 3550(RTP) 지터: 연속으로 도착한 두 패킷의 지연 차이 |D|를 지수 평균(1/16)한 값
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
        """n번째 이후에 들어온 샘플들. 이미 deque에서 밀려난 것은 건너뛴다."""
        first = self.sample_total - len(self._samples)  # deque 맨 앞 샘플의 번호
        return list(islice(self._samples, max(n, first) - first, None))

    @property
    def expected(self) -> int:
        # seq는 0부터 1씩 늘어나므로, 지금까지 본 가장 큰 seq + 1개가 왔어야 한다.
        # 한계: 맨 끝 패킷들이 유실되면 그 존재를 알 수 없어서 손실로 세지 못한다.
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
    """모든 흐름의 통계를 모아 두고, 프로토콜별 '가장 최근 흐름'을 대시보드에 보여 준다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flows: dict[tuple, FlowStats] = {}
        self._latest: dict[int, tuple] = {}
        self._tcp_info: dict[tuple, dict] = {}  # TCP 흐름의 송신자 주소 -> sender가 보고한 커널 카운터

    def record(self, transport_proto: int, pkt: Packet, recv_ts_ns: int, peer) -> None:
        # 헤더의 proto 필드가 아니라, 실제로 받은 소켓의 종류(transport_proto)로 분류한다.
        key = (transport_proto, peer)
        with self._lock:
            flow = self._flows.get(key)
            if flow is None:
                flow = self._flows[key] = FlowStats(transport_proto, peer)
                self._evict_old()
            self._latest[transport_proto] = key
            flow.add(pkt.seq, pkt.send_ts_ns, recv_ts_ns, protocol.HEADER_SIZE + len(pkt.payload))

    def record_tcp_info(self, peer: tuple, info: dict) -> None:
        """sender가 제어 채널로 보낸 TCP 커널 카운터를 저장한다 (누적값이라 최신 값으로 덮어씀)."""
        with self._lock:
            self._tcp_info.pop(peer, None)
            self._tcp_info[peer] = info  # 다시 넣어서 dict 순서상 가장 최근 항목이 되게 함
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
        """프로토콜(name)의 최근 흐름에서 since번째 이후 샘플을 돌려준다.

        흐름이 바뀌었으면(flow_id가 다르면) 처음부터 돌려준다. 반환값: (흐름 id, 샘플 총수, 샘플들)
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
        for key in list(self._flows):  # dict는 넣은 순서를 유지하므로 앞쪽이 오래된 흐름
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
    return s[max(0, math.ceil(q * len(s)) - 1)]  # nearest-rank 방식


def _ms(ns: float | None) -> float | None:
    return None if ns is None else ns / 1e6
