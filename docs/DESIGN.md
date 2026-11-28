# PacketLab Design

Send the same packet flow over TCP and UDP at the same time, inject loss/delay, and show in real time how differently the two protocols react.

**Core message:** with loss injected, UDP shows its loss rate as is, while TCP keeps the loss rate at 0% but pays with **retransmissions and latency spikes**. In other words, TCP hides loss behind retransmission.

## 1. Structure and ports

Everything runs on one machine (localhost). Submission is a GitHub link that the professor downloads and runs on an unknown OS (announced 2026-11-28), so:

- **One command on Windows, macOS and Linux:** `python -m packetlab` starts the server and dashboard and opens the browser. Python 3.9+ (3.9 is what macOS ships), standard library only, no `.sh` needed.
- OS-specific features degrade gracefully: the TCP retransmit counter shows "N/A" where the OS gives no way to read it.
- Tested on all three OSes by GitHub Actions (`.github/workflows/tests.yml`), including an end-to-end run of `python -m packetlab` (`tests/test_cli.py`).

```
sender.py ──TCP :9001──▶ ┌ server.py (one asyncio loop) ┐ ──HTTP/SSE :8080──▶ browser dashboard
          ──UDP :9002──▶ │  TCP receive / UDP receive    │
          ──UDP :9003──▶ │  control channel (retransmits)│
                         │  stats / dashboard server     │
                         └───────────────────────────────┘
```

**Browser-first usage (decided 2026-11-25):** the dashboard has a "Start experiment" button. Pressing it makes the server process run the sender code (`send_both`, etc.) inside the same asyncio loop. Packets still cross lo0 on ports 9001/9002, so loss/delay injection applies unchanged. The terminal is only needed to run the server and netem (sudo). The `sender.py` CLI stays as well.

| Port | Purpose | Loss/delay injected? |
|---|---|---|
| 9001/tcp | data (TCP) | yes |
| 9002/udp | data (UDP) | yes |
| 9003/udp | control: the sender reports the TCP retransmit counter every 200ms (JSON) | no (must stay clean) |
| 8080/tcp | dashboard HTTP + SSE | no |
| 9101/9102 | (alternative) proxy.py | — |

- The sender sends the same seq flow over TCP and UDP at the same time. The TCP socket has `TCP_NODELAY` set to turn off Nagle's algorithm.

## 2. Packet format

The `struct` format is `"!HBBIQH"`: an 18-byte header in network byte order (big-endian).

| Field | Size | Content |
|---|---|---|
| magic | 2B | `0x504C` ("PL") |
| version | 1B | 1 |
| proto | 1B | 0=TCP, 1=UDP |
| seq | 4B | sequence number (uint32) |
| send_ts_ns | 8B | send time from `time.time_ns()` |
| payload_len | 2B | length of the padding that follows |
| payload | N B | padding; the whole packet is limited to 1200B |

- **TCP:** a byte stream with no message boundaries. Read the 18B header, then read `payload_len` more bytes (`readexactly`).
- **UDP:** one datagram is one packet. The datagram length must equal `18 + payload_len` exactly.

## 3. Metrics

| Metric | TCP | UDP |
|---|---|---|
| loss rate (seq holes) | always 0% (hidden by retransmission) | yes |
| **retransmitted packets (required)** | yes | n/a (never resends) |
| latency avg and p95 (the slowest 5% of packets) | yes (spikes on retransmission) | yes |
| per-packet latency chart | yes | yes (gaps = lost packets) |

**Simplified on 2026-11-28 (author's decision):** only the metrics above, which the author can explain, are computed and shown. Removed everywhere (dashboard, recorded results, README, code): throughput, reordering/duplicate counts, RFC 3550 jitter, the kernel's SRTT and congestion window, and the peer address. Duplicates are still filtered so they do not distort the loss rate.

### TCP retransmit counter (required feature)

Checked on 2026-11-18 on this Mac (Darwin 23): running `netstat -s -p tcp` without sudo prints 0 for every counter. So there are two sources.

1. **Primary source: per-socket kernel counters (no sudo, exact values for our one connection)**
   - macOS: `getsockopt(IPPROTO_TCP, TCP_CONNECTION_INFO)`, field `tcpi_txretransmitpackets`. The 112-byte struct is parsed with `"=4B13I7Q"`; confirmed working on this Mac.
   - Linux: `getsockopt(IPPROTO_TCP, TCP_INFO)`, field `tcpi_total_retrans` (216-byte struct `"=8B24I4Q6I4Q2I2Q"`). Verified in CI.
   - Windows: not readable from the Python standard library → the dashboard shows "N/A".
   - The sender reports this value to the server over 9003/udp, and the server shows it on the dashboard.
2. **Cross-check: difference in "data packets retransmitted" from `sudo netstat -s -p tcp` before and after an experiment**
   - Measured by the experiment script and put in the report table.
   - It is a system-wide counter, so other apps' traffic can be mixed in.

## 4. Dashboard HTTP: hand-written, with a swappable http.server fallback

The HTTP handling is kept separate from the dashboard logic.

```
dashboard_core.py   # transport-independent: routing table, static files, stats snapshot -> SSE message string
http_raw.py         # default: parses request line/headers by hand with asyncio.start_server, streams SSE
http_fallback.py    # fallback: http.server.ThreadingHTTPServer (separate thread)
server.py --http raw|stdlib
experiment.py       # "Start experiment" button: validates parameters + runs the sender in the server loop (thread-safe)
```

| Path | Method | Content |
|---|---|---|
| `/` , `/app.js` | GET | static files (`web/`, fixed list only) |
| `/api/stats` | GET | current stats snapshot as JSON |
| `/api/run` | GET / POST | experiment status / start an experiment (JSON body, 409 if one is running) |
| `/api/stop` | POST | stop the running experiment (JSON content type, 409 if nothing is running) |
| `/api/samples` | GET | all per-packet (seq, ms) samples of the latest flows (used by the matrix runner) |
| `/recorded.json` | GET | `results/recorded.json`, shown in the "Recorded results" tab |
| `/events` | GET | SSE: every 0.25 s, stats + new latency samples (seq, ms) + experiment status |

- `POST /api/run` only accepts `Content-Type: application/json`. This stops other websites from secretly starting an experiment with a form (CSRF). For a JSON request the browser first sends a CORS check (preflight), which our server does not allow.
- The dashboard binds to 127.0.0.1 only. The chart is drawn directly on a canvas with no external library (works even if the presentation room is offline).

- `snapshot()` in stats takes the lock and returns a copy of the dict, so reading from the fallback thread is safe.
- **Switch criterion:** if SSE updates with the raw implementation are not stable by the evening of 11/27, switch to stdlib. This exception applies to the dashboard only; the TCP/UDP data path keeps using socket/asyncio.
- **Decision (11/28):** raw stays the default. It ran stably in every browser test, and the end-to-end test passes with both `--http raw` and `--http stdlib`.

## 5. Loss/delay injection (macOS)

### Primary method: dummynet (`dnctl` + a `pfctl` sub-anchor)

**The main ruleset is never touched** (changed 2026-11-23).
- The default macOS `/etc/pf.conf` is loaded automatically at boot and contains `dummynet-anchor "com.apple/*"`.
- The comments in the same file say not to flush the main ruleset.
- So our rules go only into the sub-anchor `com.apple/packetlab`, which the wildcard evaluates.

```
netem_on.sh  --loss 0.05 --delay 50 --target both|tcp|udp
  1) check that the main ruleset has dummynet-anchor "com.apple/*" (abort if not)
  2) dnctl pipe 9000 config delay .. plr ..
  3) load "dummynet in quick on lo0 proto {tcp,udp} ... port {9001,9002} pipe 9000" into anchor com.apple/packetlab
  4) (first time only) pfctl -E -> save the returned token in /var/run/packetlab-netem.state
netem_off.sh   (safe to run many times)
  1) load an empty ruleset into the anchor + -F dummynet   (removes only our rules)
  2) dnctl pipe delete 9000                                (removes only our pipe, other pipes stay)
  3) pfctl -X <token>                                      (releases only the reference we took)
```

`pfctl -E` and `-X` use reference counting, so if the system already had pf enabled, that state is left alone.

### netem_off.sh verification procedure (milestone 4)

The user runs sudo in a terminal. The procedure is implemented as `scripts/netem_check.sh`.

1. `snapshot before`: save the following output to a file, leaving out values that change by themselves (counters, uptime).
   - pf status (Enabled/Disabled)
   - enable reference list (`pfctl -s References`)
   - main ruleset: `pfctl -s rules`, `-s nat`, `-s dummynet`
   - list of com.apple sub-anchors and the rules in our anchor
   - `dnctl list`
2. Run `netem_on.sh` and check that the state **really changed** (the pipe and anchor rules must exist).
3. Run `netem_off.sh` and save `snapshot after`.
4. Pass if `diff before after` is empty.
5. Functional check: sending 1000 UDP packets with no loss injected must give 0% loss.
6. Failure paths: if on fails midway, or off runs twice, the state must still return to the original without errors (idempotency).

### Experiment matrix (milestone 6)

`sudo python3 -m packetlab.matrix` (macOS) runs every condition, loss 0/1/5/10% × delay 0/50 ms, 3 runs each:

1. `netem_on.sh` with the condition's loss/delay
2. `POST /api/run` on the server (TCP and UDP side by side, 1000 packets at 100/s), wait until done
3. read `/api/stats` and `/api/samples`; `netstat -s -p tcp` before/after as a cross-check
4. `netem_off.sh` at the end, also on Ctrl+C or an error

- Only loss injection runs as root. If no server is running, the runner starts `python -m packetlab` as the normal user (`sudo -u $SUDO_USER`), so the web server never runs as root; the result files are handed back to the user with `chown`.
- The runner talks to the server with a small HTTP client written on a plain TCP socket (no HTTP library).
- Outputs in `results/` (committed): `recorded.json` (also the data for the dashboard's **Recorded results** tab, so the real measurements can be viewed on any OS without admin rights), `matrix.csv`, `summary.md`, and SVG charts made by `packetlab/report.py` (standard library only).
- `--dry-run` skips loss injection and netstat, so the pipeline is testable on any OS (`tests/test_matrix.py`).

### Alternatives

- **proxy.py:** an application-level proxy that can add loss and delay for UDP. For TCP the proxy terminates the connection, so injecting loss would break the stream instead of causing retransmission. So it can only add delay to TCP.
- **Network Link Conditioner:** unclear whether it applies to loopback, so it is kept for reference only.

## 6. Directories

```
packetlab/   protocol.py tcp_receiver.py udp_receiver.py control.py stats.py server.py sender.py experiment.py dashboard_core.py http_raw.py http_fallback.py proxy.py tcpinfo.py
web/         index.html app.js
scripts/     netem_lib.sh netem_on.sh netem_off.sh netem_check.sh netstat_retrans.sh
tests/       pytest
docs/        DESIGN.md ai-log.md
```

## 7. Milestones (2026-11-18 to 12-01)

Re-planned on 11/28 after the submission announcement (GitHub link + screenshots, the professor runs it themself, no presentation):

| Date | Work |
|---|---|
| 11/28 | **Required 1:** cross-platform one-command run, Stop button, OS-dependent tcpinfo, CI on 3 OSes |
| 11/29 | Experiments (milestone 6): one-command matrix runner on the Mac (sudo once), CSV + SVG chart, **"Recorded results" view** so the real measurements can be seen on any OS without admin rights |
| 11/30 | **Required 2:** README (screenshots, how to run per OS, requirements, results table and chart, why loss injection is needed) + privacy check |
| 12/01 | User confirms → GitHub repo (private first, CI on 3 OSes) → public → submit |
| if time | **Optional 3:** Docker mode (`docker compose up`, tc netem in the container, slider in the web UI, host settings untouched) |

Original plan:

Each step ends with test -> commit -> entry in `docs/ai-log.md`.

| # | Dates | Content | Done when |
|---|---|---|---|
| 1 | 11/18–19 | `protocol.py` | tests for pack/unpack round trip, byte layout, rejecting bad input |
| 2 | 11/20–21 | TCP receive + sender (TCP) | 1000 packets received in order, framing tests for glued/split packets |
| 3 | 11/22–23 | UDP receive + sender (UDP) + `stats.py` | unit tests for loss, reordering, jitter |
| 4 | 11/24–25 | loss injection + **retransmit counter** | netem scripts and off verification pass, retransmit count rises in `tcpinfo.py`, cross-checked with sudo netstat |
| 5 | 11/26–28 | dashboard (raw HTTP/SSE) + start button | latency chart, loss rate, **TCP retransmit count** shown live, experiments started from the browser. Decide on 11/27 whether to switch to stdlib |
| 6 | 11/29–30 | experiments | results captured for loss 0/1/5/10% × delay 0/50ms |
| 7 | 12/01 | **README + GitHub publication** | README with how to run, screenshots and results. Check for personal data and secrets before publishing. Create the repo and push only after the user confirms |
