"""Turn recorded experiment results into a summary table and SVG charts (standard library only).

    python -m packetlab.report                # re-generate from results/recorded.json

Outputs in results/:
  summary.md                        table: one row per condition, mean over repeats
  chart_lost_vs_retransmitted.svg   UDP packets lost vs TCP segments retransmitted
  chart_p95_latency.svg             p95 latency, TCP vs UDP
  chart_latency_per_packet.svg      per-packet latency of one run (head-of-line blocking spikes)

The SVGs carry their own light/dark colors (prefers-color-scheme), so they read on GitHub either way.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "results"

W, H = 760, 340
PAD_L, PAD_R, PAD_T, PAD_B = 56, 16, 56, 58

# Colors from the validated reference palette (categorical slots 1 and 2), light and dark steps.
STYLE = """
<style>
  .surface { fill: #fcfcfb; } .title { fill: #0b0b0b; } .text { fill: #52514e; }
  .grid { stroke: #e4e3df; } .axis { stroke: #c9c8c2; }
  .tcp { fill: #2a78d6; } .udp { fill: #eb6834; }
  text { font: 12px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; }
  .title { font-size: 15px; font-weight: 600; } .small { font-size: 11px; }
  @media (prefers-color-scheme: dark) {
    .surface { fill: #1a1a19; } .title { fill: #f0efec; } .text { fill: #c3c2b7; }
    .grid { stroke: #2e2e2c; } .axis { stroke: #4a4a47; }
    .tcp { fill: #3987e5; } .udp { fill: #d95926; }
  }
</style>
"""


def _mean(values):
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def _fmt(v, digits=1):
    return "–" if v is None else f"{v:,.{digits}f}"


def condition_summary(cond: dict) -> dict:
    runs = cond["runs"]
    retx = [r["tcp_retransmits"] for r in runs if r["tcp_retransmits"] is not None]
    return {
        "loss_pct": cond["loss_pct"], "delay_ms": cond["delay_ms"], "runs": len(runs),
        "udp_lost": _mean(r["udp_lost"] for r in runs),
        "udp_loss_pct": _mean(r["udp_loss_pct"] for r in runs),
        "tcp_lost": _mean(r["tcp_lost"] for r in runs),
        "tcp_retx": _mean(retx), "tcp_retx_min": min(retx) if retx else None,
        "tcp_retx_max": max(retx) if retx else None,
        "tcp_segments": _mean(r["tcp_segments_sent"] for r in runs),
        "tcp_avg": _mean(r["tcp_avg_ms"] for r in runs), "udp_avg": _mean(r["udp_avg_ms"] for r in runs),
        "tcp_p95": _mean(r["tcp_p95_ms"] for r in runs), "udp_p95": _mean(r["udp_p95_ms"] for r in runs),
        "netstat": _mean(r["netstat_retransmitted"] for r in runs),
    }


# --- table -------------------------------------------------------------------------

def summary_markdown(data: dict) -> str:
    p = data["params"]
    lines = [
        "# PacketLab experiment results",
        "",
        f"Recorded {data['recorded_at']} on {data['system']}.  ",
        f"Loss injection: {data['method']}.  ",
        f"Each run: {p['count']} packets over TCP and UDP side by side, {p['rate']:g} packets/s, "
        f"{p['size']} B payload; {p['repeats']} run(s) per condition, values are means.",
        "",
        "| Injected loss | Added delay | UDP lost | TCP lost | TCP retransmits (min–max) "
        "| netstat check | TCP avg / p95 latency | UDP avg / p95 latency |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for c in map(condition_summary, data["conditions"]):
        rng = "" if c["tcp_retx_min"] is None else f" ({c['tcp_retx_min']}–{c['tcp_retx_max']})"
        lines.append(
            f"| {c['loss_pct']:g}% | {c['delay_ms']} ms "
            f"| {_fmt(c['udp_lost'], 0)} ({_fmt(c['udp_loss_pct'])}%) "
            f"| {_fmt(c['tcp_lost'], 0)} "
            f"| {_fmt(c['tcp_retx'], 0)}{rng} "
            f"| {_fmt(c['netstat'], 0)} "
            f"| {_fmt(c['tcp_avg'])} / {_fmt(c['tcp_p95'])} ms "
            f"| {_fmt(c['udp_avg'])} / {_fmt(c['udp_p95'])} ms |"
        )
    lines += [
        "",
        "- *TCP lost* is what the receiving application saw: TCP hides every loss by retransmitting.",
        "- *TCP retransmits* is read from the sender's kernel (`TCP_CONNECTION_INFO`); *netstat check* is the "
        "system-wide `netstat -s -p tcp` difference over the same run, so it can be slightly higher when "
        "other programs retransmit.",
        "",
    ]
    return "\n".join(lines)


# --- SVG helpers ----------------------------------------------------------------------

def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _nice_step(span: float, ticks: int = 5) -> float:
    raw = span / ticks
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def _svg(title: str, subtitle: str, body: list[str], legend: bool = True) -> str:
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
           f'role="img" aria-label="{_esc(title)}">', STYLE,
           f'<rect class="surface" width="{W}" height="{H}" rx="8"/>',
           f'<text class="title" x="{PAD_L}" y="24">{_esc(title)}</text>',
           f'<text class="text small" x="{PAD_L}" y="42">{_esc(subtitle)}</text>']
    if legend:
        x = W - PAD_R - 130
        out += [f'<rect class="tcp" x="{x}" y="14" width="10" height="10" rx="2"/>',
                f'<text class="text" x="{x + 15}" y="23">TCP</text>',
                f'<rect class="udp" x="{x + 60}" y="14" width="10" height="10" rx="2"/>',
                f'<text class="text" x="{x + 75}" y="23">UDP</text>']
    return "\n".join(out + body + ["</svg>", ""])


def _y_axis(vmax: float, unit: str) -> tuple[list[str], callable]:
    step = _nice_step(vmax or 1)
    top = step * max(1, -(-vmax // step)) if vmax else step
    y0, y1 = H - PAD_B, PAD_T + 8

    def y(v):
        return y0 - (v / top) * (y0 - y1)

    out = []
    t = 0.0
    while t <= top + 1e-9:
        out.append(f'<line class="grid" x1="{PAD_L}" x2="{W - PAD_R}" y1="{y(t):.1f}" y2="{y(t):.1f}"/>')
        label = f"{t:,.0f}" if step >= 1 else f"{t:g}"
        out.append(f'<text class="text small" x="{PAD_L - 8}" y="{y(t) + 4:.1f}" text-anchor="end">{label}</text>')
        t += step
    out.append(f'<text class="text small" x="{PAD_L - 8}" y="{PAD_T - 2}" text-anchor="end">{_esc(unit)}</text>')
    return out, y


def _column(x: float, width: float, y_top: float, y_base: float, cls: str) -> str:
    """Column with a 4px rounded data end and a square base."""
    h = y_base - y_top
    if h <= 0:
        return f'<rect class="{cls}" x="{x:.1f}" y="{y_base - 1:.1f}" width="{width:.1f}" height="1"/>'
    r = min(4, h, width / 2)
    return (f'<path class="{cls}" d="M{x:.1f},{y_base:.1f} V{y_top + r:.1f} Q{x:.1f},{y_top:.1f} {x + r:.1f},{y_top:.1f} '
            f'H{x + width - r:.1f} Q{x + width:.1f},{y_top:.1f} {x + width:.1f},{y_top + r:.1f} V{y_base:.1f} Z"/>')


def grouped_columns(summaries: list[dict], tcp_key: str, udp_key: str, title: str, subtitle: str,
                    unit: str, label_digits: int = 0) -> str:
    """Pairs of TCP/UDP columns per condition, faceted by added delay (one shared y axis)."""
    vmax = max([s[k] or 0 for s in summaries for k in (tcp_key, udp_key)] + [1])
    body, y = _y_axis(vmax, unit)
    delays = sorted({s["delay_ms"] for s in summaries})
    plot_w = W - PAD_L - PAD_R
    facet_w = plot_w / len(delays)
    bar_w, gap = 20, 2
    y_base = H - PAD_B
    for f, delay in enumerate(delays):
        group = [s for s in summaries if s["delay_ms"] == delay]
        fx = PAD_L + f * facet_w
        slot = facet_w / len(group)
        for i, s in enumerate(group):
            cx = fx + slot * (i + 0.5)
            for j, (key, cls) in enumerate(((tcp_key, "tcp"), (udp_key, "udp"))):
                v = s[key] or 0
                x = cx - bar_w - gap / 2 + j * (bar_w + gap)
                body.append(_column(x, bar_w, y(v), y_base, cls))
                if i == len(group) - 1:  # label only the highest-loss pair in each facet
                    body.append(f'<text class="text small" x="{x + bar_w / 2:.1f}" y="{y(v) - 5:.1f}" '
                                f'text-anchor="middle">{v:,.{label_digits}f}</text>')
            body.append(f'<text class="text" x="{cx:.1f}" y="{y_base + 16}" text-anchor="middle">'
                        f'{s["loss_pct"]:g}%</text>')
        body.append(f'<text class="text small" x="{fx + facet_w / 2:.1f}" y="{y_base + 36}" '
                    f'text-anchor="middle">loss injected, +{delay} ms delay</text>')
    body.append(f'<line class="axis" x1="{PAD_L}" x2="{W - PAD_R}" y1="{y_base}" y2="{y_base}"/>')
    return _svg(title, subtitle, body)


def latency_scatter(cond: dict, params: dict) -> str:
    """Per-packet one-way latency against seq for one recorded run."""
    pts = cond["samples"]
    vmax = max([ms for k in ("tcp", "udp") for _, ms in pts[k]] + [1])
    body, y = _y_axis(vmax, "ms")
    xmax = max(params["count"] - 1, 1)
    plot_w = W - PAD_L - PAD_R

    def x(seq):
        return PAD_L + seq / xmax * plot_w

    for k in ("udp", "tcp"):  # TCP on top
        body += [f'<circle class="{k}" cx="{x(s):.1f}" cy="{y(ms):.1f}" r="1.6"/>' for s, ms in pts[k]]
    y_base = H - PAD_B
    step = _nice_step(xmax, 8)
    t = 0.0
    while t <= xmax:
        body.append(f'<text class="text small" x="{x(t):.1f}" y="{y_base + 16}" text-anchor="middle">{t:,.0f}</text>')
        t += step
    body.append(f'<text class="text small" x="{PAD_L + plot_w / 2:.1f}" y="{y_base + 36}" '
                f'text-anchor="middle">packet sequence number</text>')
    body.append(f'<line class="axis" x1="{PAD_L}" x2="{W - PAD_R}" y1="{y_base}" y2="{y_base}"/>')
    run = cond["runs"][0]
    return _svg(
        f"Per-packet latency at {cond['loss_pct']:g}% loss, +{cond['delay_ms']} ms delay",
        f"A missing orange dot is a lost UDP packet. TCP spikes are packets waiting behind a lost segment "
        f"({run['tcp_retransmits']} retransmits in this run).",
        body)


def pick_scatter_condition(conditions: list[dict]) -> dict | None:
    with_samples = [c for c in conditions if c.get("samples")]
    for c in with_samples:  # the condition used throughout the write-up
        if c["loss_pct"] == 5 and c["delay_ms"] == 50:
            return c
    return max(with_samples, key=lambda c: (c["loss_pct"], c["delay_ms"]), default=None)


def generate(data: dict, out_dir: Path) -> list[Path]:
    summaries = [condition_summary(c) for c in data["conditions"]]
    n = data["params"]["count"]
    files = {
        "summary.md": summary_markdown(data),
        "chart_lost_vs_retransmitted.svg": grouped_columns(
            summaries, "tcp_retx", "udp_lost",
            "UDP shows the loss, TCP hides it by retransmitting",
            f"Per run of {n:,} packets: UDP packets lost vs TCP segments retransmitted (TCP lost: 0)",
            "packets"),
        "chart_p95_latency.svg": grouped_columns(
            summaries, "tcp_p95", "udp_p95",
            "TCP pays for reliability in latency",
            "p95 one-way latency per condition", "ms", label_digits=1),
    }
    cond = pick_scatter_condition(data["conditions"])
    if cond:
        files["chart_latency_per_packet.svg"] = latency_scatter(cond, data["params"])
    paths = []
    for name, text in files.items():
        path = out_dir / name
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    return paths


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DIR
    data = json.loads((out / "recorded.json").read_text())
    for p in generate(data, out):
        print("wrote", p)


if __name__ == "__main__":
    main()
