"""PacketLab server entry point: TCP/UDP receive + stats + web dashboard.

Usage:
    python -m packetlab.server                 # open http://127.0.0.1:8080 in a browser
    python -m packetlab.server --http stdlib   # swap only the dashboard HTTP for http.server

It also prints a summary to the console every second.
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from . import http_fallback, http_raw
from .control import start_control_server
from .dashboard_core import Dashboard
from .experiment import ExperimentRunner
from .protocol import PROTO_TCP, PROTO_UDP
from .stats import StatsHub
from .tcp_receiver import start_tcp_server
from .udp_receiver import start_udp_server

log = logging.getLogger(__name__)


def format_line(s: dict) -> str:
    def f(v, fmt):
        return "-" if v is None else format(v, fmt)
    line = (
        f"{s['proto'].upper()} recv {s['received']:>6} | lost {s['lost']} ({s['loss_rate']:.1%}) "
        f"| reordered {s['reordered']} | dup {s['duplicates']} "
        f"| latency avg {f(s['latency_avg_ms'], '.2f')} p95 {f(s['latency_p95_ms'], '.2f')}ms "
        f"| jitter {f(s['jitter_ms'], '.3f')}ms | {s['pps']} pps"
    )
    info = s.get("tcp_info")
    if info:
        line += f" | retransmits {info['tx_retransmit_packets']} | cwnd {info['snd_cwnd']}B"
    return line


async def run(host: str, tcp_port: int, udp_port: int, control_port: int,
              http: str = "raw", http_port: int = 8080) -> None:
    hub = StatsHub()
    runner = ExperimentRunner(asyncio.get_running_loop(), host, tcp_port, udp_port, control_port)
    dash = Dashboard(hub, runner)
    if http == "raw":
        raw_server = await http_raw.start(dash, host, http_port)
        stop_http = raw_server.close
    else:
        httpd = http_fallback.start(dash, host, http_port)
        def stop_http():
            httpd.shutdown()
            httpd.server_close()
    control_transport, _ = await start_control_server(hub.record_tcp_info, host, control_port)
    tcp_server = await start_tcp_server(
        lambda pkt, ts, peer: hub.record(PROTO_TCP, pkt, ts, peer), host, tcp_port
    )
    udp_transport, _ = await start_udp_server(
        lambda pkt, ts, peer: hub.record(PROTO_UDP, pkt, ts, peer), host, udp_port
    )
    log.info("Listening: TCP %s:%d, UDP %s:%d, control UDP %s:%d",
             host, tcp_port, host, udp_port, host, control_port)
    log.info("Dashboard (%s HTTP): http://%s:%d", http, host, http_port)
    try:
        async with tcp_server:
            while True:
                await asyncio.sleep(1)
                snap = hub.snapshot()
                for name in ("tcp", "udp"):
                    s = snap[name]
                    if s and s["pps"]:  # print only if something arrived in the last second
                        log.info(format_line(s))
    finally:
        stop_http()
        udp_transport.close()
        control_transport.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="PacketLab server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--tcp-port", type=int, default=9001)
    ap.add_argument("--udp-port", type=int, default=9002)
    ap.add_argument("--control-port", type=int, default=9003)
    ap.add_argument("--http", choices=["raw", "stdlib"], default="raw",
                    help="dashboard HTTP implementation: raw = hand-written (default), stdlib = http.server")
    ap.add_argument("--http-port", type=int, default=8080)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        asyncio.run(run(args.host, args.tcp_port, args.udp_port, args.control_port,
                        args.http, args.http_port))
    except KeyboardInterrupt:
        log.info("Stopped")


if __name__ == "__main__":
    main()
