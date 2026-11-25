"""TCP 수신 서버: 바이트 스트림을 패킷 단위로 잘라(프레이밍) 콜백에 넘긴다."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Callable

from . import protocol
from .protocol import Packet, ProtocolError

log = logging.getLogger(__name__)

# 콜백 형식: (받은 패킷, 수신 완료 시각 ns, 상대 주소)
OnPacket = Callable[[Packet, int, tuple], None]


async def read_packet(reader: asyncio.StreamReader) -> Packet | None:
    """스트림에서 패킷 하나를 읽는다. 상대가 정상 종료하면 None을 돌려준다.

    TCP는 바이트 스트림이라 send() 한 번이 recv() 한 번과 대응하지 않는다.
    패킷 두 개가 한 번에 붙어서 오기도 하고, 패킷 하나가 여러 번에 나뉘어 오기도 한다.
    그래서 readexactly()로 "정확히 N바이트"를 모아서 읽는다.
    """
    try:
        header_bytes = await reader.readexactly(protocol.HEADER_SIZE)
    except asyncio.IncompleteReadError as e:
        if not e.partial:
            # 패킷 경계에서 EOF가 왔다는 것은 상대가 FIN을 보내 연결을 정상 종료했다는 뜻이다.
            return None
        raise ProtocolError(f"connection closed after {len(e.partial)} header bytes") from e

    header = protocol.decode_header(header_bytes)

    try:
        payload = await reader.readexactly(header.payload_len)
    except asyncio.IncompleteReadError as e:
        raise ProtocolError(
            f"connection closed after {len(e.partial)} of {header.payload_len} payload bytes"
        ) from e

    return Packet(header.proto, header.seq, header.send_ts_ns, payload)


async def handle_client(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, on_packet: OnPacket
) -> None:
    """연결 하나를 맡아서 패킷을 끝까지 읽는다.

    이 함수가 호출된 시점에는 커널이 이미 3-way handshake(SYN → SYN-ACK → ACK)를
    끝내고 연결을 accept한 상태다.
    """
    peer = writer.get_extra_info("peername")
    log.info("TCP connected: %s", peer)
    count = 0
    try:
        while True:
            pkt = await read_packet(reader)
            if pkt is None:
                break
            # 여기까지 올라온 바이트는 커널 TCP가 순서를 맞추고, 유실분은 재전송받아 채운 것이다.
            # 그래서 앱에서는 seq가 항상 0, 1, 2, ... 순서로 보인다.
            # 손실이 생기면 순서가 바뀌는 대신 "늦게" 도착하며, 이 지연이 TCP 손실의 흔적이다.
            on_packet(pkt, time.time_ns(), peer)
            count += 1
    except ProtocolError as e:
        log.warning("TCP %s: bad data, closing connection (%s)", peer, e)
    except ConnectionResetError:
        # 상대가 FIN 대신 RST를 보내 연결을 강제로 끊은 경우 (예: 프로세스가 갑자기 종료됨)
        log.warning("TCP %s: connection reset (RST)", peer)
    finally:
        log.info("TCP closed: %s (%d packets)", peer, count)
        # 우리 쪽에서도 FIN을 보내 연결을 닫는다. 이미 끊긴 소켓이면 닫는 중에 나는 오류는 무시한다.
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()


async def start_tcp_server(
    on_packet: OnPacket, host: str = "127.0.0.1", port: int = 9001
) -> asyncio.Server:
    """TCP 서버 소켓을 열고 listen 상태로 만든다. port=0이면 OS가 빈 포트를 고른다."""
    return await asyncio.start_server(
        lambda r, w: handle_client(r, w, on_packet), host, port
    )
