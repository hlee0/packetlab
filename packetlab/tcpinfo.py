"""TCP 소켓 하나의 커널 내부 상태를 읽는다 (macOS 전용).

getsockopt(IPPROTO_TCP, TCP_CONNECTION_INFO)를 호출하면, 커널이 이 연결에 대해 기록해 둔
재전송 횟수, RTT 추정값, 혼잡 윈도우 등을 struct tcp_connection_info(112바이트)로 돌려준다.

sudo 없이 내 소켓의 값만 정확히 읽을 수 있다는 점이 netstat보다 낫다.
netstat은 시스템 전체 합계이고, 이 맥에서는 sudo 없이 실행하면 0만 나온다.

구조체 정의는 macOS SDK의 <netinet/tcp.h>를 따른다.
"""

from __future__ import annotations

import socket
import struct
from dataclasses import asdict, dataclass

# 커널 구조체이므로 네트워크 순서("!")가 아니라 이 CPU의 바이트 순서("=")로 읽는다.
#   4B : state, snd_wscale, rcv_wscale, pad
#   13I: options, flags, rto, maxseg, snd_ssthresh, snd_cwnd, snd_wnd, snd_sbbytes,
#        rcv_wnd, rttcur, srtt, rttvar, (TFO 비트필드)
#   7Q : txpackets, txbytes, txretransmitbytes, rxpackets, rxbytes,
#        rxoutoforderbytes, txretransmitpackets
_FORMAT = struct.Struct("=4B13I7Q")
SIZE = _FORMAT.size  # 112

TCPS_ESTABLISHED = 4  # <netinet/tcp_fsm.h>의 상태 번호

# Python 3.13의 macOS 빌드에는 상수가 있지만, 없으면 헤더에 정의된 값(0x106)을 쓴다
TCP_CONNECTION_INFO = getattr(socket, "TCP_CONNECTION_INFO", 0x106)


@dataclass(frozen=True)
class TcpInfo:
    state: int
    # tcpi_rto. 이름은 재전송 타임아웃이지만, 실측(2026-11-23)에서는 모든 데이터가 ACK된 뒤
    # 항상 0이었다. "지금 걸려 있는 재전송 타이머"로 보이며, 확인되기 전까지 화면에 쓰지 않는다.
    rto_ms: int
    srtt_ms: int  # 평활화(smoothed)된 RTT 추정값
    rttvar_ms: int  # RTT 변동폭. RTO = SRTT + 4 * RTTVAR로 계산된다
    snd_cwnd: int  # 혼잡 윈도우(바이트): ACK 없이 한 번에 보낼 수 있는 양. 손실이 생기면 줄어든다
    snd_ssthresh: int  # slow start 임계값
    snd_sbbytes: int  # 송신 버퍼에 남은 바이트 = 보냈지만 아직 ACK를 못 받은 데이터 + 아직 안 보낸 데이터
    tx_packets: int
    tx_bytes: int
    tx_retransmit_bytes: int
    tx_retransmit_packets: int  # ★ 재전송한 세그먼트 수
    rx_packets: int
    rx_bytes: int
    rx_out_of_order_bytes: int  # 순서가 어긋나 도착해서 커널이 재조립 대기열에 넣은 바이트

    def to_dict(self) -> dict:
        return asdict(self)


def parse(raw: bytes) -> TcpInfo:
    if len(raw) < SIZE:
        raise ValueError(f"tcp_connection_info must be {SIZE} bytes (got {len(raw)})")
    v = _FORMAT.unpack_from(raw)
    return TcpInfo(
        state=v[0],
        rto_ms=v[6],
        snd_ssthresh=v[8],
        snd_cwnd=v[9],
        snd_sbbytes=v[11],
        srtt_ms=v[14],
        rttvar_ms=v[15],
        tx_packets=v[17],
        tx_bytes=v[18],
        tx_retransmit_bytes=v[19],
        rx_packets=v[20],
        rx_bytes=v[21],
        rx_out_of_order_bytes=v[22],
        tx_retransmit_packets=v[23],
    )


def read(sock) -> TcpInfo:
    """연결된 TCP 소켓(socket.socket 또는 asyncio의 TransportSocket)의 현재 상태를 읽는다."""
    raw = sock.getsockopt(socket.IPPROTO_TCP, TCP_CONNECTION_INFO, SIZE)
    return parse(raw)
