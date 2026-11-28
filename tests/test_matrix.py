"""The experiment matrix pipeline, without sudo: dry run against a real server, plus the parsers."""

import csv
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

from packetlab import matrix, report
from test_cli import _free_ports

NETSTAT_BEFORE = """tcp:
\t1000 packets sent
\t\t900 data packets (90000 bytes)
\t\t1 data packet (118 bytes) retransmitted
\t\t5 window update packets
\t50 packets received
\t\t5 window update packets
"""
NETSTAT_AFTER = """tcp:
\t2096 packets sent
\t\t1996 data packets (190000 bytes)
\t\t97 data packets (11446 bytes) retransmitted
\t\t5 window update packets
\t60 packets received
\t\t7 window update packets
"""


def test_netstat_parser_normalizes_plurals_and_keeps_sections():
    before = matrix.netstat_counters(NETSTAT_BEFORE)
    after = matrix.netstat_counters(NETSTAT_AFTER)
    delta = matrix.counter_delta(before, after)
    # "1 data packet (118 bytes)" and "97 data packets (...)" must be the same counter
    assert matrix.netstat_retransmitted(delta) == 96
    # the same wording under "sent" and "received" stays separate
    assert delta["packet received > window update packet"] == 2
    assert "packet sent > window update packet" not in delta


def test_matrix_dry_run_writes_results(tmp_path):
    tcp, udp, ctrl, web = _free_ports(4)
    proc = subprocess.Popen(
        [sys.executable, "-m", "packetlab", "--no-browser", "--tcp-port", str(tcp), "--udp-port", str(udp),
         "--control-port", str(ctrl), "--http-port", str(web)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        api = matrix.Api(port=web)
        deadline = time.monotonic() + 60  # CI machines can be slow to start Python
        while not api.reachable():
            assert time.monotonic() < deadline, "server did not start"
            time.sleep(0.1)
        params = {"proto": "both", "count": 50, "rate": 0, "size": 10}
        data = matrix.run_matrix(api, [0.0, 0.05], [0, 50], 2, params, dry_run=True, log=lambda s: None)
    finally:
        proc.terminate()
        proc.wait(timeout=10)

    paths = matrix.write_outputs(data, tmp_path)
    names = {p.name for p in paths}
    assert {"recorded.json", "matrix.csv", "summary.md", "chart_lost_vs_retransmitted.svg",
            "chart_p95_latency.svg", "chart_latency_per_packet.svg"} <= names

    rows = list(csv.DictReader((tmp_path / "matrix.csv").open()))
    assert len(rows) == 2 * 2 * 2  # 2 losses x 2 delays x 2 repeats
    assert all(r["tcp_received"] == "50" and r["udp_sent"] == "50" for r in rows)
    assert len(data["conditions"]) == 4 and all(c["samples"]["tcp"] for c in data["conditions"])

    for p in paths:
        if p.suffix == ".svg":
            ET.parse(p)  # well-formed XML
    table = (tmp_path / "summary.md").read_text()
    assert table.count("\n| ") == 1 + 4  # header + one row per condition


def test_report_handles_missing_counters():
    """On an OS without TCP counters the retransmit columns are empty, not a crash."""
    run = {k: None for k in matrix.CSV_FIELDS}
    run.update(loss_pct=5, delay_ms=0, repeat=1, udp_lost=3, udp_loss_pct=3.0)
    cond = {"loss_pct": 5, "delay_ms": 0, "runs": [run], "samples": {"tcp": [[0, 1.0]], "udp": [[0, 1.0]]}}
    s = report.condition_summary(cond)
    assert s["tcp_retx"] is None and s["udp_lost"] == 3
    data = {"recorded_at": "x", "system": "x", "method": "x", "conditions": [cond],
            "params": {"count": 1, "rate": 1, "size": 1, "repeats": 1}}
    assert "| 5% | 0 ms |" in report.summary_markdown(data)
