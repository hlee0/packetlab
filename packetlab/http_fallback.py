"""Dashboard HTTP server (fallback): runs the standard library's http.server in a separate thread.

The exception in DESIGN.md section 4: if the raw implementation is unstable, use `server.py --http stdlib`.
Only request parsing is done by http.server; routing and SSE messages still come from dashboard_core.
The TCP/UDP data path is unaffected and keeps using asyncio sockets.
"""

from __future__ import annotations

import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .dashboard_core import MAX_BODY, SSE_INTERVAL_S, Dashboard, json_response


def _make_handler(dash: Dashboard):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # don't print every request to the console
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
                pass  # the browser closed the connection

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


class _Server(ThreadingHTTPServer):
    def server_bind(self) -> None:
        # HTTPServer.server_bind() also calls socket.getfqdn(host), a reverse DNS lookup that only
        # fills in a display name. On some machines (seen on macOS CI) it takes tens of seconds,
        # so bind the TCP socket and skip the lookup.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def start(dash: Dashboard, host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    """Start the server on a daemon thread and return it. Call shutdown() and server_close() to stop."""
    httpd = _Server((host, port), _make_handler(dash))
    httpd.daemon_threads = True  # SSE threads must not keep the program from exiting
    threading.Thread(target=httpd.serve_forever, name="http-fallback", daemon=True).start()
    return httpd
