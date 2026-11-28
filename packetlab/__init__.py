"""PacketLab: compare how TCP and UDP behave under packet loss."""

import asyncio
import sys

# Windows + Python 3.9: the default Proactor event loop stops delivering UDP datagrams after the
# first one (seen in CI; fixed in later Python versions). The Selector event loop handles our TCP
# and UDP sockets correctly there, so use it on those old versions only.
if sys.platform == "win32" and sys.version_info < (3, 10):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
