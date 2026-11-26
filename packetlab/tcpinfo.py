"""Read the kernel's internal state for one TCP socket (macOS only).

Calling getsockopt(IPPROTO_TCP, TCP_CONNECTION_INFO) makes the kernel return what it has
recorded for this connection (retransmission count, RTT estimate, congestion window, ...)
as a struct tcp_connection_info (112 bytes).

This beats netstat because it needs no sudo and gives exact values for our socket only.
netstat reports system-wide totals, and on this Mac it prints only zeros without sudo.

The struct layout follows <netinet/tcp.h> in the macOS SDK.
"""

from __future__ import annotations

import socket
import struct
from dataclasses import asdict, dataclass

# This is a kernel struct, so read it in this CPU's byte order ("="), not network order ("!").
#   4B : state, snd_wscale, rcv_wscale, pad
#   13I: options, flags, rto, maxseg, snd_ssthresh, snd_cwnd, snd_wnd, snd_sbbytes,
#        rcv_wnd, rttcur, srtt, rttvar, (TFO bit field)
#   7Q : txpackets, txbytes, txretransmitbytes, rxpackets, rxbytes,
#        rxoutoforderbytes, txretransmitpackets
_FORMAT = struct.Struct("=4B13I7Q")
SIZE = _FORMAT.size  # 112

TCPS_ESTABLISHED = 4  # state number from <netinet/tcp_fsm.h>

# Python 3.13's macOS build has this constant; otherwise use the value from the header (0x106)
TCP_CONNECTION_INFO = getattr(socket, "TCP_CONNECTION_INFO", 0x106)


@dataclass(frozen=True)
class TcpInfo:
    state: int
    # tcpi_rto. The name says retransmission timeout, but in our measurements (2026-11-23) it was
    # always 0 once all data was ACKed. It looks like "the retransmit timer currently armed",
    # so it is not shown on screen until we confirm what it means.
    rto_ms: int
    srtt_ms: int  # smoothed RTT estimate
    rttvar_ms: int  # RTT variation. RTO = SRTT + 4 * RTTVAR
    snd_cwnd: int  # congestion window (bytes): how much may be in flight without an ACK. Shrinks on loss
    snd_ssthresh: int  # slow start threshold
    snd_sbbytes: int  # bytes left in the send buffer = sent but not yet ACKed + not yet sent
    tx_packets: int
    tx_bytes: int
    tx_retransmit_bytes: int
    tx_retransmit_packets: int  # ★ number of retransmitted segments
    rx_packets: int
    rx_bytes: int
    rx_out_of_order_bytes: int  # bytes that arrived out of order and were queued for reassembly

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
    """Read the current state of a connected TCP socket (socket.socket or asyncio's TransportSocket)."""
    raw = sock.getsockopt(socket.IPPROTO_TCP, TCP_CONNECTION_INFO, SIZE)
    return parse(raw)
