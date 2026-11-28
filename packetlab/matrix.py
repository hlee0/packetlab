"""Experiment matrix: run every loss x delay condition once (or several times) and record the results.

Usage on macOS (loss injection needs root, so this is the one command that uses sudo):

    sudo python3 -m packetlab.matrix

For every condition it
  1) turns on kernel loss/delay injection with scripts/netem_on.sh (dummynet, see DESIGN.md section 5),
  2) asks the running PacketLab server to send TCP and UDP side by side (POST /api/run),
  3) waits until the experiment is done, then reads /api/stats and /api/samples,
  4) reads the system TCP counters (`netstat -s -p tcp`) before and after, as a cross-check.
At the end, and also on Ctrl+C or an error, scripts/netem_off.sh restores the original pf state.

If no server is running on port 8080 it starts one itself, as the normal (non-root) user.
Results go to results/: recorded.json (also shown in the dashboard's "Recorded results" view),
matrix.csv, and the summary table and charts made by packetlab/report.py.

`--dry-run` skips loss injection and netstat, so the whole pipeline can be tried on any OS without sudo.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import re
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import report

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
DEFAULT_OUT = ROOT / "results"
LOSSES = (0.0, 0.01, 0.05, 0.10)
DELAYS_MS = (0, 50)

CSV_FIELDS = [
    "loss_pct", "delay_ms", "repeat",
    "tcp_received", "tcp_lost", "tcp_retransmits", "tcp_segments_sent", "tcp_retransmit_bytes",
    "tcp_avg_ms", "tcp_p95_ms", "tcp_jitter_ms",
    "udp_sent", "udp_received", "udp_lost", "udp_loss_pct", "udp_avg_ms", "udp_p95_ms", "udp_jitter_ms",
    "netstat_retransmitted", "elapsed_s",
]


# --- a tiny HTTP client over a plain TCP socket ---------------------------------

def http_json(host: str, port: int, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    """Send one HTTP request and return (status, JSON body).

    The server answers with Connection: close, so the response ends when the server closes the
    TCP connection (we read until EOF). The same framing rules as in http_raw.py, from the client side.
    """
    data = json.dumps(body).encode() if body is not None else b""
    head = f"{method} {path} HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n"
    if body is not None:
        head += f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n"
    with socket.create_connection((host, port), timeout=10) as s:
        s.sendall(head.encode() + b"\r\n" + data)
        chunks = []
        while chunk := s.recv(65536):
            chunks.append(chunk)
    raw = b"".join(chunks)
    header, _, payload = raw.partition(b"\r\n\r\n")
    status = int(header.split(b" ", 2)[1])
    return status, json.loads(payload) if payload else {}


class Api:
    def __init__(self, host: str = "127.0.0.1", port: int = 8080) -> None:
        self.host, self.port = host, port

    def reachable(self) -> bool:
        try:
            return http_json(self.host, self.port, "GET", "/api/run")[0] == 200
        except OSError:
            return False

    def get(self, path: str) -> dict:
        status, body = http_json(self.host, self.port, "GET", path)
        if status != 200:
            raise RuntimeError(f"GET {path} -> {status} {body}")
        return body

    def run(self, params: dict, timeout: float) -> dict:
        status, body = http_json(self.host, self.port, "POST", "/api/run", params)
        if status != 202:
            raise RuntimeError(f"could not start experiment: {status} {body}")
        deadline = time.monotonic() + timeout
        while (state := self.get("/api/run"))["state"] == "running":
            if time.monotonic() > deadline:
                http_json(self.host, self.port, "POST", "/api/stop", {})
                raise RuntimeError(f"experiment did not finish within {timeout:.0f} s")
            time.sleep(0.2)
        if state["state"] != "done":
            raise RuntimeError(f"experiment ended with state {state['state']}: {state.get('error')}")
        time.sleep(0.5)  # let the sender's final TCP counter report arrive over the control channel
        return state


# --- system TCP counters (cross-check) -------------------------------------------

def netstat_counters(text: str | None = None) -> dict[str, int]:
    """Parse `netstat -s -p tcp` into {normalized line: number}.

    netstat switches between "packet" and "packets" depending on the number, so numbers become "#"
    and plural "s" is dropped; lines also keep their parent line as context, because the same
    wording ("window update packet") appears under both "sent" and "received".
    """
    out = text if text is not None else subprocess.run(
        ["netstat", "-s", "-p", "tcp"], capture_output=True, text=True, check=True).stdout
    counters: dict[str, int] = {}
    section = ""
    for line in out.splitlines():
        m = re.match(r"^(\t+)(\d+) (.*)$", line)
        if not m:
            continue
        key = re.sub(r"s\b", "", re.sub(r"\d+", "#", m.group(3)))
        if len(m.group(1)) == 1:
            section = key
        counters[f"{section} > {key}" if len(m.group(1)) > 1 else key] = int(m.group(2))
    return counters


def counter_delta(before: dict, after: dict) -> dict[str, int]:
    return {k: after[k] - before.get(k, 0) for k in after if after[k] != before.get(k, 0)}


def netstat_retransmitted(delta: dict[str, int]) -> int:
    for key, value in delta.items():
        if key.endswith("data packet (# byte) retransmitted"):
            return value
    return 0  # the line did not change: nothing was retransmitted


# --- loss injection ----------------------------------------------------------------

def netem(script: str, *args: str) -> None:
    subprocess.run([str(SCRIPTS / script), *args], check=True, stdout=subprocess.DEVNULL)


# --- the matrix ---------------------------------------------------------------------

def summarize(loss: float, delay: int, repeat: int, state: dict, stats: dict, netstat: int | None) -> dict:
    tcp, udp = stats["tcp"] or {}, stats["udp"] or {}
    info = tcp.get("tcp_info") or {}
    udp_sent = state["result"].get("udp_sent", 0)
    udp_received = udp.get("received", 0)
    # We know exactly how many UDP packets were sent, which is better than the receiver's estimate
    # (the receiver cannot see losses at the very end of the stream).
    udp_lost = udp_sent - udp_received

    def r(v, n=3):
        return None if v is None else round(v, n)

    return {
        "loss_pct": round(loss * 100, 2), "delay_ms": delay, "repeat": repeat,
        "tcp_received": tcp.get("received"), "tcp_lost": tcp.get("lost"),
        "tcp_retransmits": info.get("tx_retransmit_packets"),
        "tcp_segments_sent": info.get("tx_packets"),
        "tcp_retransmit_bytes": info.get("tx_retransmit_bytes"),
        "tcp_avg_ms": r(tcp.get("latency_avg_ms")), "tcp_p95_ms": r(tcp.get("latency_p95_ms")),
        "tcp_jitter_ms": r(tcp.get("jitter_ms")),
        "udp_sent": udp_sent, "udp_received": udp_received, "udp_lost": udp_lost,
        "udp_loss_pct": round(100 * udp_lost / udp_sent, 2) if udp_sent else None,
        "udp_avg_ms": r(udp.get("latency_avg_ms")), "udp_p95_ms": r(udp.get("latency_p95_ms")),
        "udp_jitter_ms": r(udp.get("jitter_ms")),
        "netstat_retransmitted": netstat, "elapsed_s": state.get("elapsed_s"),
    }


def run_matrix(api: Api, losses, delays, repeats: int, params: dict, dry_run: bool = False,
               log=print) -> dict:
    conditions = [(loss, delay) for delay in delays for loss in losses]
    total = len(conditions) * repeats
    timeout = params["count"] / max(params["rate"], 1) + 60
    data = {
        "recorded_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "system": f"{'macOS' if sys.platform == 'darwin' else platform.system()} "
                  f"{platform.mac_ver()[0] or platform.release()} "
                  f"({platform.machine()}), Python {platform.python_version()}",
        "method": "none (dry run)" if dry_run else
                  "macOS dummynet via pf sub-anchor; loss and delay on packets to the data ports only",
        "params": {**params, "repeats": repeats},
        "conditions": [],
    }
    n = 0
    try:
        for loss, delay in conditions:
            if not dry_run:
                netem("netem_on.sh", "--loss", str(loss), "--delay", str(delay))
            cond = {"loss_pct": round(loss * 100, 2), "delay_ms": delay, "runs": [], "samples": None}
            for rep in range(1, repeats + 1):
                n += 1
                before = None if dry_run else netstat_counters()
                state = api.run(params, timeout)
                stats = api.get("/api/stats")
                delta = None if dry_run else counter_delta(before, netstat_counters())
                row = summarize(loss, delay, rep, state, stats, None if delta is None else netstat_retransmitted(delta))
                cond["runs"].append({**row, "netstat_delta": delta})
                if rep == 1:  # keep the per-packet latency of one run per condition for the chart
                    s = api.get("/api/samples")
                    cond["samples"] = {k: s[k]["points"] for k in ("tcp", "udp")}
                log(f"[{n}/{total}] loss {row['loss_pct']:g}% delay {delay}ms run {rep}: "
                    f"UDP lost {row['udp_lost']} ({row['udp_loss_pct']}%), "
                    f"TCP retransmits {row['tcp_retransmits']}, "
                    f"p95 TCP {row['tcp_p95_ms']} ms / UDP {row['udp_p95_ms']} ms")
            data["conditions"].append(cond)
    finally:
        if not dry_run:
            netem("netem_off.sh")  # always restore pf, even after Ctrl+C or an error
    return data


def write_outputs(data: dict, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    recorded = out_dir / "recorded.json"
    recorded.write_text(json.dumps(data, separators=(",", ":")))
    rows = [{k: run[k] for k in CSV_FIELDS} for c in data["conditions"] for run in c["runs"]]
    csv_path = out_dir / "matrix.csv"
    with csv_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)
    return [out_dir, recorded, csv_path, *report.generate(data, out_dir)]


# --- CLI ------------------------------------------------------------------------------

def _start_server_as_user() -> subprocess.Popen:
    """Start `python -m packetlab` as the user who ran sudo, so the web server never runs as root."""
    cmd = [sys.executable, "-m", "packetlab", "--no-browser"]
    user = os.environ.get("SUDO_USER")
    if os.geteuid() == 0 and user:
        cmd = ["sudo", "-u", user, *cmd]
    return subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _give_back_to_user(paths: list[Path]) -> None:
    """Files written under sudo belong to root; hand them back to the real user."""
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if uid and gid:
        for p in paths:
            os.chown(p, int(uid), int(gid))


def _floats(s: str) -> list[float]:
    return [float(x) for x in s.split(",")]


def main() -> None:
    ap = argparse.ArgumentParser(description="Run the loss x delay experiment matrix (macOS, needs sudo)")
    ap.add_argument("--losses", type=_floats, default=list(LOSSES), help="loss rates 0..1, comma-separated")
    ap.add_argument("--delays", type=lambda s: [int(x) for x in s.split(",")], default=list(DELAYS_MS),
                    help="added delays in ms, comma-separated")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--count", type=int, default=1000)
    ap.add_argument("--rate", type=float, default=100)
    ap.add_argument("--size", type=int, default=100)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--http-port", type=int, default=8080)
    ap.add_argument("--dry-run", action="store_true", help="no loss injection or netstat (any OS, no sudo)")
    args = ap.parse_args()

    if not args.dry_run:
        if sys.platform != "darwin":
            sys.exit("Kernel loss injection is implemented for macOS only. Use --dry-run elsewhere.")
        if os.geteuid() != 0:
            sys.exit("Loss injection needs root. Run: sudo python3 -m packetlab.matrix")

    api = Api(port=args.http_port)
    server = None
    if not api.reachable():
        if args.http_port != 8080:
            sys.exit(f"No PacketLab server on port {args.http_port}.")
        print("Starting the PacketLab server (open http://127.0.0.1:8080 to watch)...")
        server = _start_server_as_user()
        for _ in range(100):
            if api.reachable():
                break
            time.sleep(0.1)
        else:
            server.terminate()
            sys.exit("The server did not start.")

    try:
        api.get("/api/samples")
    except RuntimeError:
        sys.exit("The PacketLab server that is running is an older version. "
                 "Stop it (Ctrl+C) and run this command again.")

    params = {"proto": "both", "count": args.count, "rate": args.rate, "size": args.size}
    n = len(args.losses) * len(args.delays) * args.repeats
    print(f"{n} runs of {args.count} packets at {args.rate:g}/s, about "
          f"{n * (args.count / args.rate + 2) / 60:.0f} minutes. Ctrl+C stops and restores pf.")
    try:
        data = run_matrix(api, args.losses, args.delays, args.repeats, params, args.dry_run)
    except KeyboardInterrupt:
        sys.exit("\nStopped. Loss injection was turned off.")
    finally:
        if server:
            server.terminate()
    paths = write_outputs(data, args.out)
    _give_back_to_user(paths)
    print(f"Done. Results in {args.out}")


if __name__ == "__main__":
    main()
