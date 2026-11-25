"""대시보드 로직: HTTP를 어떻게 주고받는지(raw / http.server)와 무관한 부분.

- handle(): (메서드, 경로, 헤더, 본문) → Response. 라우팅 표와 정적 파일 로딩을 담당한다.
- SseStream: 클라이언트 하나에 보낼 SSE 메시지를 만든다.
  클라이언트마다 "어디까지 샘플을 보냈는지" 커서를 따로 기억해서, 새로 생긴 샘플만 보낸다.

http_raw.py와 http_fallback.py는 이 모듈을 똑같이 사용하므로, 전송 방식만 갈아끼울 수 있다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from . import experiment

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
# URL → 파일. 고정 목록만 제공하므로 "/../../etc/passwd" 같은 경로 조작이 통하지 않는다.
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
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

    def is_sse(self, method: str, target: str) -> bool:
        return method == "GET" and _path(target) == SSE_PATH

    def open_stream(self) -> "SseStream":
        return SseStream(self.hub, self.runner)

    def handle(self, method: str, target: str, headers: dict, body: bytes) -> Response:
        """headers의 키는 소문자여야 한다 (HTTP 헤더 이름은 대소문자를 구분하지 않음)."""
        path = _path(target)
        if path in STATIC:
            if method != "GET":
                return json_response(405, {"error": "only GET is allowed"})
            name, ctype = STATIC[path]
            try:
                return Response(200, ctype, (WEB_DIR / name).read_bytes())
            except FileNotFoundError:
                return json_response(404, {"error": f"{name} not found"})
        if path == "/api/stats":
            if method != "GET":
                return json_response(405, {"error": "only GET is allowed"})
            return json_response(200, self.hub.snapshot())
        if path == "/api/run" and self.runner is not None:
            if method == "GET":
                return json_response(200, self.runner.status())
            if method == "POST":
                return self._start_run(headers, body)
            return json_response(405, {"error": "only GET or POST is allowed"})
        return json_response(404, {"error": "not found"})

    def _start_run(self, headers: dict, body: bytes) -> Response:
        ctype = headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            # 보안: 다른 사이트의 <form>은 application/json을 보낼 수 없다 (CSRF 방지)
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


class SseStream:
    """SSE 메시지 형식: 'data: <JSON>\\n\\n'. 빈 줄(\\n\\n)이 메시지 하나의 끝을 뜻한다."""

    def __init__(self, hub, runner=None) -> None:
        self.hub = hub
        self.runner = runner
        self._cursors: dict[str, tuple[str | None, int]] = {"tcp": (None, 0), "udp": (None, 0)}

    def first_message(self) -> bytes:
        # retry: 연결이 끊기면 브라우저(EventSource)가 2초 뒤 자동으로 다시 연결한다
        return b"retry: 2000\n\n"

    def next_message(self) -> bytes:
        series = {}
        for name, (flow_id, sent) in self._cursors.items():
            new_id, total, points = self.hub.samples(name, flow_id, sent)
            # 흐름이 바뀌면(새 실험) 브라우저가 그래프를 지우도록 reset을 알린다
            series[name] = {"flow": new_id, "reset": new_id != flow_id, "points": points}
            self._cursors[name] = (new_id, total)
        msg = {
            "stats": self.hub.snapshot(),
            "series": series,
            "run": self.runner.status() if self.runner else None,
        }
        return b"data: " + json.dumps(msg, separators=(",", ":")).encode() + b"\n\n"
