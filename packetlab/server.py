"""PacketLab 서버 진입점.

사용 예:
    python -m packetlab.server

마일스톤 2에서는 TCP 수신만 하고, 1초마다 콘솔에 간단한 요약을 찍는다.
UDP 수신은 마일스톤 3, stats.py는 마일스톤 3, 대시보드는 마일스톤 5에서 붙인다.
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from .protocol import Packet
from .tcp_receiver import start_tcp_server

log = logging.getLogger(__name__)


class ConsoleCounter:
    """임시 집계기. 마일스톤 3에서 stats.py로 바뀐다."""

    def __init__(self) -> None:
        self.received = 0
        self.out_of_order = 0
        self.last_seq = -1
        self._latency_sum_ns = 0
        self._window = 0

    def on_packet(self, pkt: Packet, recv_ts_ns: int) -> None:
        # 새 송신자가 seq 0부터 다시 보내기 시작하면 순서 검사를 초기화한다.
        if pkt.seq == 0:
            self.last_seq = -1
        if pkt.seq != self.last_seq + 1:
            self.out_of_order += 1  # TCP에서는 0이어야 정상
        self.last_seq = pkt.seq
        self.received += 1
        # 송신과 수신이 같은 맥이라 시계가 같으므로, 두 시각의 차이가 곧 단방향 지연이다.
        self._latency_sum_ns += recv_ts_ns - pkt.send_ts_ns
        self._window += 1

    def report(self) -> None:
        if self._window:
            avg_ms = self._latency_sum_ns / self._window / 1e6
            log.info(
                "TCP 수신 누적 %d개 | 최근 1초 %d개, 평균 지연 %.3fms | 마지막 seq %d | 순서 이상 %d",
                self.received, self._window, avg_ms, self.last_seq, self.out_of_order,
            )
        self._latency_sum_ns = 0
        self._window = 0


async def run(host: str, tcp_port: int) -> None:
    counter = ConsoleCounter()
    server = await start_tcp_server(counter.on_packet, host, tcp_port)
    log.info("TCP 수신 대기: %s:%d", host, tcp_port)
    async with server:
        while True:
            await asyncio.sleep(1)
            counter.report()


def main() -> None:
    ap = argparse.ArgumentParser(description="PacketLab 서버")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--tcp-port", type=int, default=9001)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        asyncio.run(run(args.host, args.tcp_port))
    except KeyboardInterrupt:
        log.info("종료")


if __name__ == "__main__":
    main()
