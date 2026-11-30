# AI Usage Log

For each step, a short record of **my request / what the AI did / what I learned**.
"What I learned" is drafted by the AI; I read it and rewrite it in my own words.

---

## Step 0 — Project rules and design (2026-11-18)

**Request**
- Write the project rules in CLAUDE.md
- Design the structure, ports, packet format, how to inject loss on a Mac, and a two-week milestone plan

**What the AI did**
- Wrote CLAUDE.md and committed it
- Wrote docs/DESIGN.md
- Applied my feedback
  - Made the TCP retransmit counter a required feature
  - A structure that can switch to http.server
  - A verification procedure for netem_off
  - Added a README and GitHub publication step
- Facts confirmed
  - On this Mac, `netstat -s -p tcp` without sudo prints 0 for every counter
  - So the per-socket `TCP_CONNECTION_INFO` became the primary source (confirmed working)

**What I learned (draft)**
- TCP is a byte stream with no message boundaries → we must cut messages ourselves with a length field (framing)
- With UDP one datagram is one message, but the app must detect loss and reordering itself (seq numbers)
- Loss must be injected in the kernel (dummynet) for TCP retransmission to actually happen
  - Injecting it in a proxy terminates the TCP connection there, so the stream breaks instead of retransmitting

---

## Step 1 — Milestone 1: packet format (2026-11-18)

**Request**
- Write protocol.py and its tests
- Afterwards, explain how the struct format works

**What the AI did**
- Wrote `packetlab/protocol.py`
  - `encode`
  - `decode_header`: for TCP framing
  - `decode`: for UDP datagrams
  - `make_packet`
- Wrote `tests/test_protocol.py` (19 pytest tests pass)
  - round-trip conversion
  - byte layout (big-endian)
  - boundary values
  - rejecting bad magic / version / proto / length

**What I learned (draft)**
- Each letter of the `struct` format `"!HBBIQH"` is one integer of a fixed size
  - `!` means big-endian with no padding → the header is exactly 18 bytes
- Big-endian (network byte order) sends the most significant byte first
  - an agreement so that different CPUs read the same value
- Why UDP packets stay at 1200B or less: to avoid IP fragmentation
  - once fragmented, losing a single fragment loses the whole datagram

---

## Step 2 — Milestone 2: TCP receive + send (2026-11-23)

**Request**
- "Next" (continue with milestone 2)

**What the AI did**
- `packetlab/tcp_receiver.py`
  - `read_packet`: framing that reads the 18B header with `readexactly`, then the payload
  - connection handling: clean close (FIN), reset (RST) and bad data each handled
- `packetlab/sender.py`
  - sets `TCP_NODELAY`
  - rate control based on target send times
  - backpressure with `drain()`
- `packetlab/server.py`: prints a summary to the console every second (temporary aggregator)
- 10 tests in `tests/test_tcp.py`
  - glued packets, split packets, chunks crossing boundaries
  - EOF handling
  - 1000 packets received in order over a real socket
  - rate limiting, Nagle off
  - isolating a misbehaving client
  - 29 tests pass in total
- Checked by actually running it
  - sent 300 → received 300, no ordering problems, average latency about 0.2ms
  - "connection refused" message when no server is running

**What I learned (draft)**
- In TCP, one `send` does not map to one `recv`
  - the app has to create packet boundaries itself with a length field
- `writer.write()` only puts data into the kernel send buffer; kernel TCP handles retransmission and ordering
  - when the buffer is full, `drain()` waits (an effect of flow control / congestion control)
- Two ways a connection ends
  - a clean close is FIN → seen as EOF on the receiving side
  - a forced close is RST → `ConnectionResetError`
  - sending a SYN to a port with no server gets an RST back, so the connection is refused

---

## Step 3 — Milestone 3: UDP receive + statistics (2026-11-23)

**Request**
- "Continue with milestone 3"

**What the AI did**
- `packetlab/stats.py`
  - aggregates per flow (transport protocol, sender address)
    - loss (seq holes), reordering, duplicates
    - latency avg / p95, RFC 3550 jitter, throughput over the last second
  - `StatsHub`: protected by a lock (for the fallback thread), gives the latest flow per protocol, cleans up old flows
- `packetlab/udp_receiver.py`: `DatagramProtocol`, `SO_RCVBUF` 1MB, bad datagrams are counted and ignored
- `packetlab/sender.py`
  - added UDP sending; `--proto both` (default) sends TCP and UDP at the same time
  - moved the rate control into `_paced`
- `packetlab/server.py`: receives TCP and UDP together, prints a per-protocol summary every second
- 15 tests added (11 in `test_stats.py`, 4 in `test_udp.py`), 44 pass in total
- Checked by actually running it
  - sent 400 of each at the same time → no loss on either side
  - average latency: TCP about 0.19ms, UDP about 0.14ms

**What I learned (draft)**
- UDP has no connection
  - `sendto()` succeeds even with no server
  - the sender cannot know what was received; the receiver has to infer loss from seq
- seq alone cannot tell that the very last packets were lost
  - no way to tell "not here yet" from "gone"
- Even without loss, UDP latency is a little lower than TCP's
  - because TCP does extra work such as ACK processing and buffer management
- Jitter means "how uneven the latency is"; RFC 3550 computes it as a 1/16 exponential average

---

## Step 4 — Milestone 4: loss injection + TCP retransmit counter (2026-11-23)

**Request**
- "Continue with milestone 4"
- Verify that netem_off.sh restores the original state

**What the AI did**
- `tcpinfo.py`: reads per-socket retransmit count, SRTT and cwnd with `TCP_CONNECTION_INFO` (no sudo needed)
- `control.py`: the sender reports to the server every 200ms over the control channel (UDP 9003)
- sender: before closing the socket, waits until all data is ACKed, then sends a final report
- `scripts/netem_on|off|check.sh`, `netstat_retrans.sh`
  - uses only the sub-anchor `com.apple/packetlab` instead of the main ruleset (based on the comments in `/etc/pf.conf`)
- 59 tests pass
- **sudo verification (run by me)**
  - every item in `netem_check.sh` passed
    - after off, the state equals the original
    - running off twice gives the same state
  - sent 1000 packets with 5% loss + 20ms delay
    - TCP retransmitted 96 segments (1096 sent)
    - SRTT 20ms
    - the `sudo netstat` difference was also 21378 − 21282 = **96**, an exact match

**What I learned (draft)**
- TCP retransmission happens in the sending side's kernel
  - the receiver sees 0% loss, but the sender's counters keep a trace
- 96 retransmissions is about twice the simple estimate (1000 × 5% = 50)
  - a retransmitted segment can itself be lost again
  - a timeout or tail loss probe can resend several segments at once
  - → find the cause during the experiment step
- `pfctl -E/-X` is reference-counted, so I can release exactly what I enabled
- Mistake: I typed other commands into the terminal where the server was running
  - while a foreground program owns the terminal, input does not reach the shell
  - → use separate terminals for the server and for experiments
- Note: the pfctl warning shown when running netem_on.sh ("-f may flush the main ruleset")
  - a generic warning pfctl always prints
  - we only load into a sub-anchor, and the check confirmed the main ruleset was unchanged

**Server-side results (same experiment, final line)**

| | Received | Lost | Avg latency | p95 latency | Jitter | Retransmits |
|---|---|---|---|---|---|---|
| TCP | 1000 | 0 (0.0%) | 34.26ms | 101.38ms | 0.77ms | 96 |
| UDP | 942 | 58 (5.8%) | 20.24ms | 21.10ms | 0.62ms | — |

- Core message confirmed: UDP shows its loss as is, while TCP keeps 0% loss and pays in latency
- TCP average latency is 14ms more than the injected 20ms → head-of-line blocking
  - when one segment is lost, packets that arrive after it also wait in the receive buffer until the retransmission arrives
  - so not only the lost packet but many packets get delayed together
- p95 latency went from about 210ms early in the experiment to about 101ms at the end
  - guess: early in the connection the RTT estimate is not settled, so the retransmission timer is long and recovery was slow
  - → check over time during the experiment step

---

## Step 5 — Dashboard + in-browser experiment button (2026-11-25)

**My request**
- "Is it always going to be terminal-only?" → decided on a browser-first approach, added a "Start experiment" button to the dashboard

**What the AI did**
- `experiment.py`: validates button experiment parameters, runs the sender code inside the server's asyncio loop (rejects concurrent runs)
- `dashboard_core.py`: routing (`/`, `/app.js`, `/api/stats`, `/api/run`, `/events`), builds SSE messages
  - each client has a cursor, so only new (seq, latency) samples are sent
- `http_raw.py`: parses the HTTP request line/headers/Content-Length body by hand on asyncio sockets, streams SSE
- `http_fallback.py`: the same core wrapped in http.server as a fallback (`server.py --http stdlib`)
- `web/index.html`, `web/app.js`: loss rate and retransmit cards, per-packet latency scatter plot (drawn on canvas, no external library)
- Updated DESIGN.md sections 1, 4 and 7 with the button and the route table
- 77 tests pass (both raw and stdlib checked with the same tests)
- Ran a 1000-packet experiment from the browser button → 0% loss, 0 retransmits (no loss injected), live updates confirmed

**What I learned (draft)**
- HTTP is just text on top of TCP: where a request ends is decided by the blank line and Content-Length → the same framing problem as our data packets
- SSE: the response body keeps going with no Content-Length. Each `data: ...` followed by a blank line is one message
- Accepting only `application/json` on POST stops other sites from secretly starting an experiment (CSRF)
- Even with no loss injected, latency sometimes jumps to 30ms → Mac/Python scheduling noise, not the network. Keep in mind when interpreting results

## Step 5-1 — UI and messages switched to English (2026-11-25)

**My request**
- It's an English-taught course, so everything has to be in English
- Shared a dashboard screenshot of the 5% loss + 20ms delay experiment: TCP 0% loss with 103/1103 retransmits, UDP 5.7% loss (943/1000), p95 TCP 101ms vs UDP 21ms

**What the AI did**
- All user-facing text in English: dashboard (index.html, app.js), API error messages, server/sender console logs, CLI help, netem script output
- Code comments and docstrings stayed Korean per the CLAUDE.md rule at the time (waiting for my decision)
- Separate summary sentence when there is no loss, fixed the dropdown width
- 77 tests pass, English page checked in the browser

**What I learned (draft)**
- On the dashboard chart, TCP latency twice shoots up to about 350ms and then slopes back down
  - packets queue up behind a lost segment until it is retransmitted → the earlier a packet was sent, the longer it waits (head-of-line blocking)
  - over the same stretch, UDP only has missing dots and its latency stays at 20ms

## Step 5-2 — Comments and docs switched to English (2026-11-26)

**My request**
- "Comments and docs in English too"

**What the AI did**
- Changed the CLAUDE.md rule: comments in English, everything in the repository in English (chat explanations stay in Korean)
- Translated every code comment and docstring (packetlab/, tests/, web/, scripts/) and all of DESIGN.md and this log
- Code behavior unchanged; 77 tests pass

**What I learned (draft)**
- Keeping user-facing text and comments in one language from the start avoids a large translation pass later

## Step 6 — Cross-platform one-command run (2026-11-28)

**My request**
- Professor's announcement: submit a GitHub link + screenshots; the professor downloads and runs it (OS unknown, maybe Windows); no presentation
- New priorities: (1) cross-platform one-command run, (2) README, (3) Docker mode if possible. Show the plan first; I push to GitHub myself after checking

**What the AI did**
- Pointed out a problem first: without loss injection (admin rights), TCP and UDP look identical on the professor's machine → planned a "Recorded results" view for the Mac measurements (11/29)
- `python -m packetlab` (`packetlab/__main__.py`): starts server + dashboard and opens the browser; clear message for Python < 3.9 or a port already in use
- `tcpinfo.py`: macOS `TCP_CONNECTION_INFO`, Linux `TCP_INFO` (real retransmit counter), Windows → `TcpInfoUnavailable`; the dashboard shows "N/A"
- Fixed a hidden bug: on an unsupported OS the counter error would have happened inside a background task where nobody saw it; now it fails up front and reporting is switched off
- Stop button (`POST /api/stop`): cancels the experiment; the TCP side still closes cleanly with FIN
- `tests/test_cli.py`: runs `python -m packetlab` for real and drives an experiment over HTTP (raw and stdlib)
- `.github/workflows/tests.yml`: tests on Windows/macOS/Linux × Python 3.9/3.13 (runs after push)
- 87 tests pass; end-to-end also checked with this Mac's Python 3.9.6 and 3.10.2; Stop checked in the browser
- Recorded the 11/27 decision: the raw HTTP implementation stays the default

**What I learned (draft)**
- "Works on my machine" is not enough when someone else runs it: different OS, different Python version (macOS ships 3.9)
- Each OS exposes TCP internals differently (macOS `TCP_CONNECTION_INFO`, Linux `TCP_INFO`, Windows nothing in the standard library), but the retransmit counter exists in all the kernels
- Errors raised inside a background task are easy to miss; check preconditions before starting the task
- Cancelling an asyncio task still runs `finally` blocks, so a stopped TCP sender still sends FIN instead of leaving the connection hanging

## Step 7 — Experiment matrix + Recorded results view (2026-11-28)

**My request**
- "Start now" (the 11/29 plan: experiments and the Recorded results view)

**What the AI did**
- `packetlab/matrix.py`: one command (`sudo python3 -m packetlab.matrix`) runs loss 0/1/5/10% × delay 0/50 ms, 3 runs each
  - only loss injection runs as root; the web server is started as the normal user if it is not running
  - always runs `netem_off.sh` at the end, also on Ctrl+C or an error
  - talks to the server with a small HTTP client on a plain socket; netstat before/after as a cross-check
  - checks that the running server is new enough (has `/api/samples`)
- `packetlab/report.py`: `summary.md` table and three SVG charts (UDP lost vs TCP retransmitted, p95 latency, per-packet latency), standard library only, light and dark colors from a validated palette
- Dashboard: "Live" / "Recorded results" tabs; the recorded view has condition buttons, cards, the latency chart, and a table of all conditions; hover tooltip on the charts; validated TCP/UDP colors
- Fixed two layout bugs found while checking in the browser: a duplicated `</style>` tag, and `display: grid` overriding the `hidden` attribute
- `/api/samples` endpoint; `/recorded.json` served from `results/`
- 90 tests pass (dry-run pipeline, netstat parser, report without counters); checked with Python 3.9 too
- Charts and the recorded view were checked with synthetic data only; that data was deleted. The real results come from my sudo run

**What I learned (draft)**
- Running only the part that needs root as root (least privilege): the web server never runs as root
- netstat changes "packet"/"packets" with the number, so text output must be normalized before comparing
- A `finally` block is the right place to restore system state (pf) whatever happens

## Step 8 — Experiment results (milestone 6) (2026-11-28)

**My request**
- "Can't you run it in the terminal?" → the AI stopped the old server and typed `sudo python3 -m packetlab.matrix` into my terminal; I typed only the password (the AI does not enter passwords)

**What the AI did**
- Ran the matrix: loss 0/1/5/10% × delay 0/50 ms, 3 runs each, 1000 packets per protocol per run (24 runs, about 5 minutes); pf restored afterwards (state file gone)
- Committed `results/` (recorded.json, matrix.csv, summary.md, 3 SVG charts); checked they contain no personal information
- Checked the charts and the dashboard's Recorded results tab with the real data
- Analyzed the netstat sub-counters and the per-packet latency (below)

**Results (means of 3 runs)**

| Loss | Delay | UDP lost | TCP lost | TCP retransmits | TCP p95 | UDP p95 |
|---|---|---|---|---|---|---|
| 0% | 0 ms | 0 | 0 | 0 | 0.4 ms | 0.4 ms |
| 1% | 0 ms | 7 | 0 | 13 | 0.4 ms | 0.4 ms |
| 5% | 0 ms | 49 | 0 | 45 | 27.5 ms | 0.4 ms |
| 10% | 0 ms | 101 | 0 | 73 | 254.5 ms | 0.4 ms |
| 0% | 50 ms | 0 | 0 | 0 | 51.1 ms | 51.1 ms |
| 1% | 50 ms | 10 | 0 | 16 | 57.6 ms | 51.0 ms |
| 5% | 50 ms | 50 | 0 | 95 | 241.6 ms | 51.1 ms |
| 10% | 50 ms | 102 | 0 | 171 | 358.4 ms | 51.1 ms |

**Findings**
- Core message confirmed in every condition: UDP loses about the injected rate; TCP loses nothing but retransmits, and its p95 latency grows with loss while UDP's stays at the injected delay
- Cross-check: the per-socket counter (`TCP_CONNECTION_INFO`) and the system-wide `netstat` difference agree closely (corrected in step 13: exact in 14 of 18 lossy runs, off by 1–2 in 4; 0%/0 ms shows 2 in netstat, probably other apps' traffic)
- **Why retransmits ≠ lost packets (the open question from step 4)**
  - With +50 ms delay, TCP retransmits about 1.7–1.9× the lost packets. netstat shows many *DSACK* reports (54 per run at 5%, 95 at 10%) and *probe timeout → SACK-based rescue retransmit* (39 / 63). So about half the retransmissions were **spurious**: a tail-loss probe resent data that had actually arrived, and the receiver reported the duplicate with DSACK. 95 − 54 ≈ 41 needed retransmissions ≈ the ~50 losses
  - With 0 ms delay, TCP retransmits *fewer* segments than UDP loses (73 vs 101 at 10%). The retransmitted segments carried 536 B on average = about 4.5 of our 118-B packets: TCP is a byte stream, so one retransmission can carry the bytes of several waiting packets at once
- **Two kinds of latency spikes** (per-packet chart): short ones of about +1 RTT (fast/early retransmit after duplicate ACKs, ~100 ms at +50 ms delay) and long ramps of 250–400 ms (retransmission timeouts, counted as "retransmit timeout" in netstat: 8 per run at 10%/0 ms). The long ramps dominate p95
- The guess from step 4 ("p95 is higher early in the run because the RTO is not tuned yet") is **not supported**: p95 by quarter of a run shows no early-high pattern; it depends on when timeouts happen

**What I learned (draft)**
- "Retransmitted segments" is not "lost packets": TCP re-packetizes bytes, and some retransmissions are spurious (detected with DSACK)
- Two independent measurements agreeing (socket counter vs netstat) makes a number trustworthy
- A hypothesis has to be checked against data; the "initial RTO" guess turned out wrong

## Step 9 — README (required 2) (2026-11-28)

**My request**
- "Start now" (README: screenshots at the top, how to run per OS, requirements, results table and charts with retransmissions, why loss injection is needed and that macOS needs admin rights)

**What the AI did**
- `README.md`: screenshot at the top, quick start per OS (Python 3.9+, one command), feature table per OS (retransmit counter N/A on Windows), "Why loss has to be injected" (kernel-level loss, admin rights, pf restore verified), results table + 3 charts + 5 findings, how it works, layout, tests, limitations, AI usage
- Screenshots taken with headless Chrome and an empty temporary profile, so no personal tabs or bookmarks can appear: `docs/images/dashboard-recorded.png`, `docs/images/dashboard-live.png`
- Fixed the last x-axis label being cut off on the dashboard chart; the recorded system name now says "macOS 14.2.1" instead of the kernel name "Darwin"
- Privacy check: no personal strings or secrets in tracked files or screenshots. **Open:** my email is in the author field of every commit
- Found that iCloud "Optimize Mac Storage" had evicted 12 project files (reads stalled); downloaded them again
- Every README link and command checked; 90 tests pass

**What I learned (draft)**
- A README is for someone who has never seen the project: put the result first, then the one command to run it
- Git history keeps author emails; check them before making a repository public
- Keeping a project in an iCloud-synced folder can make files temporarily unavailable

## Step 10 — GitHub publication (2026-11-28)

**My request**
- Keep the commit email as is; created a private repository `hlee0/packetlab` on GitHub myself and gave the URL

**What the AI did**
- Put the real clone URL into the README, connected the remote, renamed the branch to `main`, pushed from my terminal (I handled any GitHub login myself)
- First CI run on GitHub Actions: all 6 jobs failed, for four separate reasons found in the logs:
  1. a test compared the macOS struct's state with the *current OS's* constant (fails on Linux/Windows) → test fixed
  2. `--http stdlib` did not start within 15 s on macOS CI: `http.server` does a reverse DNS lookup (`getfqdn`) at startup → skipped it
  3. Windows + Python 3.9: experiments never finished; the 3.9 Proactor loop sometimes never reports that a UDP transport closed → wait at most 2 s
  4. Ubuntu 26.04 has no Python 3.9 → test 3.9 on ubuntu-22.04; updated actions to drop the Node 20 deprecation warning
- Good news from the same run: the Linux `TCP_INFO` real-socket tests and the Windows end-to-end run passed on the first try
- Second CI run: 5 of 6 jobs passed. Windows + Python 3.9 still failed: its default Proactor event loop delivered only the first UDP datagram → on Windows with Python < 3.10 only, PacketLab switches to the Selector event loop (`packetlab/__init__.py`)
- Made the repository public; checked without login that the page, README, images, charts and ZIP download all load (HTTP 200)
- I ran a live experiment with 5% loss / +20 ms myself (UDP lost 56, TCP 0 lost / 80 retransmits, p95 50.5 vs 21.0 ms); cropped my screenshot to the dashboard only (no browser tabs) and added it to the README as `docs/images/dashboard-live-loss.png`

## Step 11 — Fewer metrics: only what I understand (2026-11-28)

**My request / decision**
- **I decided to cut the numbers down to the core metrics I understand and can explain myself.** The dashboard showed too many values, and not all of them were from class or necessary.
- Keep: the one-line summary, loss rate, retransmission count, latency (average and p95), the latency chart
- Remove completely (not hidden behind a "Details" button): congestion window, SRTT, jitter, throughput, reordered/duplicate counts, peer address — on the dashboard, in the recorded results, in the README, and in code that only existed for them
- Add a short note next to p95: "the latency of the slowest 5% of packets"

**What the AI did**
- Dashboard (Live and Recorded): removed those rows and cards; UDP's second card now says "Retransmitted 0 — UDP never resends" to mirror TCP's; p95 rows carry the note, and the recorded table has a footnote
- Code: `stats.py` no longer computes jitter, throughput, reordering/duplicate counts or bytes (duplicates are still filtered so the loss rate stays correct); `tcpinfo.py` reads only the counters still used (retransmissions, segments sent, unACKed bytes); the server console line, the sender log, and the matrix CSV were trimmed to match
- Results: dropped the jitter columns from `results/recorded.json` and `results/matrix.csv` (no measured value changed)
- README and DESIGN updated; new screenshots of the trimmed dashboard
- Kept on purpose: the netstat cross-check in the README analysis, because it is the evidence that the retransmission count is right
- Tests: removed the tests for jitter and throughput, adjusted the rest; 89 pass

**What I learned (draft)**
- A dashboard is easier to read, and easier to defend, with a few numbers that each answer one question: did it arrive (loss rate), what did it cost (retransmissions), and how late (average and p95)

## Step 12 — README: what about other operating systems? (2026-11-28)

**My request / decision**
- The professor may not be able to inject loss (Windows has no built-in tool). I decided not to build Linux/Docker support: the screenshots and Recorded results show the experiment in my environment, and the README only says briefly that Linux (`tc netem`) or Docker makes the same possible, without code or detailed steps

**What the AI did**
- Added a short "Other operating systems" paragraph, worded as "possible but not included or tested here"
- Removed the old loss screenshot (`dashboard-live-loss.png`), because it still showed the metrics removed in step 11; the Recorded results screenshot and the charts show the loss behavior

**What I learned (draft)**
- Say exactly what was tested: "measured on macOS" is a fact, "works on Windows with Docker" is only a possibility

## Step 13 — Windows check, install note, corrections before submission (2026-11-30)

**My request**
- I ran PacketLab on my Windows laptop; the Recorded results tab displays correctly there
- Add a Python install line to the README

**What the AI did**
- Added the install line to the README
- Re-checked README claims against `results/recorded.json` and **corrected its own mistakes**
  - It had claimed the socket counter matched netstat "in every lossy condition". Actual: exact in 14 of 18 lossy runs, off by 1–2 in 4
  - It had claimed that with 0 ms delay TCP always retransmits fewer segments than UDP loses. Actual: more at 1% loss (13 vs 7), fewer at 5% and 10%
  - The +50 ms ratio is 1.6–1.9×, not 1.7–1.9×
  - Explanations of the spikes and of unnecessary retransmissions are now marked as interpretation, because single spikes were not traced. This also applies to the wording in step 8

**What I learned (draft)**
- AI-written conclusions must be checked against the raw data before submitting
