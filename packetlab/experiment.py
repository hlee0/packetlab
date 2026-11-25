"""대시보드의 "실험 시작" 버튼: server 프로세스 안에서 sender 코드를 실행한다.

sender를 별도 프로세스로 띄우지 않고 server의 asyncio 루프에서 바로 실행한다.
그래도 패킷은 실제 소켓으로 127.0.0.1:9001/9002에 연결해서 보내므로 lo0 인터페이스를 지나가고,
netem(dummynet)의 손실/지연 주입도 터미널에서 sender를 실행할 때와 똑같이 적용된다.

request_start()는 asyncio 스레드(raw HTTP)와 다른 스레드(http.server fallback)
어디서 호출해도 안전하다.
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
# (최솟값, 최댓값, 정수만 허용?)
LIMITS = {
    "count": (1, 100_000, True),
    "rate": (0, 10_000, False),  # 0 = 최대 속도
    "size": (0, protocol.MAX_PAYLOAD, True),
}


def parse_params(data) -> dict:
    """브라우저가 보낸 JSON을 검증해서 실험 파라미터로 바꾼다. 잘못되면 ValueError."""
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
        """실험을 시작시키고 True를 돌려준다. 이미 실행 중이면 False."""
        with self._lock:
            if self._state["state"] == "running":
                return False
            self._state = {"state": "running", "params": params, "started": time.time()}
        # 실제 송신은 asyncio 루프 스레드에서 해야 하므로 루프에 "일"을 넘긴다.
        self._loop.call_soon_threadsafe(self._spawn, params)
        return True

    def _spawn(self, params: dict) -> None:
        self._task = self._loop.create_task(self._run(params))

    async def _run(self, p: dict) -> None:
        t0 = time.monotonic()
        result: dict = {}
        error = None
        try:
            common = (p["count"], p["rate"], p["size"])
            if p["proto"] in ("tcp", "both"):
                tcp_job = sender.send_tcp(self._host, self._tcp_port, *common, self._control_addr)
            if p["proto"] == "tcp":
                result["tcp_sent"] = await tcp_job
            elif p["proto"] == "udp":
                result["udp_sent"] = await sender.send_udp(self._host, self._udp_port, *common)
            else:
                # TCP와 UDP를 같은 조건으로 동시에 보낸다
                result["tcp_sent"], result["udp_sent"] = await asyncio.gather(
                    tcp_job, sender.send_udp(self._host, self._udp_port, *common)
                )
        except OSError as e:  # 연결 거부 등
            error = f"{type(e).__name__}: {e}"
        except Exception as e:  # 버튼 실험이 server 전체를 죽이지 않게 한다
            log.exception("experiment failed")
            error = f"{type(e).__name__}: {e}"
        with self._lock:
            self._state = {
                **self._state,
                "state": "error" if error else "done",
                "elapsed_s": round(time.monotonic() - t0, 2),
                "result": result,
                "error": error,
            }
        log.info("Experiment finished: %s", self._state)
