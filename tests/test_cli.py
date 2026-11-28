"""End-to-end: `python -m packetlab` starts on this OS and an experiment runs through the HTTP API.

This is the check that matters for anyone who downloads the repo, so it runs on every OS in CI.
"""

import json
import socket
import subprocess
import sys
import time
import urllib.request

import pytest


def _free_ports(n):
    socks = []
    for _ in range(n):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)  # free for UDP ...
        s.bind(("127.0.0.1", 0))
        socks.append(s)
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


def _get(url):
    with urllib.request.urlopen(url, timeout=2) as r:
        return json.loads(r.read())


def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=2) as r:
        return json.loads(r.read())


@pytest.mark.parametrize("http", ["raw", "stdlib"])
def test_python_m_packetlab_runs_an_experiment(http):
    tcp, udp, ctrl, web = _free_ports(4)
    proc = subprocess.Popen(
        [sys.executable, "-m", "packetlab", "--no-browser", "--http", http,
         "--tcp-port", str(tcp), "--udp-port", str(udp),
         "--control-port", str(ctrl), "--http-port", str(web)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{web}"
    try:
        deadline = time.monotonic() + 60  # CI machines can be slow to start Python
        while True:
            try:
                _get(base + "/api/stats")
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    out = proc.stdout.read().decode(errors="replace") if proc.poll() is not None else ""
                    pytest.fail(f"server did not start: {out}")
                time.sleep(0.1)

        assert _post(base + "/api/run", {"proto": "both", "count": 100, "rate": 0})["ok"]
        deadline = time.monotonic() + 20
        while _get(base + "/api/run")["state"] == "running":
            assert time.monotonic() < deadline, "experiment did not finish"
            time.sleep(0.1)
        time.sleep(0.3)  # let the last control report arrive
        assert _get(base + "/api/run")["state"] == "done"
        stats = _get(base + "/api/stats")
        assert stats["tcp"]["received"] == 100
        assert stats["udp"]["received"] > 0  # loopback without injected loss: normally all 100
    finally:
        proc.terminate()
        proc.wait(timeout=10)
