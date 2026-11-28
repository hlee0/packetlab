"""Entry point: `python -m packetlab` starts the server and opens the dashboard in a browser."""

import sys

# Checked before importing anything else so an old Python gets a clear message, not a traceback.
if sys.version_info < (3, 9):
    sys.exit(f"PacketLab needs Python 3.9 or newer (this is {sys.version.split()[0]}).")

from .server import main  # noqa: E402

main()
