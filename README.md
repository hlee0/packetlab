# PacketLab

**See how TCP and UDP react to packet loss, side by side, in real time.**

PacketLab sends the same stream of numbered packets over TCP and UDP at the same time and measures, for every packet, whether it arrived and how long it took. With loss injected, the difference is plain:
**UDP shows the loss. TCP hides it by retransmitting, and pays for it in latency.**

![PacketLab dashboard, Recorded results tab: at 5% loss and +50 ms delay UDP lost 50 of 1000 packets while TCP lost none but retransmitted 95 segments](docs/images/dashboard-recorded.png)

*Recorded results tab: real measurements with kernel loss injection on macOS (5% loss, +50 ms delay).*

- Pure Python standard library (sockets and `asyncio`), no third-party packages
- Runs on Windows, macOS and Linux with one command
- The dashboard's HTTP server and Server-Sent Events are written by hand on top of `asyncio` sockets
- The TCP retransmission count is read straight from the sender's kernel

---

## Quick start

**Requirements:** Python 3.9 or newer. Nothing else to install.
If you don't have Python, install it from <https://www.python.org/downloads/> (on Windows, tick **Add python.exe to PATH** in the installer). Check with `py --version` on Windows or `python3 --version` on macOS/Linux.

Download the code (or use GitHub's **Code → Download ZIP** and unzip it), then open a terminal in that folder:

```bash
git clone https://github.com/hlee0/packetlab.git
cd packetlab
```

| OS | Command |
|---|---|
| Windows | `py -m packetlab` (or `python -m packetlab`) |
| macOS | `python3 -m packetlab` |
| Linux | `python3 -m packetlab` |

The server starts and the dashboard opens in your browser at <http://127.0.0.1:8080>. Press **Ctrl+C** in the terminal to stop.

The dashboard has two tabs:

- **Live**: press **Start experiment** to send packets over TCP and UDP from your own machine and watch the numbers and the per-packet latency chart update. Stop ends a run early.
- **Recorded results**: the measurements below, made with real packet loss. **Open this tab first.** On a single computer nothing is lost (see the next section), so without loss injection the Live tab shows TCP and UDP behaving the same.

If port 8080 is busy: `python -m packetlab --http-port 8081`. All options: `python -m packetlab --help`.

| Feature | Windows | macOS | Linux |
|---|---|---|---|
| Dashboard, live experiments, loss and latency for TCP and UDP | ✓ | ✓ | ✓ |
| TCP retransmission counter | N/A¹ | ✓ `TCP_CONNECTION_INFO` | ✓ `TCP_INFO` |
| Kernel loss/delay injection scripts | — | ✓ (admin) | —² |

¹ Windows has no way to read it from the Python standard library; the dashboard shows "N/A" and everything else works.
² Possible with Linux's `tc netem`, but not scripted in this project (see *Other operating systems* below).

![Live tab after a run on localhost without loss injection: both protocols delivered every packet](docs/images/dashboard-live.png)

*Live tab on localhost without loss injection: 0% loss for both, 0 retransmissions.*

---

## Why loss has to be injected

TCP and UDP only behave differently **when packets get lost**. Both ends of PacketLab run on one computer and talk over the loopback interface, which never drops a packet. Without help, TCP and UDP look identical.

So loss has to be created on purpose, and it has to happen **inside the operating system's kernel**. TCP retransmission is done by the sender's kernel. It only happens if the kernel itself sees a packet go missing; dropping packets in our own program would not trigger it.

Changing how the kernel handles packets needs administrator rights. On macOS, PacketLab uses the built-in packet filter (`pf`) with `dummynet`. The scripts touch only a dedicated sub-anchor (`com.apple/packetlab`) and a dedicated pipe, and `netem_off.sh` restores the original state. That restore is verified by `scripts/netem_check.sh`, which snapshots the pf configuration before and after and diffs them. Loss is applied only to packets going to the data ports, so TCP's ACKs are not dropped.

```bash
# macOS only, needs an administrator password
sudo scripts/netem_on.sh --loss 0.05 --delay 50     # 5% loss, +50 ms on the data ports
python3 -m packetlab                                  # then use the Live tab
sudo scripts/netem_off.sh                             # always turn it off afterwards
```

To repeat every measurement below in one go (about 5 minutes; it turns loss injection off at the end, even on Ctrl+C):

```bash
sudo python3 -m packetlab.matrix
```

Only the loss injection runs as root. The runner starts the PacketLab server as your normal user, and the results are written to `results/`.

**Other operating systems.** All measurements in this project were made on macOS. Linux has an equivalent kernel feature (`tc netem`), and on Windows the same is possible inside a Linux environment such as a Docker container. This project does not include or test scripts for those; on any OS, the **Recorded results** tab shows the macOS measurements without admin rights.

---

## Results

Measured on macOS 14.2.1 (Apple Silicon). Each run sends 1,000 packets (100 B payload, 100 packets/s) over TCP and UDP side by side. There are 3 runs per condition; the values are means. Raw data: [`results/`](results/) ([summary table](results/summary.md), [CSV](results/matrix.csv)).

| Injected loss | Added delay | UDP lost | TCP lost | TCP retransmissions | TCP p95 latency | UDP p95 latency |
|---|---|---|---|---|---|---|
| 0% | 0 ms | 0 | 0 | 0 | 0.4 ms | 0.4 ms |
| 1% | 0 ms | 7 | 0 | 13 | 0.4 ms | 0.4 ms |
| 5% | 0 ms | 49 | 0 | 45 | 27.5 ms | 0.4 ms |
| 10% | 0 ms | 101 | 0 | 73 | 254.5 ms | 0.4 ms |
| 0% | 50 ms | 0 | 0 | 0 | 51.1 ms | 51.1 ms |
| 1% | 50 ms | 10 | 0 | 16 | 57.6 ms | 51.0 ms |
| 5% | 50 ms | 50 | 0 | 95 | 241.6 ms | 51.1 ms |
| 10% | 50 ms | 102 | 0 | 171 | 358.4 ms | 51.1 ms |

*p95 latency* = the latency of the slowest 5% of packets. An average hides a few very late packets; p95 shows them.

![Bar chart: UDP packets lost vs TCP segments retransmitted per condition](results/chart_lost_vs_retransmitted.svg)

![Bar chart: p95 latency of TCP vs UDP per condition](results/chart_p95_latency.svg)

![Scatter plot: per-packet latency at 5% loss, +50 ms; TCP shows spikes, UDP stays flat with gaps](results/chart_latency_per_packet.svg)

### What the numbers show

1. **UDP exposes loss; TCP hides it.** UDP lost about the injected share in every condition. TCP delivered all 1,000 packets every time: the receiving application never saw a gap.
2. **TCP pays in latency.** UDP's latency stays at the injected delay whatever the loss. TCP's p95 latency grows with loss, up to 358 ms at 10% / +50 ms. The cause is **head-of-line blocking**: TCP delivers bytes in order, so when one segment is lost, every packet behind it waits in the receive buffer until the retransmission arrives. That is the sloped "ramp" in the per-packet chart.
3. **There are two sizes of spikes.** In the 5% / +50 ms run most are short, reaching about 100 ms (roughly one extra round trip), and two are ramps reaching about 400 ms. This fits fast retransmission (short) and retransmission timeouts (long): netstat counted both kinds of events. That mapping is an interpretation; we did not trace the cause of each individual spike.
4. **Retransmissions ≠ lost packets.**
   - With +50 ms delay TCP retransmitted 1.6–1.9× as many segments as UDP lost packets. A likely reason is *unnecessary* retransmissions: the receiver reported about 54 duplicates per run (DSACK) at 5% / +50 ms, meaning that data had already arrived. netstat is system-wide, so treat these counts as approximate.
   - With 0 ms delay the ratio was 1.9× at 1% loss but only 0.9× at 5% and 0.7× at 10%. TCP is a byte stream, so one retransmitted segment can carry several of our packets: at 10% it carried 536 B on average, about 4.5 packets of 118 B.
   - TCP and UDP lose different random packets, so the two counts are not expected to match exactly.
5. **The retransmission count was cross-checked.** The per-socket kernel counter equaled the system-wide `netstat -s -p tcp` difference in 14 of the 18 runs with loss, and differed by 1–2 in the other 4. netstat also counts other programs' traffic, which can explain the difference.

---

## How it works

```
                        ┌──────────── python -m packetlab (one asyncio event loop) ─────────────┐
 browser ◀─HTTP/SSE :8080┤ dashboard (hand-written HTTP/1.1 + Server-Sent Events)                │
   │  "Start experiment" │ experiment runner ──TCP :9001──▶ TCP receiver ┐                       │
   └────────────────────▶│                   ──UDP :9002──▶ UDP receiver ├─▶ per-flow statistics │
                         │ TCP retransmit counter ──UDP :9003 (control)──┘                       │
                         └───────────────────────────────────────────────────────────────────────┘
```

**Packet format.** An 18-byte header (`struct` format `"!HBBIQH"`, network byte order) carries a magic number, version, protocol, a sequence number and the send time in nanoseconds, followed by padding. Every packet is at most 1,200 bytes, which avoids IP fragmentation.

- **UDP** keeps message boundaries: one datagram is one packet.
- **TCP** is a byte stream: one `send()` does not map to one `recv()`. The receiver reads exactly 18 header bytes, then exactly `payload_len` more (framing).

**What the dashboard shows** for each protocol (kept deliberately small):

- **Loss rate:** holes in the sequence numbers, as the receiving application sees them.
- **Retransmissions** (TCP only): read from the sender's kernel; UDP never resends.
- **Latency, average and p95:** one-way latency per packet (sender and receiver share one clock, so receive time minus send time). p95 is the latency of the slowest 5% of packets.
- **A per-packet latency chart**, where lost UDP packets and TCP's waiting packets are visible.

**Retransmissions** happen in the *sender's* kernel, so the receiver cannot see them. The sender reads its own socket's counters every 200 ms and reports them over a separate UDP control channel. On macOS it uses `getsockopt(TCP_CONNECTION_INFO)`, on Linux `getsockopt(TCP_INFO)`. The control port is excluded from loss injection.

**Dashboard.** `http_raw.py` parses HTTP requests by hand: the request line, headers up to the blank line, and a body of exactly `Content-Length` bytes. That is the same framing problem as the TCP packets. Live updates use Server-Sent Events, a response whose body never ends and carries one `data: {json}` message every 0.25 s. A drop-in alternative on the standard `http.server` exists for comparison (`--http stdlib`). Charts are drawn on a `<canvas>` without libraries.

More detail: [docs/DESIGN.md](docs/DESIGN.md).

### Project layout

```
packetlab/     protocol.py (packet format)   tcp_receiver.py / udp_receiver.py   sender.py
               stats.py (per-flow metrics)   tcpinfo.py (kernel TCP counters)    control.py
               server.py / __main__.py       dashboard_core.py, http_raw.py, http_fallback.py
               experiment.py (Start button)  matrix.py (experiment runner)       report.py (tables, charts)
web/           index.html, app.js
scripts/       netem_on.sh, netem_off.sh, netem_check.sh (macOS loss injection), netstat_retrans.sh
results/       recorded measurements, summary table, charts
tests/         pytest suite, including an end-to-end run of `python -m packetlab`
docs/          DESIGN.md, ai-log.md, images/
```

### Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```

GitHub Actions runs the suite on Windows, macOS and Linux with Python 3.9 and 3.13 (`.github/workflows/tests.yml`).

### Limitations

- All measurements use the loopback interface of one machine. A real network adds its own delay and loss patterns.
- Loss injection is scripted for macOS only.
- The receiver cannot tell that the very last packets of a UDP stream were lost (nothing arrives after them). The experiment runner therefore computes UDP loss from the number actually sent.

---

## AI usage

This project was built with an AI coding assistant. [docs/ai-log.md](docs/ai-log.md) summarizes my requests and decisions, what the AI did, and the AI mistakes that were corrected.
