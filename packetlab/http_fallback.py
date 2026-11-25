"""대시보드 HTTP 서버 (대안): 표준 라이브러리 http.server를 별도 스레드에서 실행한다.

DESIGN.md 4절의 예외 규정: raw 구현이 불안정하면 `server.py --http stdlib`로 바꿔 쓴다.
요청 파싱만 http.server가 대신하고, 라우팅과 SSE 메시지는 dashboard_core를 그대로 쓴다.
TCP/UDP 데이터 경로는 이 모듈과 상관없이 계속 asyncio 소켓을 쓴다.
"""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .dashboard_core import MAX_BODY, SSE_INTERVAL_S, Dashboard, json_response


def _make_handler(dash: Dashboard):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # 요청마다 콘솔에 찍지 않음
            pass

        def _dispatch(self, method: str) -> None:
            headers = {k.lower(): v for k, v in self.headers.items()}
            if method == "GET" and dash.is_sse(method, self.path):
                self._sse()
                return
            try:
                length = int(headers.get("content-length", "0"))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY:
                resp = json_response(400, {"error": "body length out of range"})
            else:
                resp = dash.handle(method, self.path, headers, self.rfile.read(length))
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(resp.body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(resp.body)

        def _sse(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            stream = dash.open_stream()
            try:
                self.wfile.write(stream.first_message())
                while True:
                    self.wfile.write(stream.next_message())
                    self.wfile.flush()
                    time.sleep(SSE_INTERVAL_S)
            except (BrokenPipeError, ConnectionResetError):
                pass  # 브라우저가 연결을 닫음

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


def start(dash: Dashboard, host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    """서버를 데몬 스레드에서 시작하고 돌려준다. 끝낼 때는 shutdown()과 server_close()를 부른다."""
    httpd = ThreadingHTTPServer((host, port), _make_handler(dash))
    httpd.daemon_threads = True  # SSE 스레드가 프로그램 종료를 막지 않게 한다
    threading.Thread(target=httpd.serve_forever, name="http-fallback", daemon=True).start()
    return httpd
