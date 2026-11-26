"""Control channel (UDP 9003): the sender reports its TCP socket's retransmit counter to the server.

TCP retransmission happens in the *sending* side's kernel, so the receiver (server) alone
cannot know how many retransmissions happened. The sender therefore reads the values with
tcpinfo and sends them over this channel every 200ms.

- Each message is one line of JSON. It is not a data packet, so no binary format is used.
- Reports carry *cumulative* values, so if one report is lost the next one overwrites it.
  That is why unreliable UDP is good enough for the control channel.
- Port 9003 is excluded from loss/delay injection (scripts/netem_on.sh).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Callable

from .tcpinfo import TcpInfo

log = logging.getLogger(__name__)

MAX_MESSAGE = 4096

# Callback signature: (sender address of the TCP flow, tcpinfo dict)
OnTcpInfo = Callable[[tuple, dict], None]


def encode_tcp_info(flow_addr: tuple, info: TcpInfo) -> bytes:
    """flow_addr: (ip, port) of the sender's TCP socket. Same as the peername the server sees."""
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
