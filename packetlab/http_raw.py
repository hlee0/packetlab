"""Dashboard HTTP server (default): parses HTTP/1.1 by hand on top of asyncio sockets.

HTTP is a text protocol that runs on top of TCP. The browser opens a TCP connection and sends bytes like:

    GET /api/stats HTTP/1.1\\r\\n        <- request line: method, path, version
    Host: 127.0.0.1:8080\\r\\n           <- headers (name: value)
    \\r\\n                               <- blank line = end of headers
    (body of Content-Length bytes)

TCP is a byte stream with no message boundaries, so just like with our data packets we must
decide ourselves where one request ends: headers up to the blank line, body by Content-Length.

To keep it simple, the connection is closed after one request (Connection: close).
SSE (/events) is the exception: the connection stays open and the response body keeps going.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from .dashboard_core import MAX_BODY, SSE_INTERVAL_S, Dashboard, Response, json_response

log = logging.getLogger(__name__)

MAX_LINE = 8192  # max length of the request line / one header line
MAX_HEADERS = 100
REQUEST_TIMEOUT_S = 10


class BadRequest(ValueError):
    pass


async def read_request(reader: asyncio.StreamReader) -> tuple[str, str, dict, bytes] | None:
    """Read one request. Returns None if the client closes without sending anything."""
    line = await reader.readline()
    if not line:
        return None
    parts = line.decode("latin-1").rstrip("\r\n").split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        raise BadRequest("malformed request line")
    method, target, _version = parts

    headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if not line.endswith(b"\n"):
            raise BadRequest("connection closed inside headers")
        if line in (b"\r\n", b"\n"):  # blank line = end of headers
            break
        if len(headers) >= MAX_HEADERS:
            raise BadRequest("too many headers")
        name, sep, value = line.decode("latin-1").partition(":")
        if not sep:
            raise BadRequest("malformed header")
        headers[name.strip().lower()] = value.strip()

    if "transfer-encoding" in headers:
        raise BadRequest("chunked bodies are not supported")
    try:
        length = int(headers.get("content-length", "0"))
    except ValueError:
        raise BadRequest("Content-Length is not a number") from None
    if not 0 <= length <= MAX_BODY:
        raise BadRequest("body length out of range")
    # the body is not line-based, so read exactly the length the header announced
    body = await reader.readexactly(length) if length else b""
    return method, target, headers, body


def format_response(resp: Response) -> bytes:
    head = (
        f"HTTP/1.1 {resp.status} {resp.reason}\r\n"
        f"Content-Type: {resp.content_type}\r\n"
        f"Content-Length: {len(resp.body)}\r\n"  # how the browser knows where the body ends
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n"
        "\r\n"
    )
    return head.encode("latin-1") + resp.body


SSE_HEADER = (
    b"HTTP/1.1 200 OK\r\n"
    b"Content-Type: text/event-stream; charset=utf-8\r\n"
    b"Cache-Control: no-cache\r\n"
    b"Connection: close\r\n"
    # no Content-Length: the body goes on and only ends when the connection closes
    b"\r\n"
)


async def stream_sse(writer: asyncio.StreamWriter, dash: Dashboard) -> None:
    stream = dash.open_stream()
    writer.write(SSE_HEADER + stream.first_message())
    while True:
        writer.write(stream.next_message())
        # when the browser tab closes, its TCP sends FIN/RST and drain() then raises ConnectionError
        await writer.drain()
        await asyncio.sleep(SSE_INTERVAL_S)


async def handle_connection(reader, writer, dash: Dashboard) -> None:
    try:
        try:
            req = await asyncio.wait_for(read_request(reader), REQUEST_TIMEOUT_S)
        except (BadRequest, ValueError, asyncio.IncompleteReadError) as e:
            # readline() raises ValueError if a line is longer than limit (MAX_LINE)
            writer.write(format_response(json_response(400, {"error": str(e) or "bad request"})))
            await writer.drain()
            return
        if req is None:
            return
        method, target, headers, body = req
        if dash.is_sse(method, target):
            await stream_sse(writer, dash)
            return
        try:
            resp = dash.handle(method, target, headers, body)
        except Exception:
            log.exception("Request failed: %s %s", method, target)
            resp = json_response(500, {"error": "internal server error"})
        writer.write(format_response(resp))
        await writer.drain()
    except (ConnectionError, asyncio.TimeoutError):
        pass  # the client hung up first or never finished sending the request
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()


async def start(dash: Dashboard, host: str = "127.0.0.1", port: int = 8080) -> asyncio.Server:
    return await asyncio.start_server(
        lambda r, w: handle_connection(r, w, dash), host, port, limit=MAX_LINE
    )
