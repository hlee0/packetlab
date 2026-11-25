"""제어 채널 (UDP 9003): sender가 자기 TCP 소켓의 재전송 카운터를 server에 보고한다.

TCP 재전송은 "보내는 쪽" 커널에서 일어나므로, 받는 쪽(server)만으로는 재전송 횟수를 알 수 없다.
그래서 sender가 tcpinfo로 읽은 값을 200ms마다 이 채널로 보낸다.

- 메시지는 JSON 한 줄이다. 데이터 패킷이 아니므로 바이너리 포맷을 쓰지 않았다.
- 보고 내용은 "누적값"이라서 보고 하나가 유실돼도 다음 보고가 덮어쓴다.
  그래서 제어 채널에는 신뢰성 없는 UDP로도 충분하다.
- 9003 포트는 손실/지연 주입 대상에서 뺀다 (scripts/netem_on.sh).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Callable

from .tcpinfo import TcpInfo

log = logging.getLogger(__name__)

MAX_MESSAGE = 4096

# 콜백 형식: (TCP 흐름의 송신자 주소, tcpinfo 딕셔너리)
OnTcpInfo = Callable[[tuple, dict], None]


def encode_tcp_info(flow_addr: tuple, info: TcpInfo) -> bytes:
    """flow_addr: sender 쪽 TCP 소켓의 (ip, port). server가 보는 peername과 같다."""
    msg = {"type": "tcp_info", "flow": [flow_addr[0], flow_addr[1]], "info": info.to_dict()}
    return json.dumps(msg, separators=(",", ":")).encode()


def decode(data: bytes) -> tuple[tuple, dict]:
    if len(data) > MAX_MESSAGE:
        raise ValueError("message too large")
    msg = json.loads(data)
    if not isinstance(msg, dict) or msg.get("type") != "tcp_info":
        raise ValueError("unknown message type")
    host, port = msg["flow"]
    info = msg["info"]
    if not (isinstance(host, str) and isinstance(port, int) and isinstance(info, dict)):
        raise ValueError("malformed fields")
    if not all(isinstance(v, int) for v in info.values()):
        raise ValueError("all info values must be integers")
    return (host, port), info


class ControlReceiver(asyncio.DatagramProtocol):
    def __init__(self, on_tcp_info: OnTcpInfo) -> None:
        self.on_tcp_info = on_tcp_info
        self.bad_messages = 0

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        try:
            flow, info = decode(data)
        except (ValueError, KeyError, TypeError) as e:
            self.bad_messages += 1
            log.debug("Ignoring control message from %s: %s", addr, e)
            return
        self.on_tcp_info(flow, info)


async def start_control_server(
    on_tcp_info: OnTcpInfo, host: str = "127.0.0.1", port: int = 9003
) -> tuple[asyncio.DatagramTransport, ControlReceiver]:
    loop = asyncio.get_running_loop()
    return await loop.create_datagram_endpoint(
        lambda: ControlReceiver(on_tcp_info), local_addr=(host, port)
    )
