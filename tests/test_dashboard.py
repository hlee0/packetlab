import asyncio
import json
import socket
import time

import pytest

from packetlab import experiment, http_fallback, http_raw
from packetlab import protocol as p
from packetlab.dashboard_core import Dashboard
from packetlab.stats import FlowStats, StatsHub
from packetlab.tcp_receiver import start_tcp_server
from packetlab.udp_receiver import start_udp_server

JSON = {"content-type": "application/json"}


class FakeRunner:
    def __init__(self):
        self.started = []

    def request_start(self, params):
        if self.started:
            return False
        self.started.append(params)
        return True

    def request_stop(self):
        return bool(self.started)

    def status(self):
        return {"state": "running" if self.started else "idle"}


def _hub_with(proto, peer, seqs):
    hub = StatsHub()
    for s in seqs:
        hub.record(proto, p.Packet(proto, s, 0), 1_000_000 * (s + 1), peer)
    return hub


# --- sample cursor ----------------------------------------------------------------

def test_samples_since_skips_evicted():
    f = FlowStats(p.PROTO_UDP, ("h", 1))
    f._samples = type(f._samples)(maxlen=3)
    for s in range(5):
        f.add(s, 0, 1_000_000, 10)
    assert f.sample_total == 5
    assert [x[0] for x in f.samples_since(0)] == [2, 3, 4]  # 0 and 1 were pushed out
    assert [x[0] for x in f.samples_since(4)] == [4]
    assert f.samples_since(5) == []


def test_sse_stream_sends_only_new_points_and_resets_on_new_flow():
    hub = _hub_with(p.PROTO_UDP, ("127.0.0.1", 1), [0, 1])
    stream = Dashboard(hub).open_stream()

    def msg():
        raw = stream.next_message()
        assert raw.startswith(b"data: ") and raw.endswith(b"\n\n")
        return json.loads(raw[6:])

    m = msg()["series"]["udp"]
    assert m["reset"] and [x[0] for x in m["points"]] == [0, 1]
    hub.record(p.PROTO_UDP, p.Packet(p.PROTO_UDP, 2, 0), 5_000_000, ("127.0.0.1", 1))
    m = msg()["series"]["udp"]
    assert not m["reset"] and [x[0] for x in m["points"]] == [2]
    assert msg()["series"]["udp"]["points"] == []
    hub.record(p.PROTO_UDP, p.Packet(p.PROTO_UDP, 0, 0), 5_000_000, ("127.0.0.1", 2))  # new experiment
    m = msg()["series"]["udp"]
    assert m["reset"] and [x[0] for x in m["points"]] == [0]


# --- routing -------------------------------------------------------------------

def test_routes():
    dash = Dashboard(StatsHub(), FakeRunner())
    r = dash.handle("GET", "/", {}, b"")
    assert r.status == 200 and b"PacketLab" in r.body and r.content_type.startswith("text/html")
    assert dash.handle("GET", "/app.js?v=1", {}, b"").status == 200
    assert dash.handle("GET", "/../pyproject.toml", {}, b"").status == 404
    assert dash.handle("POST", "/", {}, b"").status == 405
    assert json.loads(dash.handle("GET", "/api/stats", {}, b"").body)["tcp"] is None
    assert dash.is_sse("GET", "/events") and not dash.is_sse("POST", "/events")


def test_run_endpoint_validation():
    runner = FakeRunner()
    dash = Dashboard(StatsHub(), runner)
    body = json.dumps({"proto": "udp", "count": 10}).encode()
    assert dash.handle("POST", "/api/run", {"content-type": "text/plain"}, body).status == 415
    assert dash.handle("POST", "/api/run", JSON, b"{bad").status == 400
    assert dash.handle("POST", "/api/run", JSON, b'{"count": 0}').status == 400
    r = dash.handle("POST", "/api/run", {"content-type": "application/json; charset=utf-8"}, body)
    assert r.status == 202
    assert runner.started == [{"proto": "udp", "count": 10, "rate": 100, "size": 100}]
    assert dash.handle("POST", "/api/run", JSON, body).status == 409  # already running


def test_stop_endpoint():
    runner = FakeRunner()
    dash = Dashboard(StatsHub(), runner)
    assert dash.handle("POST", "/api/stop", JSON, b"{}").status == 409  # nothing running
    runner.started.append({})
    assert dash.handle("POST", "/api/stop", {"content-type": "text/plain"}, b"").status == 415
    assert dash.handle("GET", "/api/stop", {}, b"").status == 405
    assert dash.handle("POST", "/api/stop", JSON, b"{}").status == 200


def test_sse_message_carries_platform_info():
    raw = Dashboard(StatsHub()).open_stream().next_message()
    plat = json.loads(raw[6:])["platform"]
    assert isinstance(plat["os"], str) and isinstance(plat["tcp_info"], bool)


@pytest.mark.parametrize("bad", [
    [], {"proto": "sctp"}, {"count": True}, {"count": 1.5}, {"size": 5000},
    {"rate": -1}, {"rate": "10"}, {"evil": 1},
])
def test_parse_params_rejects(bad):
    with pytest.raises(ValueError):
        experiment.parse_params(bad)


def test_parse_params_defaults():
    assert experiment.parse_params({}) == experiment.DEFAULTS
    assert experiment.parse_params({"count": 5.0, "rate": 2.5})["count"] == 5


# --- real HTTP servers (both raw and stdlib) --------------------------------------

def _http(port, raw_request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
        s.sendall(raw_request)
        chunks = []
        while chunk := s.recv(65536):
            chunks.append(chunk)
    return b"".join(chunks)


def _split(resp: bytes):
    head, _, body = resp.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    return status, head.decode("latin-1"), body


def _read_sse_event(port) -> dict:
    with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
        s.sendall(b"GET /events HTTP/1.1\r\nHost: x\r\n\r\n")
        buf = b""
        while buf.count(b"\n\n") < 3:  # end of headers + retry + first data
            buf += s.recv(65536)
    head, _, rest = buf.partition(b"\r\n\r\n")
    assert b"text/event-stream" in head
    data = [e for e in rest.split(b"\n\n") if e.startswith(b"data: ")][0]
    return json.loads(data[6:])


async def _start_backend(kind, dash):
    if kind == "raw":
        srv = await http_raw.start(dash, port=0)
        return srv.sockets[0].getsockname()[1], srv.close
    httpd = http_fallback.start(dash, port=0)

    def stop():
        httpd.shutdown()
        httpd.server_close()
    return httpd.server_address[1], stop


@pytest.mark.parametrize("kind", ["raw", "stdlib"])
def test_http_backend(kind):
    async def run():
        hub = _hub_with(p.PROTO_TCP, ("127.0.0.1", 5), [0, 1, 2])
        dash = Dashboard(hub, FakeRunner())
        port, stop = await _start_backend(kind, dash)
        call = lambda req: asyncio.to_thread(_http, port, req)
        try:
            status, head, body = _split(await call(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n"))
            assert status == 200 and f"Content-Length: {len(body)}" in head and b"<canvas" in body

            status, _, body = _split(await call(b"GET /api/stats HTTP/1.1\r\nHost: x\r\n\r\n"))
            assert status == 200 and json.loads(body)["tcp"]["received"] == 3

            assert _split(await call(b"GET /nope HTTP/1.1\r\n\r\n"))[0] == 404

            req = b'{"proto":"tcp","count":3}'
            status, _, body = _split(await call(
                b"POST /api/run HTTP/1.1\r\nContent-Type: application/json\r\n"
                b"Content-Length: %d\r\n\r\n%s" % (len(req), req)))
            assert status == 202 and json.loads(body)["params"]["count"] == 3

            ev = await asyncio.to_thread(_read_sse_event, port)
            assert [x[0] for x in ev["series"]["tcp"]["points"]] == [0, 1, 2]
            assert ev["run"] == {"state": "running"}
        finally:
            stop()

    asyncio.run(run())


def test_raw_rejects_malformed_requests():
    async def run():
        srv = await http_raw.start(Dashboard(StatsHub()), port=0)
        port = srv.sockets[0].getsockname()[1]
        call = lambda req: asyncio.to_thread(_http, port, req)
        try:
            assert _split(await call(b"HELLO\r\n\r\n"))[0] == 400
            assert _split(await call(b"GET / HTTP/1.1\r\nbadheader\r\n\r\n"))[0] == 400
            assert _split(await call(b"POST /api/run HTTP/1.1\r\nContent-Length: 99999\r\n\r\n"))[0] == 400
            assert _split(await call(b"GET /" + b"a" * 10000 + b" HTTP/1.1\r\n\r\n"))[0] == 400
        finally:
            srv.close()

    asyncio.run(run())


# --- full button-experiment path: the runner really sends packets inside the server loop --------

def test_experiment_runner_sends_real_packets():
    async def run():
        hub = StatsHub()
        tcp = await start_tcp_server(lambda pkt, t, peer: hub.record(p.PROTO_TCP, pkt, t, peer), port=0)
        udp, _ = await start_udp_server(lambda pkt, t, peer: hub.record(p.PROTO_UDP, pkt, t, peer), port=0)
        runner = experiment.ExperimentRunner(
            asyncio.get_running_loop(), "127.0.0.1",
            tcp.sockets[0].getsockname()[1], udp.get_extra_info("sockname")[1], 0)
        try:
            assert runner.request_start(experiment.parse_params({"count": 50, "rate": 0}))
            assert not runner.request_start(experiment.parse_params({}))  # concurrent run is rejected
            deadline = time.monotonic() + 5
            while runner.status()["state"] == "running" and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.1)
            return runner.status(), hub.snapshot()
        finally:
            udp.close()
            tcp.close()
            await tcp.wait_closed()

    status, snap = asyncio.run(run())
    assert status["state"] == "done", status
    assert status["result"] == {"tcp_sent": 50, "udp_sent": 50}
    assert snap["tcp"]["received"] == 50 and snap["udp"]["received"] == 50


def test_experiment_runner_stop():
    async def run():
        hub = StatsHub()
        tcp = await start_tcp_server(lambda pkt, t, peer: hub.record(p.PROTO_TCP, pkt, t, peer), port=0)
        udp, _ = await start_udp_server(lambda pkt, t, peer: hub.record(p.PROTO_UDP, pkt, t, peer), port=0)
        runner = experiment.ExperimentRunner(
            asyncio.get_running_loop(), "127.0.0.1",
            tcp.sockets[0].getsockname()[1], udp.get_extra_info("sockname")[1], 0)
        try:
            assert not runner.request_stop()  # nothing running yet
            runner.request_start(experiment.parse_params({"count": 10_000, "rate": 100}))
            await asyncio.sleep(0.3)
            assert runner.request_stop()
            deadline = time.monotonic() + 5
            while runner.status()["state"] == "running" and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.1)
            return runner.status(), hub.snapshot()
        finally:
            udp.close()
            tcp.close()
            await tcp.wait_closed()

    status, snap = asyncio.run(run())
    assert status["state"] == "stopped", status
    assert 0 < snap["tcp"]["received"] < 10_000  # stopped early, and the TCP connection closed cleanly


def test_experiment_runner_reports_connection_refused():
    async def run():
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead_port = s.getsockname()[1]
        s.close()  # nothing listens on this port -> SYN gets RST
        runner = experiment.ExperimentRunner(asyncio.get_running_loop(), "127.0.0.1", dead_port, dead_port, 0)
        runner.request_start(experiment.parse_params({"proto": "tcp", "count": 1}))
        while runner.status()["state"] == "running":
            await asyncio.sleep(0.02)
        return runner.status()

    status = asyncio.run(run())
    assert status["state"] == "error" and "ConnectionRefused" in status["error"]
