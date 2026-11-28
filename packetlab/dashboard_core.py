"""Dashboard logic: the part that does not depend on how HTTP is carried (raw / http.server).

- handle(): (method, path, headers, body) -> Response. Owns the routing table and static file loading.
- SseStream: builds the SSE messages for one client.
  Each client has its own cursor ("which samples were already sent"), so only new samples are sent.

http_raw.py and http_fallback.py both use this module the same way, so only the transport is swapped.
"""

from __future__ import annotations

import json
import platform
from dataclasses import dataclass
from pathlib import Path

from . import experiment, tcpinfo

ROOT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT_DIR / "web"
RESULTS_DIR = ROOT_DIR / "results"
# URL -> file. Only this fixed list is served, so path tricks like "/../../etc/passwd" do not work.
STATIC = {
    "/": (WEB_DIR / "index.html", "text/html; charset=utf-8"),
    "/index.html": (WEB_DIR / "index.html", "text/html; charset=utf-8"),
    "/app.js": (WEB_DIR / "app.js", "text/javascript; charset=utf-8"),
    # measurements recorded on the author's Mac with real kernel loss injection (packetlab/matrix.py)
    "/recorded.json": (RESULTS_DIR / "recorded.json", "application/json; charset=utf-8"),
}
SSE_PATH = "/events"
SSE_INTERVAL_S = 0.25
MAX_BODY = 4096
REASONS = {
    200: "OK", 202: "Accepted", 400: "Bad Request", 404: "Not Found",
    405: "Method Not Allowed", 409: "Conflict", 413: "Payload Too Large",
    415: "Unsupported Media Type", 500: "Internal Server Error",
}


@dataclass
class Response:
    status: int
    content_type: str
    body: bytes

    @property
    def reason(self) -> str:
        return REASONS.get(self.status, "Unknown")


def json_response(status: int, obj) -> Response:
    return Response(status, "application/json; charset=utf-8",
                    json.dumps(obj, ensure_ascii=False).encode())


def _path(target: str) -> str:
    return target.split("?", 1)[0]


class Dashboard:
    def __init__(self, hub, runner: experiment.ExperimentRunner | None = None) -> None:
        self.hub = hub
        self.runner = runner
        # Sent to the browser so it can show "N/A" instead of a missing retransmit counter
        self.platform = {"os": platform.system() or "unknown", "tcp_info": tcpinfo.SUPPORTED}

    def is_sse(self, method: str, target: str) -> bool:
        return method == "GET" and _path(target) == SSE_PATH

    def open_stream(self) -> "SseStream":
        return SseStream(self.hub, self.runner, self.platform)

    def handle(self, method: str, target: str, headers: dict, body: bytes) -> Response:
        """Header keys must be lowercase (HTTP header names are case-insensitive)."""
        path = _path(target)
        if path in STATIC:
            if method != "GET":
                return json_response(405, {"error": "only GET is allowed"})
            file, ctype = STATIC[path]
            try:
                return Response(200, ctype, file.read_bytes())
            except FileNotFoundError:
                return json_response(404, {"error": f"{file.name} not found"})
        if path == "/api/stats":
            if method != "GET":
                return json_response(405, {"error": "only GET is allowed"})
            return json_response(200, self.hub.snapshot())
        if path == "/api/samples":
            # all per-packet (seq, latency ms) samples of the latest flows; used by matrix.py
            if method != "GET":
                return json_response(405, {"error": "only GET is allowed"})
            out = {}
            for name in ("tcp", "udp"):
                flow, _, points = self.hub.samples(name, None, 0)
                out[name] = {"flow": flow, "points": points}
            return json_response(200, out)
        if path == "/api/run" and self.runner is not None:
            if method == "GET":
                return json_response(200, self.runner.status())
            if method == "POST":
                return self._start_run(headers, body)
            return json_response(405, {"error": "only GET or POST is allowed"})
        if path == "/api/stop" and self.runner is not None:
            if method != "POST":
                return json_response(405, {"error": "only POST is allowed"})
            if not _is_json(headers):
                return json_response(415, {"error": "Content-Type must be application/json"})
            if not self.runner.request_stop():
                return json_response(409, {"error": "no experiment is running"})
            return json_response(200, {"ok": True})
        return json_response(404, {"error": "not found"})

    def _start_run(self, headers: dict, body: bytes) -> Response:
        if not _is_json(headers):
            # Security: a <form> on another site cannot send application/json (CSRF protection)
            return json_response(415, {"error": "Content-Type must be application/json"})
        if len(body) > MAX_BODY:
            return json_response(413, {"error": "body too large"})
        try:
            params = experiment.parse_params(json.loads(body or b"{}"))
        except ValueError as e:
            return json_response(400, {"error": str(e)})
        if not self.runner.request_start(params):
            return json_response(409, {"error": "an experiment is already running"})
        return json_response(202, {"ok": True, "params": params})


def _is_json(headers: dict) -> bool:
    return headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"


class SseStream:
    """SSE message format: 'data: <JSON>\\n\\n'. The blank line (\\n\\n) marks the end of one message."""

    def __init__(self, hub, runner=None, platform_info: dict | None = None) -> None:
        self.hub = hub
        self.runner = runner
        self.platform = platform_info
        self._cursors: dict[str, tuple[str | None, int]] = {"tcp": (None, 0), "udp": (None, 0)}

    def first_message(self) -> bytes:
        # retry: if the connection drops, the browser (EventSource) reconnects automatically after 2 s
        return b"retry: 2000\n\n"

    def next_message(self) -> bytes:
        series = {}
        for name, (flow_id, sent) in self._cursors.items():
            new_id, total, points = self.hub.samples(name, flow_id, sent)
            # when the flow changes (new experiment), send reset so the browser clears the chart
            series[name] = {"flow": new_id, "reset": new_id != flow_id, "points": points}
            self._cursors[name] = (new_id, total)
        msg = {
            "stats": self.hub.snapshot(),
            "series": series,
            "run": self.runner.status() if self.runner else None,
            "platform": self.platform,
        }
        return b"data: " + json.dumps(msg, separators=(",", ":")).encode() + b"\n\n"
