# PacketLab experiment results

Recorded 2026-11-28 20:52 on macOS 14.2.1 (arm64), Python 3.13.3.  
Loss injection: macOS dummynet via pf sub-anchor; loss and delay on packets to the data ports only.  
Each run: 1000 packets over TCP and UDP side by side, 100 packets/s, 100 B payload; 3 run(s) per condition, values are means.

| Injected loss | Added delay | UDP lost | TCP lost | TCP retransmits (min–max) | netstat check | TCP avg / p95 latency | UDP avg / p95 latency |
|---|---|---|---|---|---|---|---|
| 0% | 0 ms | 0 (0.0%) | 0 | 0 (0–0) | 2 | 0.2 / 0.4 ms | 0.3 / 0.4 ms |
| 1% | 0 ms | 7 (0.7%) | 0 | 13 (11–16) | 14 | 0.4 / 0.4 ms | 0.2 / 0.4 ms |
| 5% | 0 ms | 49 (4.9%) | 0 | 45 (36–58) | 45 | 7.5 / 27.5 ms | 0.2 / 0.4 ms |
| 10% | 0 ms | 101 (10.1%) | 0 | 73 (67–78) | 73 | 42.4 / 254.5 ms | 0.2 / 0.4 ms |
| 0% | 50 ms | 0 (0.0%) | 0 | 0 (0–0) | 0 | 50.5 / 51.1 ms | 50.2 / 51.1 ms |
| 1% | 50 ms | 10 (1.0%) | 0 | 16 (12–22) | 17 | 52.1 / 57.6 ms | 50.2 / 51.0 ms |
| 5% | 50 ms | 50 (5.0%) | 0 | 95 (78–117) | 95 | 79.7 / 241.6 ms | 50.2 / 51.1 ms |
| 10% | 50 ms | 102 (10.2%) | 0 | 171 (164–176) | 171 | 108.0 / 358.4 ms | 50.3 / 51.1 ms |

- *TCP lost* is what the receiving application saw: TCP hides every loss by retransmitting.
- *TCP retransmits* is read from the sender's kernel (`TCP_CONNECTION_INFO`); *netstat check* is the system-wide `netstat -s -p tcp` difference over the same run, so it can be slightly higher when other programs retransmit.
