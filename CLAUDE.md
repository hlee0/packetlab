# PacketLab
Computer Networks course project: a tool that compares and visualizes how TCP and UDP behave, in real time.

## Rules
- Implement backend socket communication directly with Python's standard socket/asyncio (no HTTP libraries as a substitute)
- Wherever TCP/UDP behavior happens in the code (connection setup, retransmission, loss, etc.), explain it in an English comment
- Everything in the repository is in English (code comments, docs, UI, logs); this is an English-taught course
- Test and commit after finishing each feature
- I'm a student and need to understand the code: briefly explain new concepts (talk to me in Korean in chat)
- Exception: only the dashboard HTTP may be swapped for http.server if the schedule slips (docs/DESIGN.md section 4)
- At each step, record request / what was done / what I learned briefly in docs/ai-log.md
- See docs/DESIGN.md for the design
