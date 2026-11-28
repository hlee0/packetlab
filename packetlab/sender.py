"""Sender client: sends packets carrying a seq and a send timestamp at a steady rate.

Usage:
    python -m packetlab.sender                        # send TCP and UDP at the same time (default)
    python -m packetlab.sender --proto udp --count 1000 --rate 100 --size 100
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import socket
import time
from collections.abc import AsyncIterator

from . import control, protocol, tcpinfo

log = logging.getLogger(__name__)

REPORT_INTERVAL_S = 0.2
ACK_WAIT_TIMEOUT_S = 15.0


async def _paced(count: int, rate: float) -> AsyncIterator[int]:
    """Yield seq 0..count-1 at `rate` per second (no waiting if rate <= 0)."""
    loop = asyncio.get_running_loop()
    start = loop.time()
    interval = 1.0 / rate if rate > 0 else 0.0
    for seq in range(count):
        if interval:
            # Wait until the target send time of packet i.
            # "Sleep interval every time" would accumulate drift, so we don't do that.
            delay = start + seq * interval - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
        yield seq


# --- TCP --------------------------------------------------------------------

async def connect_tcp(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open a TCP connection. When the await returns, the 3-way handshake is complete."""
    reader, writer = await asyncio.open_connection(host, port)
    sock = writer.get_extra_info("socket")
    # Turn off Nagle's algorithm: when on, the kernel batches small packets and sends them together.
    # The send timestamp would then differ from the real transmit time and distort latency.
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return reader, writer


class TcpInfoReporter:
    """Periodically reads the TCP socket's kernel counters (retransmits, ...) and sends them over the control channel."""

    def __init__(self, sock, control_addr: tuple, interval: float = REPORT_INTERVAL_S) -> None:
        self.sock = sock
        self.control_addr = control_addr
        self.interval = interval
        self.flow_addr = sock.getsockname()  # this connection's peer address as the server sees it
        self.last: tcpinfo.TcpInfo | None = None
        self._transport: asyncio.DatagramTransport | None = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        # Read once up front so an unsupported OS fails here (TcpInfoUnavailable),
        # not later inside the background task where nobody would see the error.
        self.last = tcpinfo.read(self.sock)
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, remote_addr=self.control_addr
        )
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            self.send_now()
            await asyncio.sleep(self.interval)

    def send_now(self) -> None:
        self.last = tcpinfo.read(self.sock)
        self._transport.sendto(control.encode_tcp_info(self.flow_addr, self.last))

    async def stop(self) -> None:
        """Send the latest values one last time and stop. Must be called before the socket is closed."""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._transport:
            self.send_now()
            self._transport.close()


async def _wait_until_acked(writer: asyncio.StreamWriter, timeout: float) -> bool:
    """Wait until all sent data is ACKed. Returns True if that happens in time.

    When the asyncio buffer is empty and the kernel send buffer (snd_sbbytes) is 0 too,
    the peer has ACKed every byte.
    With loss, retransmissions happen during this wait, so waiting makes the final count exact.
    """
    sock = writer.get_extra_info("socket")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if writer.transport.get_write_buffer_size() == 0 and tcpinfo.read(sock).snd_sbbytes == 0:
            return True
        await asyncio.sleep(0.01)
    return False


async def send_tcp(
    host: str,
    port: int,
    count: int,
    rate: float,
    size: int,
    control_addr: tuple | None = None,
) -> int:
    """Send `count` packets over TCP and return how many were sent.

    If control_addr is given, the retransmit counter is reported there (the server's control channel).
    """
    _, writer = await connect_tcp(host, port)
    reporter = None
    if control_addr and tcpinfo.SUPPORTED:
        try:
            reporter = TcpInfoReporter(writer.get_extra_info("socket"), control_addr)
            await reporter.start()
        except OSError as e:  # e.g. the kernel refused the request
            log.warning("Cannot read TCP retransmit counter, reporting disabled: %s", e)
            reporter = None
    sent = 0
    try:
        async for seq in _paced(count, rate):
            pkt = protocol.make_packet(protocol.PROTO_TCP, seq, size)
            # write() only puts bytes into the kernel send buffer.
            # Actual transmission, retransmission on loss and ordering are all handled by kernel TCP.
            writer.write(protocol.encode(pkt))
            # If the send buffer is full, wait here (backpressure).
            # The buffer fills when the receiver is slow and its receive window shrinks (flow control),
            # or when loss shrinks the congestion window (congestion control).
            await writer.drain()
            sent += 1
        if reporter and not await _wait_until_acked(writer, ACK_WAIT_TIMEOUT_S):
            log.warning("Not all data was ACKed within %.0f s", ACK_WAIT_TIMEOUT_S)
    finally:
        if reporter:
            await reporter.stop()
            log.info(
                "TCP retransmitted %d of %d segments sent (SRTT %d ms)",
                reporter.last.tx_retransmit_packets, reporter.last.tx_packets,
                reporter.last.srtt_ms,
            )
        # close() sends any data left in the buffer, then sends FIN to close the connection cleanly.
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()
    return sent


# --- UDP --------------------------------------------------------------------

class _UdpSender(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.closed = asyncio.get_running_loop().create_future()
        self.errors = 0

    def error_received(self, exc: Exception) -> None:
        # With UDP, sendto() succeeds even when no server is listening (there is no connection check).
        # But a connected UDP socket receives the ICMP "port unreachable" sent back by the peer host
        # as a ConnectionRefusedError on a later send.
        if self.errors == 0:
            log.warning("UDP send error (is the server running?): %r", exc)
        self.errors += 1

    def connection_lost(self, exc: Exception | None) -> None:
        if not self.closed.done():
            self.closed.set_result(None)


async def send_udp(host: str, port: int, count: int, rate: float, size: int) -> int:
    """Send `count` packets over UDP and return how many times sendto() was called.

    Unlike TCP, this is only the number *sent*; the sender cannot know whether the peer received them.
    """
    loop = asyncio.get_running_loop()
    # Passing remote_addr calls connect() on the UDP socket.
    # A UDP connect exchanges no packets; it only records a "default destination" in the kernel.
    transport, proto = await loop.create_datagram_endpoint(_UdpSender, remote_addr=(host, port))
    sent = 0
    try:
        async for seq in _paced(count, rate):
            pkt = protocol.make_packet(protocol.PROTO_UDP, seq, size)
            # Each datagram goes out as exactly one IP packet. No retransmission, no ordering, no flow control.
            transport.sendto(protocol.encode(pkt))
            sent += 1
    finally:
        transport.close()  # flush datagrams left in the asyncio buffer, then close the socket
        # Wait for connection_lost, but not forever: on Windows with Python 3.9 the Proactor event
        # loop sometimes never reports that a UDP transport closed (seen in CI).
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(proto.closed), 2)
    if proto.errors:
        log.warning("UDP send errors: %d", proto.errors)
    return sent


# --- CLI --------------------------------------------------------------------

async def send_both(
    host: str,
    tcp_port: int,
    udp_port: int,
    count: int,
    rate: float,
    size: int,
    control_addr: tuple | None = None,
) -> tuple[int, int]:
    """Send TCP and UDP at the same time under the same conditions."""
    return tuple(
        await asyncio.gather(
            send_tcp(host, tcp_port, count, rate, size, control_addr),
            send_udp(host, udp_port, count, rate, size),
        )
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="PacketLab sender")
    ap.add_argument("--proto", choices=["tcp", "udp", "both"], default="both")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--tcp-port", type=int, default=9001)
    ap.add_argument("--udp-port", type=int, default=9002)
    ap.add_argument("--control-port", type=int, default=9003, help="where to report the TCP retransmit counter, 0 = off")
    ap.add_argument("--count", type=int, default=1000)
    ap.add_argument("--rate", type=float, default=100.0, help="packets per second, 0 = as fast as possible")
    ap.add_argument("--size", type=int, default=100, help="payload size in bytes")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    if not 0 <= args.size <= protocol.MAX_PAYLOAD:
        ap.error(f"--size must be between 0 and {protocol.MAX_PAYLOAD}")

    common = (args.count, args.rate, args.size)
    ctrl = (args.host, args.control_port) if args.control_port else None
    if args.proto == "tcp":
        job = send_tcp(args.host, args.tcp_port, *common, ctrl)
    elif args.proto == "udp":
        job = send_udp(args.host, args.udp_port, *common)
    else:
        job = send_both(args.host, args.tcp_port, args.udp_port, *common, ctrl)

    t0 = time.perf_counter()
    try:
        result = asyncio.run(job)
    except ConnectionRefusedError:
        # If no server is listening, the SYN is answered with RST and the TCP connection is refused.
        raise SystemExit(f"TCP connection refused: is the server running on {args.host}:{args.tcp_port}?")
    log.info("%s done: sent %s packets (%.2f s)", args.proto.upper(), result, time.perf_counter() - t0)


if __name__ == "__main__":
    main()
