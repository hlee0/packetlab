"""Read the kernel's internal state for one TCP socket (retransmissions, RTT, cwnd).

TCP retransmission happens inside the sending side's kernel, so the only way to count it is to
ask the kernel. Each OS exposes this differently:

- macOS: getsockopt(IPPROTO_TCP, TCP_CONNECTION_INFO) -> struct tcp_connection_info (112 bytes)
- Linux: getsockopt(IPPROTO_TCP, TCP_INFO)            -> struct tcp_info (we read 216 bytes)
- Windows and others: the Python standard library has no way to read it -> TcpInfoUnavailable.
  The dashboard then shows "N/A" and everything else keeps working.

Neither call needs root, and both give exact values for our socket only (netstat reports
system-wide totals, and on macOS it prints only zeros without sudo).
"""

from __future__ import annotations

import socket
import struct
import sys
from dataclasses import asdict, dataclass

IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
SUPPORTED = IS_MAC or IS_LINUX


class TcpInfoUnavailable(OSError):
    """This OS gives no way to read TCP kernel counters from Python."""


@dataclass(frozen=True)
class TcpInfo:
    """The kernel counters PacketLab uses. The structs hold many more (RTT, cwnd, ...), not read here."""

    state: int
    snd_sbbytes: int  # bytes not yet ACKed by the peer (sent but unACKed + not sent yet)
    tx_packets: int  # data segments sent, including retransmissions
    tx_bytes: int
    tx_retransmit_bytes: int
    tx_retransmit_packets: int  # ★ number of retransmitted segments

    def to_dict(self) -> dict:
        return asdict(self)


# --- macOS --------------------------------------------------------------------
# struct tcp_connection_info from <netinet/tcp.h> in the macOS SDK.
# This is a kernel struct, so read it in this CPU's byte order ("="), not network order ("!").
#   4B : state, snd_wscale, rcv_wscale, pad
#   13I: options, flags, rto, maxseg, snd_ssthresh, snd_cwnd, snd_wnd, snd_sbbytes,
#        rcv_wnd, rttcur, srtt, rttvar, (TFO bit field)
#   7Q : txpackets, txbytes, txretransmitbytes, rxpackets, rxbytes,
#        rxoutoforderbytes, txretransmitpackets
_MAC = struct.Struct("=4B13I7Q")
SIZE = _MAC.size  # 112
MAC_ESTABLISHED = 4  # TCPS_ESTABLISHED in <netinet/tcp_fsm.h>
# Python 3.13's macOS build has this constant; otherwise use the value from the header (0x106)
TCP_CONNECTION_INFO = getattr(socket, "TCP_CONNECTION_INFO", 0x106)


def parse(raw: bytes) -> TcpInfo:
    """Parse macOS struct tcp_connection_info."""
    if len(raw) < SIZE:
        raise ValueError(f"tcp_connection_info must be {SIZE} bytes (got {len(raw)})")
    v = _MAC.unpack_from(raw)
    return TcpInfo(
        state=v[0],
        snd_sbbytes=v[11],
        tx_packets=v[17],
        tx_bytes=v[18],
        tx_retransmit_bytes=v[19],
        tx_retransmit_packets=v[23],
    )


# --- Linux --------------------------------------------------------------------
# struct tcp_info from <linux/tcp.h>, up to tcpi_bytes_retrans (kernel 4.19+). Every field sits at
# its natural alignment, so "=" (no padding) gives the same offsets as the C struct.
#   8B  : state, ca_state, retransmits, probes, backoff, options, wscale bits, misc bits
#   24I : rto, ato, snd_mss, rcv_mss, unacked, sacked, lost, retrans, fackets,
#         last_data_sent, last_ack_sent, last_data_recv, last_ack_recv,
#         pmtu, rcv_ssthresh, rtt, rttvar, snd_ssthresh, snd_cwnd, advmss, reordering,
#         rcv_rtt, rcv_space, total_retrans
#   4Q  : pacing_rate, max_pacing_rate, bytes_acked, bytes_received
#   6I  : segs_out, segs_in, notsent_bytes, min_rtt, data_segs_in, data_segs_out
#   4Q  : delivery_rate, busy_time, rwnd_limited, sndbuf_limited
#   2I  : delivered, delivered_ce
#   2Q  : bytes_sent, bytes_retrans
_LINUX = struct.Struct("=8B24I4Q6I4Q2I2Q")
LINUX_SIZE = _LINUX.size  # 216
LINUX_MIN_SIZE = 104  # up to tcpi_total_retrans, present in every kernel we care about
LINUX_ESTABLISHED = 1  # TCP_ESTABLISHED in <netinet/tcp.h>
TCP_INFO = getattr(socket, "TCP_INFO", 11)


def parse_linux(raw: bytes) -> TcpInfo:
    """Parse Linux struct tcp_info."""
    if len(raw) < LINUX_MIN_SIZE:
        raise ValueError(f"tcp_info must be at least {LINUX_MIN_SIZE} bytes (got {len(raw)})")
    # Older kernels return a shorter struct; the missing newer fields read as 0.
    v = _LINUX.unpack_from(raw.ljust(LINUX_SIZE, b"\x00"))
    mss = v[10]
    return TcpInfo(
        state=v[0],
        # unacked segments + bytes still waiting in the send buffer; 0 means everything was ACKed
        snd_sbbytes=v[12] * mss + v[38],
        tx_packets=v[41],  # data_segs_out
        tx_bytes=v[48],
        tx_retransmit_bytes=v[49],
        tx_retransmit_packets=v[31],  # total_retrans
    )


# --- common -------------------------------------------------------------------

TCPS_ESTABLISHED = MAC_ESTABLISHED if IS_MAC else LINUX_ESTABLISHED


def read(sock) -> TcpInfo:
    """Read the current state of a connected TCP socket (socket.socket or asyncio's TransportSocket).

    Raises TcpInfoUnavailable on operating systems that do not support it.
    """
    if IS_MAC:
        return parse(sock.getsockopt(socket.IPPROTO_TCP, TCP_CONNECTION_INFO, SIZE))
    if IS_LINUX:
        return parse_linux(sock.getsockopt(socket.IPPROTO_TCP, TCP_INFO, LINUX_SIZE))
    raise TcpInfoUnavailable(f"TCP kernel counters are not available on {sys.platform}")
