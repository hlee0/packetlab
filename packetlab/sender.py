"""송신 클라이언트: seq와 송신 타임스탬프가 담긴 패킷을 일정한 속도로 보낸다.

사용 예:
    python -m packetlab.sender                        # TCP와 UDP 동시 송신 (기본)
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
    """seq 0..count-1을 초당 rate개 속도로 내보낸다 (rate <= 0이면 기다리지 않음)."""
    loop = asyncio.get_running_loop()
    start = loop.time()
    interval = 1.0 / rate if rate > 0 else 0.0
    for seq in range(count):
        if interval:
            # i번째 패킷의 목표 송신 시각에 맞춰 기다린다.
            # "매번 interval만큼 sleep"하는 방식은 오차가 누적되므로 쓰지 않는다.
            delay = start + seq * interval - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
        yield seq


# --- TCP --------------------------------------------------------------------

async def connect_tcp(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """TCP 연결을 연다. await가 끝나는 시점에 3-way handshake가 완료되어 있다."""
    reader, writer = await asyncio.open_connection(host, port)
    sock = writer.get_extra_info("socket")
    # Nagle 알고리즘 끄기: 켜져 있으면 커널이 작은 패킷을 모아서 한꺼번에 보낸다.
    # 그러면 송신 타임스탬프와 실제 전송 시각이 어긋나서 지연 측정이 왜곡된다.
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return reader, writer


class TcpInfoReporter:
    """TCP 소켓의 커널 카운터(재전송 수 등)를 주기적으로 읽어 제어 채널로 보낸다."""

    def __init__(self, sock, control_addr: tuple, interval: float = REPORT_INTERVAL_S) -> None:
        self.sock = sock
        self.control_addr = control_addr
        self.interval = interval
        self.flow_addr = sock.getsockname()  # server 입장에서 본 이 연결의 상대 주소
        self.last: tcpinfo.TcpInfo | None = None
        self._transport: asyncio.DatagramTransport | None = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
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
        """마지막 값을 한 번 더 보내고 멈춘다. 소켓을 닫기 전에 호출해야 한다."""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._transport:
            self.send_now()
            self._transport.close()


async def _wait_until_acked(writer: asyncio.StreamWriter, timeout: float) -> bool:
    """보낸 데이터가 전부 ACK될 때까지 기다린다. 시간 안에 끝나면 True를 돌려준다.

    asyncio 버퍼가 비고, 커널 송신 버퍼(snd_sbbytes)도 0이 되면
    상대가 모든 바이트를 받았다고 ACK한 것이다.
    손실이 있으면 이 사이에 재전송이 일어나므로, 이렇게 기다려야 최종 재전송 수가 정확해진다.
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
    """TCP로 패킷 count개를 보내고, 보낸 개수를 돌려준다.

    control_addr를 주면 재전송 카운터를 그 주소(server의 제어 채널)로 보고한다.
    """
    _, writer = await connect_tcp(host, port)
    reporter = None
    if control_addr:
        try:
            reporter = TcpInfoReporter(writer.get_extra_info("socket"), control_addr)
            await reporter.start()
        except OSError as e:  # macOS가 아니면 TCP_CONNECTION_INFO를 쓸 수 없다
            log.warning("Cannot read TCP retransmit counter, reporting disabled: %s", e)
            reporter = None
    sent = 0
    try:
        async for seq in _paced(count, rate):
            pkt = protocol.make_packet(protocol.PROTO_TCP, seq, size)
            # write()는 커널 송신 버퍼에 바이트를 넣을 뿐이다.
            # 실제 전송, 손실 시 재전송, 순서 보장은 모두 커널 TCP가 처리한다.
            writer.write(protocol.encode(pkt))
            # 송신 버퍼가 가득 차면 여기서 기다린다 (backpressure).
            # 버퍼가 차는 경우: 수신자가 느려서 수신 윈도우가 줄었을 때(흐름 제어),
            # 또는 손실 때문에 혼잡 윈도우가 줄었을 때(혼잡 제어).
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
        # close()는 버퍼에 남은 데이터를 다 보낸 뒤 FIN을 보내 연결을 정상 종료한다.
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
        # UDP는 서버가 없어도 sendto()가 성공한다 (연결 확인 과정이 없으니까).
        # 다만 connect된 UDP 소켓은 상대 호스트가 돌려준 ICMP "port unreachable"을
        # 다음 송신 때 ConnectionRefusedError로 전달받는다.
        if self.errors == 0:
            log.warning("UDP send error (is the server running?): %r", exc)
        self.errors += 1

    def connection_lost(self, exc: Exception | None) -> None:
        if not self.closed.done():
            self.closed.set_result(None)


async def send_udp(host: str, port: int, count: int, rate: float, size: int) -> int:
    """UDP로 패킷 count개를 보내고, sendto()를 호출한 개수를 돌려준다.

    TCP와 달리 이 값은 "보낸" 개수일 뿐이며, 상대가 받았는지는 송신자가 알 수 없다.
    """
    loop = asyncio.get_running_loop()
    # remote_addr를 주면 UDP 소켓에 connect()를 호출한다.
    # UDP의 connect는 패킷을 주고받지 않고, 커널에 "기본 목적지"만 기록해 둔다.
    transport, proto = await loop.create_datagram_endpoint(_UdpSender, remote_addr=(host, port))
    sent = 0
    try:
        async for seq in _paced(count, rate):
            pkt = protocol.make_packet(protocol.PROTO_UDP, seq, size)
            # 데이터그램 하나가 그대로 IP 패킷 하나로 나간다. 재전송도, 순서 보장도, 흐름 제어도 없다.
            transport.sendto(protocol.encode(pkt))
            sent += 1
    finally:
        transport.close()  # asyncio 버퍼에 남은 데이터그램을 다 내보낸 뒤 소켓을 닫는다
        await proto.closed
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
    """같은 조건으로 TCP와 UDP를 동시에 보낸다."""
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
        # 서버가 listen 중이 아니면 SYN에 RST가 돌아와서 TCP 연결이 거부된다.
        raise SystemExit(f"TCP connection refused: is the server running on {args.host}:{args.tcp_port}?")
    log.info("%s done: sent %s packets (%.2f s)", args.proto.upper(), result, time.perf_counter() - t0)


if __name__ == "__main__":
    main()
