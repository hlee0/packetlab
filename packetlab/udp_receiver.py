"""UDP 수신 서버: 데이터그램 하나를 패킷 하나로 해석해 콜백에 넘긴다."""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from typing import Callable

from . import protocol
from .protocol import Packet, ProtocolError

log = logging.getLogger(__name__)

# 콜백 형식: (패킷, 수신 시각 ns, 송신자 주소)
OnPacket = Callable[[Packet, int, tuple], None]

# 커널 수신 버퍼 크기. 앱이 읽는 속도보다 빨리 데이터그램이 쌓여 이 버퍼가 가득 차면
# 커널은 새 데이터그램을 조용히 버린다. 이것도 UDP 손실의 한 원인이다.
# 실험에서는 주입한 손실만 보고 싶으므로 넉넉하게 1MB로 잡는다.
RCVBUF_BYTES = 1 << 20


class UdpReceiver(asyncio.DatagramProtocol):
    def __init__(self, on_packet: OnPacket) -> None:
        self.on_packet = on_packet
        self.bad_datagrams = 0

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        # UDP는 연결이 없다. "connection_made"는 소켓이 bind되어 수신 준비가 됐다는 뜻일 뿐,
        # TCP처럼 3-way handshake가 일어나지 않는다.
        sock = transport.get_extra_info("socket")
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RCVBUF_BYTES)
        except OSError as e:
            log.warning("Could not set SO_RCVBUF, using default: %s", e)

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        recv_ts = time.time_ns()
        # UDP는 메시지 경계를 보존한다: recvfrom() 한 번에 데이터그램 하나가 통째로 온다.
        # 그래서 TCP처럼 프레이밍할 필요 없이 받은 바이트 전체를 바로 해석한다.
        # 대신 유실, 순서 뒤바뀜, 중복은 커널이 처리해 주지 않으므로 stats.py가 seq로 직접 감지한다.
        try:
            pkt = protocol.decode(data)
        except ProtocolError as e:
            self.bad_datagrams += 1
            log.debug("UDP %s: ignoring bad datagram (%s)", addr, e)
            return
        self.on_packet(pkt, recv_ts, addr)

    def error_received(self, exc: Exception) -> None:
        log.warning("UDP receive socket error: %s", exc)


async def start_udp_server(
    on_packet: OnPacket, host: str = "127.0.0.1", port: int = 9002
) -> tuple[asyncio.DatagramTransport, UdpReceiver]:
    """UDP 소켓을 bind한다. port=0이면 OS가 빈 포트를 고른다."""
    loop = asyncio.get_running_loop()
    return await loop.create_datagram_endpoint(
        lambda: UdpReceiver(on_packet), local_addr=(host, port)
    )
