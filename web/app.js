// PacketLab dashboard. Live view: values streamed from /events (SSE).
// Recorded view: measurements with real kernel loss injection, loaded from /recorded.json.
// No external libraries.

const $ = (id) => document.getElementById(id);
const series = { tcp: [], udp: [] };  // live: list of [seq, latency ms]
let platform = { os: "", tcp_info: true };  // sent by the server: can this OS read TCP counters?

const fmt = (v, digits = 1, unit = "") => (v === null || v === undefined ? "–" : v.toFixed(digits) + unit);
const pct = (v) => (v === null || v === undefined ? "–" : (v * 100).toFixed(1) + "%");

// --- tabs (Live / Recorded) -----------------------------------------------------------
function showView(name) {
  for (const b of document.querySelectorAll(".tab")) b.classList.toggle("active", b.dataset.view === name);
  $("view-live").hidden = name !== "live";
  $("view-recorded").hidden = name !== "recorded";
  if (name === "recorded") loadRecorded();
  (name === "live" ? liveChart : recChart).draw();  // a hidden canvas has no size, so draw on show
}
for (const b of document.querySelectorAll(".tab")) {
  b.addEventListener("click", () => { history.replaceState(null, "", b.dataset.view === "live" ? "#" : "#recorded"); showView(b.dataset.view); });
}
window.addEventListener("hashchange", () => showView(location.hash === "#recorded" ? "recorded" : "live"));

// --- scatter chart on canvas, with a hover tooltip -------------------------------------
function niceStep(range, ticks) {
  const raw = range / ticks;
  const mag = 10 ** Math.floor(Math.log10(raw));
  for (const m of [1, 2, 5, 10]) if (raw <= m * mag) return m * mag;
  return 10 * mag;
}

class ScatterChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.tip = canvas.parentElement.querySelector(".tooltip");
    this.data = { tcp: [], udp: [] };
    this.pending = false;
    canvas.addEventListener("mousemove", (e) => this.hover(e));
    canvas.addEventListener("mouseleave", () => { this.tip.style.display = "none"; });
  }

  set(data) { this.data = data; this.schedule(); }

  schedule() {
    if (this.pending) return;
    this.pending = true;
    requestAnimationFrame(() => { this.pending = false; this.draw(); });
  }

  draw() {
    const canvas = this.canvas, dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w) return;  // hidden
    if (canvas.width !== w * dpr || canvas.height !== h * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const css = getComputedStyle(document.documentElement);
    const color = (v) => css.getPropertyValue(v).trim();
    const pad = { l: 48, r: 10, t: 10, b: 28 };
    const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;

    let xMax = 10, yMax = 1;
    for (const pts of Object.values(this.data))
      for (const [x, y] of pts) { if (x > xMax) xMax = x; if (y > yMax) yMax = y; }
    const yStep = niceStep(yMax, 5); yMax = Math.ceil(yMax * 1.05 / yStep) * yStep;
    const xStep = niceStep(xMax, 8); xMax = Math.ceil(xMax / xStep) * xStep;
    this.X = (x) => pad.l + (x / xMax) * pw;
    this.Y = (y) => pad.t + ph - (y / yMax) * ph;

    // grid and ticks
    ctx.strokeStyle = color("--line"); ctx.fillStyle = color("--muted");
    ctx.font = "11px -apple-system, 'Segoe UI', sans-serif"; ctx.lineWidth = 1;
    ctx.textAlign = "right"; ctx.textBaseline = "middle";
    for (let y = 0; y <= yMax + 1e-9; y += yStep) {
      ctx.beginPath(); ctx.moveTo(pad.l, this.Y(y)); ctx.lineTo(w - pad.r, this.Y(y)); ctx.stroke();
      ctx.fillText(+y.toFixed(3) + "", pad.l - 6, this.Y(y));
    }
    ctx.textAlign = "center"; ctx.textBaseline = "top";
    for (let x = 0; x <= xMax; x += xStep) {
      ctx.textAlign = x + xStep > xMax ? "right" : "center";  // keep the last label inside the canvas
      ctx.fillText(x + "", x + xStep > xMax ? Math.min(this.X(x), w - 1) : this.X(x), h - pad.b + 6);
    }

    // dots: draw UDP first, TCP on top
    for (const [name, cvar] of [["udp", "--udp"], ["tcp", "--tcp"]]) {
      ctx.fillStyle = color(cvar);
      for (const [x, y] of this.data[name]) ctx.fillRect(this.X(x) - 1.25, this.Y(y) - 1.25, 2.5, 2.5);
    }
  }

  hover(e) {
    if (!this.X) return;
    const r = this.canvas.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bestD = 10 * 10;  // hit radius 10px, much bigger than the 2.5px dot
    for (const name of ["tcp", "udp"]) {
      for (const [x, y] of this.data[name]) {
        const d = (this.X(x) - mx) ** 2 + (this.Y(y) - my) ** 2;
        if (d < bestD) { bestD = d; best = [name, x, y]; }
      }
    }
    if (!best) { this.tip.style.display = "none"; return; }
    const [name, x, y] = best;
    this.tip.textContent = `${name.toUpperCase()}  seq ${x}: ${y.toFixed(2)} ms`;
    this.tip.style.display = "block";
    this.tip.style.left = `${this.canvas.offsetLeft + this.X(x) + 10}px`;
    this.tip.style.top = `${this.canvas.offsetTop + this.Y(y) - 28}px`;
  }
}

const liveChart = new ScatterChart($("chart"));
const recChart = new ScatterChart($("rec-chart"));
window.addEventListener("resize", () => { liveChart.draw(); recChart.draw(); });

// --- Live: SSE connection ---------------------------------------------------------------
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
  if (msg.platform) platform = msg.platform;
  renderStats(msg.stats);
  renderRun(msg.run);
  liveChart.set(series);
};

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

// --- Live: start / stop buttons -------------------------------------------------------------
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

async function postJson(path, body) {
  // Content-Type: application/json is required by the server (CSRF protection, see DESIGN.md)
  const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) throw new Error((await res.json()).error);
}

$("run-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  $("run-btn").disabled = true;
  try {
    await postJson("/api/run", {
      proto: f.get("proto"), count: Number(f.get("count")), rate: Number(f.get("rate")), size: Number(f.get("size")),
    });
  } catch (err) {
    $("run-status").textContent = "Could not start: " + err.message;
  }
});

$("stop-btn").addEventListener("click", async () => {
  $("stop-btn").disabled = true;
  try { await postJson("/api/stop", {}); } catch (err) { $("run-status").textContent = "Could not stop: " + err.message; }
});

// --- Recorded results -------------------------------------------------------------------------
let recorded = null, recIndex = 0;

const mean = (xs) => { const v = xs.filter((x) => x !== null && x !== undefined); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; };

function summarize(c) {
  const runs = c.runs, m = (k) => mean(runs.map((r) => r[k]));
  const retx = runs.map((r) => r.tcp_retransmits).filter((x) => x !== null);
  return {
    label: `${c.loss_pct}% loss, +${c.delay_ms} ms`, runs: runs.length,
    udpLost: m("udp_lost"), udpLossPct: m("udp_loss_pct"), udpSent: m("udp_sent"),
    tcpLost: m("tcp_lost"), tcpRetx: m("tcp_retransmits"), tcpRetxMin: Math.min(...retx), tcpRetxMax: Math.max(...retx),
    tcpSegs: m("tcp_segments_sent"), tcpAvg: m("tcp_avg_ms"), tcpP95: m("tcp_p95_ms"), tcpJit: m("tcp_jitter_ms"),
    udpAvg: m("udp_avg_ms"), udpP95: m("udp_p95_ms"), udpJit: m("udp_jitter_ms"), netstat: m("netstat_retransmitted"),
  };
}

async function loadRecorded() {
  if (recorded) return;
  try {
    const res = await fetch("/recorded.json");
    if (!res.ok) throw new Error("missing");
    recorded = await res.json();
  } catch {
    $("rec-meta").textContent = "No recorded results yet. On macOS, run: sudo python3 -m packetlab.matrix";
    return;
  }
  const preferred = recorded.conditions.findIndex((c) => c.loss_pct === 5 && c.delay_ms === 50);
  recIndex = preferred >= 0 ? preferred : recorded.conditions.length - 1;
  const p = recorded.params;
  $("rec-meta").textContent =
    `Measured ${recorded.recorded_at} on ${recorded.system} with real kernel loss injection (${recorded.method}). ` +
    `Each run sends ${p.count} packets over TCP and UDP side by side at ${p.rate}/s; ${p.repeats} runs per condition. ` +
    `Viewing this needs no admin rights. Pick a condition:`;
  $("rec-chips").innerHTML = recorded.conditions.map((c, i) =>
    `<button class="chip" type="button" data-i="${i}">${c.loss_pct}% / ${c.delay_ms} ms</button>`).join("");
  for (const b of $("rec-chips").querySelectorAll(".chip")) b.addEventListener("click", () => { recIndex = +b.dataset.i; renderRecorded(); });
  $("rec-cards").hidden = $("rec-chart-card").hidden = $("rec-table-card").hidden = false;
  renderRecorded();
}

function renderRecorded() {
  const c = recorded.conditions[recIndex], s = summarize(c);
  for (const b of $("rec-chips").querySelectorAll(".chip")) b.classList.toggle("active", +b.dataset.i === recIndex);
  $("rec-headline").textContent = s.udpLost === 0 && s.tcpRetx === 0
    ? `${s.label}: nothing was lost, so TCP and UDP behave the same.`
    : `${s.label}: UDP lost ${fmt(s.udpLost, 0)} of ${fmt(s.udpSent, 0)} packets. ` +
      `TCP delivered all of them, but had to retransmit ${fmt(s.tcpRetx, 0)} segments ` +
      `(p95 latency ${fmt(s.tcpP95)} ms vs ${fmt(s.udpP95)} ms).`;
  $("rec-tcp-lost").textContent = fmt(s.tcpLost, 0);
  $("rec-tcp-retx").textContent = fmt(s.tcpRetx, 0);
  $("rec-tcp-retx-sub").textContent = s.runs > 1 ? `mean of ${s.runs} runs (${s.tcpRetxMin}–${s.tcpRetxMax})` : "";
  $("rec-udp-lost").textContent = fmt(s.udpLost, 0);
  $("rec-udp-lost-sub").textContent = `${fmt(s.udpLossPct)}% of ${fmt(s.udpSent, 0)} sent`;
  rows($("rec-tcp-table"), [
    ["Avg latency", fmt(s.tcpAvg, 2, " ms")], ["p95 latency", fmt(s.tcpP95, 2, " ms")],
    ["Jitter (RFC 3550)", fmt(s.tcpJit, 3, " ms")], ["Segments sent", fmt(s.tcpSegs, 0)],
    ["netstat cross-check", fmt(s.netstat, 0)],
  ]);
  rows($("rec-udp-table"), [
    ["Avg latency", fmt(s.udpAvg, 2, " ms")], ["p95 latency", fmt(s.udpP95, 2, " ms")],
    ["Jitter (RFC 3550)", fmt(s.udpJit, 3, " ms")],
  ]);
  $("rec-chart-title").textContent = `One-way latency per packet at ${s.label} (x: seq, y: ms)`;
  recChart.set(c.samples || { tcp: [], udp: [] });

  // table view of every condition (the numbers behind the chart)
  const head = ["Condition", "UDP lost", "TCP lost", "TCP retransmits", "TCP p95", "UDP p95", "TCP avg", "UDP avg"];
  $("rec-table").innerHTML = `<tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr>` +
    recorded.conditions.map((cc, i) => {
      const t = summarize(cc);
      return `<tr class="${i === recIndex ? "selected" : ""}"><td>${t.label}</td><td>${fmt(t.udpLost, 0)} (${fmt(t.udpLossPct)}%)</td>` +
        `<td>${fmt(t.tcpLost, 0)}</td><td>${fmt(t.tcpRetx, 0)}</td><td>${fmt(t.tcpP95, 1, " ms")}</td>` +
        `<td>${fmt(t.udpP95, 1, " ms")}</td><td>${fmt(t.tcpAvg, 1, " ms")}</td><td>${fmt(t.udpAvg, 1, " ms")}</td></tr>`;
    }).join("");
}

showView(location.hash === "#recorded" ? "recorded" : "live");
