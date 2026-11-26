"""UDP receive server: interprets each datagram as one packet and passes it to a callback."""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from typing import Callable

from . import protocol
from .protocol import Packet, ProtocolError

log = logging.getLogger(__name__)

# Callback signature: (packet, receive time in ns, sender address)
OnPacket = Callable[[Packet, int, tuple], None]

# Kernel receive buffer size. If datagrams pile up faster than the app reads them and this
# buffer fills, the kernel silently drops new datagrams. That is another source of UDP loss.
# In experiments we only want to see the loss we inject, so we make it a generous 1MB.
RCVBUF_BYTES = 1 << 20


class UdpReceiver(asyncio.DatagramProtocol):
    def __init__(self, on_packet: OnPacket) -> None:
        self.on_packet = on_packet
        self.bad_datagrams = 0

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        # UDP has no connections. "connection_made" only means the socket is bound and ready
        # to receive; no 3-way handshake happens like in TCP.
        sock = transport.get_extra_info("socket")
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RCVBUF_BYTES)
        except OSError as e:
            log.warning("Could not set SO_RCVBUF, using default: %s", e)

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        recv_ts = time.time_ns()
        # UDP preserves message boundaries: one recvfrom() returns one whole datagram.
        # So unlike TCP no framing is needed; we interpret all the received bytes directly.
        # In exchange, the kernel does not handle loss, reordering or duplicates,
        # so stats.py detects them itself from seq.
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
    """Bind a UDP socket. With port=0 the OS picks a free port."""
    loop = asyncio.get_running_loop()
    return await loop.create_datagram_endpoint(
        lambda: UdpReceiver(on_packet), local_addr=(host, port)
    )
