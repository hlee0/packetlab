"""PacketLab 서버 진입점: TCP/UDP 수신 + 통계 집계.

사용 예:
    python -m packetlab.server

지금은 1초마다 콘솔에 요약을 찍는다. 대시보드(HTTP/SSE)는 마일스톤 5에서 붙인다.
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from .control import start_control_server
from .protocol import PROTO_TCP, PROTO_UDP
from .stats import StatsHub
from .tcp_receiver import start_tcp_server
from .udp_receiver import start_udp_server

log = logging.getLogger(__name__)


def format_line(s: dict) -> str:
    def f(v, fmt):
        return "-" if v is None else format(v, fmt)
    line = (
        f"{s['proto'].upper()} 수신 {s['received']:>6} | 손실 {s['lost']} ({s['loss_rate']:.1%}) "
        f"| 순서뒤바뀜 {s['reordered']} | 중복 {s['duplicates']} "
        f"| 지연 avg {f(s['latency_avg_ms'], '.2f')} p95 {f(s['latency_p95_ms'], '.2f')}ms "
        f"| 지터 {f(s['jitter_ms'], '.3f')}ms | {s['pps']} pps"
    )
    info = s.get("tcp_info")
    if info:
        line += f" | 재전송 {info['tx_retransmit_packets']} | cwnd {info['snd_cwnd']}B"
    return line


async def run(host: str, tcp_port: int, udp_port: int, control_port: int) -> None:
    hub = StatsHub()
    control_transport, _ = await start_control_server(hub.record_tcp_info, host, control_port)
    tcp_server = await start_tcp_server(
        lambda pkt, ts, peer: hub.record(PROTO_TCP, pkt, ts, peer), host, tcp_port
    )
    udp_transport, _ = await start_udp_server(
        lambda pkt, ts, peer: hub.record(PROTO_UDP, pkt, ts, peer), host, udp_port
    )
    log.info("수신 대기: TCP %s:%d, UDP %s:%d, 제어 UDP %s:%d",
             host, tcp_port, host, udp_port, host, control_port)
    try:
        async with tcp_server:
            while True:
                await asyncio.sleep(1)
                snap = hub.snapshot()
                for name in ("tcp", "udp"):
                    s = snap[name]
                    if s and s["pps"]:  # 최근 1초 동안 받은 게 있을 때만 출력
                        log.info(format_line(s))
    finally:
        udp_transport.close()
        control_transport.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="PacketLab 서버")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--tcp-port", type=int, default=9001)
    ap.add_argument("--udp-port", type=int, default=9002)
    ap.add_argument("--control-port", type=int, default=9003)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        asyncio.run(run(args.host, args.tcp_port, args.udp_port, args.control_port))
    except KeyboardInterrupt:
        log.info("종료")


if __name__ == "__main__":
    main()
