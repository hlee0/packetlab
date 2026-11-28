// PacketLab dashboard: draws the values received from /events (SSE). No external libraries.

const $ = (id) => document.getElementById(id);
const series = { tcp: [], udp: [] };  // list of [seq, latency ms]
let lastStats = null;
let platform = { os: "", tcp_info: true };  // sent by the server: can this OS read TCP counters?
let drawPending = false;

const fmt = (v, digits = 1, unit = "") => (v === null || v === undefined ? "–" : v.toFixed(digits) + unit);
const pct = (v) => (v === null || v === undefined ? "–" : (v * 100).toFixed(1) + "%");

// --- SSE connection ----------------------------------------------------------------
// EventSource reconnects automatically if the server drops (after the server's retry: 2000 -> 2 s)
const es = new EventSource("/events");
es.onopen = () => { $("conn").className = "ok"; $("conn").textContent = "Connected"; };
es.onerror = () => { $("conn").className = "bad"; $("conn").textContent = "Disconnected (reconnecting)"; };
es.onmessage = (ev) => {
  const msg = JSON.parse(ev.data);
  for (const name of ["tcp", "udp"]) {
    const s = msg.series[name];
    if (s.reset) series[name] = [];  // new flow (new experiment): clear the chart
    for (const p of s.points) series[name].push(p);
  }
  lastStats = msg.stats;
  if (msg.platform) platform = msg.platform;
  renderStats(msg.stats);
  renderRun(msg.run);
  if (!drawPending) { drawPending = true; requestAnimationFrame(() => { drawPending = false; drawChart(); }); }
};

// --- number cards ---------------------------------------------------------------
function rows(table, items) {
  table.innerHTML = items.map(([k, v]) => `<tr><td>${k}</td><td>${v}</td></tr>`).join("");
}

function renderStats(st) {
  const t = st.tcp, u = st.udp;
  if (t) {
    const info = t.tcp_info;
    $("tcp-peer").textContent = t.peer;
    $("tcp-loss").textContent = pct(t.loss_rate);
    $("tcp-loss-sub").textContent = `received ${t.received} / expected ${t.expected}`;
    $("tcp-retx").textContent = info ? info.tx_retransmit_packets : platform.tcp_info ? "–" : "N/A";
    $("tcp-retx-sub").textContent = info
      ? `${info.tx_packets ? (info.tx_retransmit_packets / info.tx_packets * 100).toFixed(1) : 0}% of ${info.tx_packets} segments sent`
      : platform.tcp_info
        ? "No retransmit counter reported"
        : `Not available on ${platform.os} (works on macOS and Linux)`;
    rows($("tcp-table"), [
      ["Avg latency", fmt(t.latency_avg_ms, 2, " ms")],
      ["p95 latency", fmt(t.latency_p95_ms, 2, " ms")],
      ["Jitter (RFC 3550)", fmt(t.jitter_ms, 3, " ms")],
      ["Throughput", `${t.pps} pps · ${fmt(t.mbps, 3, " Mbps")}`],
      ["SRTT (kernel RTT estimate)", info ? info.srtt_ms + " ms" : platform.tcp_info ? "–" : "N/A"],
      ["Congestion window (cwnd)", info ? info.snd_cwnd.toLocaleString("en-US") + " B" : platform.tcp_info ? "–" : "N/A"],
    ]);
  }
  if (u) {
    $("udp-peer").textContent = u.peer;
    $("udp-loss").textContent = pct(u.loss_rate);
    $("udp-loss-sub").textContent = `received ${u.received} / expected ${u.expected} (lost ${u.lost})`;
    $("udp-reorder").textContent = `${u.reordered} / ${u.duplicates}`;
    rows($("udp-table"), [
      ["Avg latency", fmt(u.latency_avg_ms, 2, " ms")],
      ["p95 latency", fmt(u.latency_p95_ms, 2, " ms")],
      ["Jitter (RFC 3550)", fmt(u.jitter_ms, 3, " ms")],
      ["Throughput", `${u.pps} pps · ${fmt(u.mbps, 3, " Mbps")}`],
    ]);
  }
  if (t && u && t.tcp_info && u.lost === 0 && t.tcp_info.tx_retransmit_packets === 0) {
    $("headline").textContent =
      `No loss so far: both protocols delivered every packet ` +
      `(p95 latency: TCP ${fmt(t.latency_p95_ms)} ms vs UDP ${fmt(u.latency_p95_ms)} ms).`;
  } else if (t && u && t.tcp_info) {
    $("headline").textContent =
      `UDP lost ${pct(u.loss_rate)}. TCP lost ${pct(t.loss_rate)}, but retransmitted ` +
      `${t.tcp_info.tx_retransmit_packets} segments to get there ` +
      `(p95 latency: TCP ${fmt(t.latency_p95_ms)} ms vs UDP ${fmt(u.latency_p95_ms)} ms).`;
  } else if (t && u && !platform.tcp_info) {
    // e.g. Windows: no retransmit counter, but loss and latency still compare
    $("headline").textContent =
      `UDP lost ${pct(u.loss_rate)}, TCP lost ${pct(t.loss_rate)} ` +
      `(p95 latency: TCP ${fmt(t.latency_p95_ms)} ms vs UDP ${fmt(u.latency_p95_ms)} ms).`;
  }
}

// --- start experiment button -----------------------------------------------------------
function renderRun(run) {
  if (!run) return;
  $("run-btn").disabled = run.state === "running";
  $("stop-btn").disabled = run.state !== "running";
  const p = run.params;
  const desc = p ? `${p.proto.toUpperCase()}, ${p.count} packets at ${p.rate}/s, payload ${p.size} B` : "";
  const text = {
    idle: "",
    running: `Running: ${desc}`,
    done: `Done: ${desc} (${run.elapsed_s} s)`,
    stopped: `Stopped: ${desc} (after ${run.elapsed_s} s)`,
    error: `Failed: ${run.error}`,
  }[run.state];
  $("run-status").textContent = text || "";
}

$("run-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const body = {
    proto: f.get("proto"),
    count: Number(f.get("count")),
    rate: Number(f.get("rate")),
    size: Number(f.get("size")),
  };
  $("run-btn").disabled = true;
  try {
    const res = await fetch("/api/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) $("run-status").textContent = "Could not start: " + (await res.json()).error;
  } catch (err) {
    $("run-status").textContent = "Could not start: " + err;
  }
});

$("stop-btn").addEventListener("click", async () => {
  $("stop-btn").disabled = true;
  try {
    const res = await fetch("/api/stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },  // required, see /api/run (CSRF)
      body: "{}",
    });
    if (!res.ok) $("run-status").textContent = "Could not stop: " + (await res.json()).error;
  } catch (err) {
    $("run-status").textContent = "Could not stop: " + err;
  }
});

// --- latency chart (drawn directly on canvas) ------------------------------------------
function niceStep(range, ticks) {
  const raw = range / ticks;
  const mag = 10 ** Math.floor(Math.log10(raw));
  for (const m of [1, 2, 5, 10]) if (raw <= m * mag) return m * mag;
  return 10 * mag;
}

function drawChart() {
  const canvas = $("chart");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== w * dpr || canvas.height !== h * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const css = getComputedStyle(document.documentElement);
  const color = (v) => css.getPropertyValue(v).trim();
  const pad = { l: 48, r: 10, t: 10, b: 28 };
  const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;

  let xMax = 10, yMax = 1;
  for (const pts of Object.values(series))
    for (const [x, y] of pts) { if (x > xMax) xMax = x; if (y > yMax) yMax = y; }
  const yStep = niceStep(yMax, 5); yMax = Math.ceil(yMax * 1.05 / yStep) * yStep;
  const xStep = niceStep(xMax, 8); xMax = Math.ceil(xMax / xStep) * xStep;
  const X = (x) => pad.l + (x / xMax) * pw;
  const Y = (y) => pad.t + ph - (y / yMax) * ph;

  // grid and ticks
  ctx.strokeStyle = color("--line"); ctx.fillStyle = color("--muted");
  ctx.font = "11px -apple-system, sans-serif"; ctx.lineWidth = 1;
  ctx.textAlign = "right"; ctx.textBaseline = "middle";
  for (let y = 0; y <= yMax + 1e-9; y += yStep) {
    ctx.beginPath(); ctx.moveTo(pad.l, Y(y)); ctx.lineTo(w - pad.r, Y(y)); ctx.stroke();
    ctx.fillText(+y.toFixed(3) + "", pad.l - 6, Y(y));
  }
  ctx.textAlign = "center"; ctx.textBaseline = "top";
  for (let x = 0; x <= xMax; x += xStep) ctx.fillText(x + "", X(x), h - pad.b + 6);

  // dots: draw UDP first, TCP on top
  for (const [name, cvar] of [["udp", "--udp"], ["tcp", "--tcp"]]) {
    ctx.fillStyle = color(cvar);
    for (const [x, y] of series[name]) ctx.fillRect(X(x) - 1.25, Y(y) - 1.25, 2.5, 2.5);
  }
}

window.addEventListener("resize", drawChart);
drawChart();
