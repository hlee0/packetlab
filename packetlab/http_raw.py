"""대시보드 HTTP 서버 (기본): asyncio 소켓 위에서 HTTP/1.1을 직접 파싱한다.

HTTP는 TCP 위에서 동작하는 텍스트 프로토콜이다. 브라우저가 TCP 연결을 열고 다음과 같은 바이트를 보낸다.

    GET /api/stats HTTP/1.1\\r\\n        ← 요청 줄: 메서드, 경로, 버전
    Host: 127.0.0.1:8080\\r\\n           ← 헤더들 (이름: 값)
    \\r\\n                               ← 빈 줄 = 헤더 끝
    (Content-Length 바이트만큼 본문)

TCP는 메시지 경계가 없는 바이트 스트림이라, 데이터 패킷 때와 마찬가지로
"어디까지가 요청 하나인가"를 직접 정해야 한다: 헤더는 빈 줄까지, 본문은 Content-Length만큼.

간단하게 만들기 위해 요청 하나를 처리하면 연결을 닫는다 (Connection: close).
SSE(/events)는 예외로, 연결을 열어 둔 채 응답 본문을 계속 이어서 보낸다.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from .dashboard_core import MAX_BODY, SSE_INTERVAL_S, Dashboard, Response, json_response

log = logging.getLogger(__name__)

MAX_LINE = 8192  # 요청 줄/헤더 한 줄 최대 길이
MAX_HEADERS = 100
REQUEST_TIMEOUT_S = 10


class BadRequest(ValueError):
    pass


async def read_request(reader: asyncio.StreamReader) -> tuple[str, str, dict, bytes] | None:
    """요청 하나를 읽는다. 아무것도 보내지 않고 연결을 닫으면 None."""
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
        if line in (b"\r\n", b"\n"):  # 빈 줄 = 헤더 끝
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
    # 본문은 줄 단위가 아니므로, 헤더에서 알려준 길이만큼 정확히 읽는다
    body = await reader.readexactly(length) if length else b""
    return method, target, headers, body


def format_response(resp: Response) -> bytes:
    head = (
        f"HTTP/1.1 {resp.status} {resp.reason}\r\n"
        f"Content-Type: {resp.content_type}\r\n"
        f"Content-Length: {len(resp.body)}\r\n"  # 브라우저가 본문의 끝을 아는 방법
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
    # Content-Length가 없다: 본문이 끝없이 이어지고, 연결이 닫혀야 끝난다
    b"\r\n"
)


async def stream_sse(writer: asyncio.StreamWriter, dash: Dashboard) -> None:
    stream = dash.open_stream()
    writer.write(SSE_HEADER + stream.first_message())
    while True:
        writer.write(stream.next_message())
        # 브라우저 탭을 닫으면 상대 TCP가 FIN/RST를 보내고, 그 뒤 drain()에서 ConnectionError가 난다
        await writer.drain()
        await asyncio.sleep(SSE_INTERVAL_S)


async def handle_connection(reader, writer, dash: Dashboard) -> None:
    try:
        try:
            req = await asyncio.wait_for(read_request(reader), REQUEST_TIMEOUT_S)
        except (BadRequest, ValueError, asyncio.IncompleteReadError) as e:
            # readline()은 한 줄이 limit(MAX_LINE)보다 길면 ValueError를 낸다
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
        pass  # 클라이언트가 먼저 끊었거나 요청을 끝까지 보내지 않음
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()


async def start(dash: Dashboard, host: str = "127.0.0.1", port: int = 8080) -> asyncio.Server:
    return await asyncio.start_server(
        lambda r, w: handle_connection(r, w, dash), host, port, limit=MAX_LINE
    )
