"""송신 클라이언트: seq와 송신 타임스탬프가 담긴 패킷을 일정한 속도로 보낸다.

사용 예:
    python -m packetlab.sender --proto tcp --count 1000 --rate 100 --size 100

마일스톤 2에서는 TCP만 지원하고, UDP는 마일스톤 3에서 추가한다.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import socket
import time

from . import protocol

log = logging.getLogger(__name__)


async def connect_tcp(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """TCP 연결을 연다. await가 끝나는 시점에 3-way handshake가 완료되어 있다."""
    reader, writer = await asyncio.open_connection(host, port)
    sock = writer.get_extra_info("socket")
    # Nagle 알고리즘 끄기: 켜져 있으면 커널이 작은 패킷을 모아서 한꺼번에 보낸다.
    # 그러면 송신 타임스탬프와 실제 전송 시각이 어긋나서 지연 측정이 왜곡된다.
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return reader, writer


async def send_tcp(host: str, port: int, count: int, rate: float, size: int) -> int:
    """패킷 count개를 초당 rate개 속도로 보낸다 (rate <= 0이면 최대한 빠르게). 보낸 개수를 돌려준다."""
    _, writer = await connect_tcp(host, port)
    loop = asyncio.get_running_loop()
    start = loop.time()
    interval = 1.0 / rate if rate > 0 else 0.0
    sent = 0
    try:
        for seq in range(count):
            if interval:
                # i번째 패킷의 목표 송신 시각에 맞춰 기다린다.
                # "매번 interval만큼 sleep"하는 방식은 오차가 누적되므로 쓰지 않는다.
                delay = start + seq * interval - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
            pkt = protocol.make_packet(protocol.PROTO_TCP, seq, size)
            # write()는 커널 송신 버퍼에 바이트를 넣을 뿐이다.
            # 실제 전송, 손실 시 재전송, 순서 보장은 모두 커널 TCP가 처리한다.
            writer.write(protocol.encode(pkt))
            # 송신 버퍼가 가득 차면 여기서 기다린다 (backpressure).
            # 버퍼가 차는 경우: 수신자가 느려서 수신 윈도우가 줄었을 때(흐름 제어),
            # 또는 손실 때문에 혼잡 윈도우가 줄었을 때(혼잡 제어).
            await writer.drain()
            sent += 1
    finally:
        # close()는 버퍼에 남은 데이터를 다 보낸 뒤 FIN을 보내 연결을 정상 종료한다.
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()
    return sent


def main() -> None:
    ap = argparse.ArgumentParser(description="PacketLab 송신 클라이언트")
    ap.add_argument("--proto", choices=["tcp"], default="tcp")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9001)
    ap.add_argument("--count", type=int, default=1000)
    ap.add_argument("--rate", type=float, default=100.0, help="초당 패킷 수, 0이면 최대 속도")
    ap.add_argument("--size", type=int, default=100, help="payload 바이트 수")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    if not 0 <= args.size <= protocol.MAX_PAYLOAD:
        ap.error(f"--size는 0~{protocol.MAX_PAYLOAD} 사이여야 함")

    t0 = time.perf_counter()
    try:
        sent = asyncio.run(send_tcp(args.host, args.port, args.count, args.rate, args.size))
    except ConnectionRefusedError:
        # 서버가 listen 중이 아니면 SYN에 RST가 돌아와서 연결이 거부된다.
        raise SystemExit(f"연결 거부됨: {args.host}:{args.port}에서 서버가 실행 중인지 확인하세요")
    log.info("TCP %d개 전송 완료 (%.2f초)", sent, time.perf_counter() - t0)


if __name__ == "__main__":
    main()
