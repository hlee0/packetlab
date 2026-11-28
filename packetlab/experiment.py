"""The dashboard's "Start experiment" button: runs the sender code inside the server process.

Instead of starting the sender as a separate process, it runs directly in the server's asyncio loop.
Packets still go through real sockets connected to 127.0.0.1:9001/9002, so they cross the lo0
interface and netem (dummynet) loss/delay applies exactly as when the sender runs from a terminal.

request_start() is safe to call from the asyncio thread (raw HTTP) or from another
thread (http.server fallback).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time

from . import protocol, sender

log = logging.getLogger(__name__)

PROTOS = ("tcp", "udp", "both")
DEFAULTS = {"proto": "both", "count": 1000, "rate": 100, "size": 100}
# (minimum, maximum, integers only?)
LIMITS = {
    "count": (1, 100_000, True),
    "rate": (0, 10_000, False),  # 0 = as fast as possible
    "size": (0, protocol.MAX_PAYLOAD, True),
}


def parse_params(data) -> dict:
    """Validate the JSON sent by the browser and turn it into experiment parameters. ValueError if invalid."""
    if not isinstance(data, dict):
        raise ValueError("body must be a JSON object")
    unknown = set(data) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown field(s): {', '.join(sorted(unknown))}")
    proto = data.get("proto", DEFAULTS["proto"])
    if proto not in PROTOS:
        raise ValueError(f"proto must be one of {'/'.join(PROTOS)}")
    out = {"proto": proto}
    for key, (lo, hi, integer) in LIMITS.items():
        v = data.get(key, DEFAULTS[key])
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"{key} must be a number")
        if integer:
            if v != int(v):
                raise ValueError(f"{key} must be an integer")
            v = int(v)
        if not lo <= v <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        out[key] = v
    return out


class ExperimentRunner:
    def __init__(self, loop: asyncio.AbstractEventLoop, host: str,
                 tcp_port: int, udp_port: int, control_port: int) -> None:
        self._loop = loop
        self._host = host
        self._tcp_port = tcp_port
        self._udp_port = udp_port
        self._control_addr = (host, control_port) if control_port else None
        self._lock = threading.Lock()
        self._state: dict = {"state": "idle"}
        self._task: asyncio.Task | None = None

    def status(self) -> dict:
        with self._lock:
            return dict(self._state)

    def request_start(self, params: dict) -> bool:
        """Start an experiment and return True. Returns False if one is already running."""
        with self._lock:
            if self._state["state"] == "running":
                return False
            self._state = {"state": "running", "params": params, "started": time.time()}
        # The actual sending must happen on the asyncio loop thread, so hand the job to the loop.
        self._loop.call_soon_threadsafe(self._spawn, params)
        return True

    def request_stop(self) -> bool:
        """Stop the running experiment and return True. Returns False if nothing is running."""
        with self._lock:
            if self._state["state"] != "running":
                return False
        # Calls queued with call_soon_threadsafe run in order, so _spawn has already created the task.
        self._loop.call_soon_threadsafe(self._cancel)
        return True

    def _cancel(self) -> None:
        if self._task and not self._task.done():
            # Cancelling runs the senders' `finally` blocks: the TCP side still sends FIN to close
            # the connection cleanly, and the UDP socket is closed.
            self._task.cancel()

    def _spawn(self, params: dict) -> None:
        self._task = self._loop.create_task(self._run(params))

    async def _run(self, p: dict) -> None:
        t0 = time.monotonic()
        result: dict = {}
        error = None
        stopped = False
        try:
            common = (p["count"], p["rate"], p["size"])
            if p["proto"] in ("tcp", "both"):
                tcp_job = sender.send_tcp(self._host, self._tcp_port, *common, self._control_addr)
            if p["proto"] == "tcp":
                result["tcp_sent"] = await tcp_job
            elif p["proto"] == "udp":
                result["udp_sent"] = await sender.send_udp(self._host, self._udp_port, *common)
            else:
                # send TCP and UDP at the same time under the same conditions
                result["tcp_sent"], result["udp_sent"] = await asyncio.gather(
                    tcp_job, sender.send_udp(self._host, self._udp_port, *common)
                )
        except asyncio.CancelledError:  # the Stop button
            stopped = True
        except OSError as e:  # connection refused, etc.
            error = f"{type(e).__name__}: {e}"
        except Exception as e:  # a failed button experiment must not kill the whole server
            log.exception("experiment failed")
            error = f"{type(e).__name__}: {e}"
        with self._lock:
            self._state = {
                **self._state,
                "state": "error" if error else "stopped" if stopped else "done",
                "elapsed_s": round(time.monotonic() - t0, 2),
                "result": result,
                "error": error,
            }
        log.info("Experiment finished: %s", self._state)
