# AI Usage Log

The code and documents were written with Claude Code, from my requests and decisions.
The full step-by-step version is in the git history of this file.

| Dates | My request | What the AI did |
|---|---|---|
| 11/18 | Project rules, design, packet format | CLAUDE.md, DESIGN.md, `protocol.py` |
| 11/23 | TCP and UDP sender/receiver, loss injection | Socket code, statistics, pf/dummynet scripts, TCP retransmit counter |
| 11/25–26 | Run experiments from the browser; everything in English | Dashboard with hand-written HTTP/SSE, translation |
| 11/28 | Must run on any OS with one command | `python -m packetlab`, tests on Windows/macOS/Linux, experiment runner, README |
| 11/28–30 | Simplify and check before submission | Fewer metrics, corrections below |

## My decisions

- The TCP retransmission count is a required feature, because it is the point of the project.
- Experiments start from the browser instead of the terminal.
- The dashboard shows only metrics I can explain: loss rate, retransmissions, average and p95 latency.
- No Linux/Docker loss injection; the README only says it is possible.

I ran the commands that needed an administrator password and checked the Recorded results view on my own Windows laptop.

## AI mistakes found and corrected

- It guessed that p95 latency was higher early in a run because of the initial timeout; the data did not support this.
- It wrote that the retransmit counter matched netstat in every run with loss; it was exact in 14 of 18 and off by 1–2 in 4.
- It wrote that with no added delay TCP always retransmits less than UDP loses; at 1% loss it was the opposite (13 vs 7).
- The first GitHub Actions run failed on all 6 OS/Python combinations; the causes were fixed.
