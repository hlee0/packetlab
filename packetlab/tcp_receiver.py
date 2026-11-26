"""TCP receive server: cuts the byte stream into packets (framing) and passes them to a callback."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Callable

from . import protocol
from .protocol import Packet, ProtocolError

log = logging.getLogger(__name__)

# Callback signature: (received packet, receive time in ns, peer address)
OnPacket = Callable[[Packet, int, tuple], None]


async def read_packet(reader: asyncio.StreamReader) -> Packet | None:
    """Read one packet from the stream. Returns None when the peer closes cleanly.

    TCP is a byte stream, so one send() does not map to one recv().
    Two packets can arrive glued together, and one packet can arrive split into pieces.
    That is why we use readexactly() to collect "exactly N bytes".
    """
    try:
        header_bytes = await reader.readexactly(protocol.HEADER_SIZE)
    except asyncio.IncompleteReadError as e:
        if not e.partial:
            # EOF exactly at a packet boundary means the peer sent FIN and closed the connection cleanly.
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
    """Handle one connection and read packets until it ends.

    By the time this is called, the kernel has already finished the 3-way handshake
    (SYN -> SYN-ACK -> ACK) and accepted the connection.
    """
    peer = writer.get_extra_info("peername")
    log.info("TCP connected: %s", peer)
    count = 0
    try:
        while True:
            pkt = await read_packet(reader)
            if pkt is None:
                break
            # The bytes that reach us here were put in order by kernel TCP, with lost pieces
            # filled in by retransmission. So the app always sees seq 0, 1, 2, ... in order.
            # Loss does not reorder anything; packets arrive *late* instead, and that delay
            # is the trace TCP loss leaves behind.
            on_packet(pkt, time.time_ns(), peer)
            count += 1
    except ProtocolError as e:
        log.warning("TCP %s: bad data, closing connection (%s)", peer, e)
    except ConnectionResetError:
        # The peer sent RST instead of FIN and forcibly closed the connection (e.g. the process died)
        log.warning("TCP %s: connection reset (RST)", peer)
    finally:
        log.info("TCP closed: %s (%d packets)", peer, count)
        # Send our own FIN to close the connection. Ignore errors if the socket is already gone.
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()


async def start_tcp_server(
    on_packet: OnPacket, host: str = "127.0.0.1", port: int = 9001
) -> asyncio.Server:
    """Open a TCP server socket in the listen state. With port=0 the OS picks a free port."""
    return await asyncio.start_server(
        lambda r, w: handle_client(r, w, on_packet), host, port
    )
