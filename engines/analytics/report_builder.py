"""Self-contained dark-glass + neon-purple HTML5 AI Analytics Report generator."""
from __future__ import annotations

from html import escape
import math
from pathlib import Path
from typing import Any


def _fmt(val: Any) -> str:
    if val is None:
        return "—"
    if isinstance(val, float):
        return f"{val:,.2f}"
    if isinstance(val, int):
        return f"{val:,}"
    return escape(str(val))


def _svg_root_cause_chart(root_cause: dict[str, Any]) -> str:
    items: list[tuple[str, float, str]] = []
    for d in root_cause.get("numeric_drivers", [])[:5]:
        items.append((f"{d['feature']} (r)", float(d["correlation"]) * 100.0, "#2fd18c" if d["correlation"] >= 0 else "#f06565"))
    for s in root_cause.get("segment_drivers", [])[:5]:
        lift = max(-100.0, min(100.0, float(s["lift_pct"])))
        items.append((f"{s['dimension']}={s['segment']}", lift, "#a98dff" if lift >= 0 else "#f0b44c"))

    if not items:
        return '<div class="empty-chart">No numeric or categorical drivers available for chart.</div>'

    w, row_h = 680, 34
    h = 36 + len(items) * row_h
    mid_x = 390
    max_bar = 220

    svg_rows = [
        f'<line x1="{mid_x}" y1="18" x2="{mid_x}" y2="{h - 10}" stroke="#383d49" stroke-width="1.5" stroke-dasharray="4 4"/>'
    ]
    for i, (lbl, val, col) in enumerate(items):
        y = 24 + i * row_h
        bar_w = max(4.0, abs(val) / 100.0 * max_bar)
        bx = mid_x if val >= 0 else mid_x - bar_w
        short_lbl = escape(lbl[:28] + ("…" if len(lbl) > 28 else ""))
        val_txt = f"{val:+.1f}%"
        val_x = mid_x + bar_w + 8 if val >= 0 else mid_x - bar_w - 52
        svg_rows.append(
            f'<text x="12" y="{y + 16}" fill="#cfd4e2" font-size="12" font-family="Segoe UI, sans-serif">{short_lbl}</text>'
            f'<rect x="{bx:.1f}" y="{y + 4}" width="{bar_w:.1f}" height="18" rx="5" fill="{col}" fill-opacity="0.88"/>'
            f'<text x="{val_x:.1f}" y="{y + 17}" fill="{col}" font-size="11" font-weight="600" font-family="Segoe UI, sans-serif">{val_txt}</text>'
        )

    return (
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" xmlns="http://www.w3.org/2000/svg">'
        + "".join(svg_rows)
        + "</svg>"
    )


def _svg_forecast_chart(predictive: dict[str, Any]) -> str:
    hist = predictive.get("history") or []
    fc = predictive.get("forecast") or []
    if len(hist) < 2:
        return '<div class="empty-chart">Insufficient points to plot predictive trend.</div>'

    w, h = 680, 250
    pad_l, pad_r, pad_t, pad_b = 58, 24, 24, 34
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    all_vals = [float(p["value"]) for p in hist]
    for p in fc:
        all_vals.extend([float(p["value"]), float(p.get("lower", p["value"])), float(p.get("upper", p["value"]))])

    lo, hi = min(all_vals), max(all_vals)
    if hi <= lo:
        hi = lo + 1.0
    pad_span = (hi - lo) * 0.1
    lo -= pad_span
    hi += pad_span

    total_pts = len(hist) + len(fc)
    def _px(idx: int) -> float:
        return pad_l + (idx / max(1, total_pts - 1)) * plot_w

    def _py(v: float) -> float:
        return pad_t + plot_h - ((v - lo) / (hi - lo)) * plot_h

    # Grid lines
    parts: list[str] = [
        '<defs><linearGradient id="histGrad" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#5ec2f2" stop-opacity="0.32"/>'
        '<stop offset="100%" stop-color="#5ec2f2" stop-opacity="0.0"/>'
        '</linearGradient></defs>'
    ]
    for k in range(5):
        gy = pad_t + (k / 4.0) * plot_h
        gv = hi - (k / 4.0) * (hi - lo)
        parts.append(
            f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" stroke="#272c3a" stroke-width="1"/>'
            f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" text-anchor="end" fill="#7b8190" font-size="10.5">{gv:,.1f}</text>'
        )

    hist_pts = [(_px(i), _py(float(p["value"]))) for i, p in enumerate(hist)]
    hist_poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in hist_pts)
    area_pts = hist_poly + f" {hist_pts[-1][0]:.1f},{pad_t + plot_h:.1f} {hist_pts[0][0]:.1f},{pad_t + plot_h:.1f}"
    parts.append(f'<polygon points="{area_pts}" fill="url(#histGrad)"/>')
    parts.append(f'<polyline points="{hist_poly}" fill="none" stroke="#5ec2f2" stroke-width="2.5" stroke-linejoin="round"/>')

    if fc:
        start_idx = len(hist) - 1
        fc_pts = [hist_pts[-1]] + [(_px(start_idx + 1 + j), _py(float(p["value"]))) for j, p in enumerate(fc)]
        up_pts = [hist_pts[-1]] + [(_px(start_idx + 1 + j), _py(float(p["upper"]))) for j, p in enumerate(fc)]
        dn_pts = [hist_pts[-1]] + [(_px(start_idx + 1 + j), _py(float(p["lower"]))) for j, p in enumerate(fc)]
        band_poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in up_pts + list(reversed(dn_pts)))
        parts.append(f'<polygon points="{band_poly}" fill="#8f6bff" fill-opacity="0.18"/>')

        fc_poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in fc_pts)
        parts.append(f'<polyline points="{fc_poly}" fill="none" stroke="#a98dff" stroke-width="2.5" stroke-dasharray="6 4"/>')
        parts.append(f'<circle cx="{fc_pts[-1][0]:.1f}" cy="{fc_pts[-1][1]:.1f}" r="5" fill="#ffffff" stroke="#8f6bff" stroke-width="2.5"/>')

    # X labels (start, transition, end)
    labels = [(0, hist[0]["label"]), (len(hist) - 1, hist[-1]["label"])]
    if fc:
        labels.append((total_pts - 1, fc[-1]["label"]))
    for idx, txt in labels:
        parts.append(
            f'<text x="{_px(idx):.1f}" y="{h - 10}" text-anchor="middle" fill="#a3a9b8" font-size="10.5">{escape(str(txt))}</text>'
        )

    return (
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" xmlns="http://www.w3.org/2000/svg">'
        + "".join(parts)
        + "</svg>"
    )


def _svg_bar_or_hist(data: dict[str, Any], *, is_hist: bool = False) -> str:
    labels = [str(x) for x in (data.get("labels") or [])]
    values = [float(v) for v in (data.get("values") or [])]
    if not labels or not values:
        return '<div class="empty-chart">No data available.</div>'
    w, h = 520, 220
    pad_l, pad_r, pad_t, pad_b = 52, 16, 18, 36
    plot_w, plot_h = w - pad_l - pad_r, h - pad_t - pad_b
    hi, lo = max(values), min(0.0, min(values))
    if hi <= lo:
        hi = lo + 1.0
    slot_w = plot_w / max(1, len(values))
    bar_w = max(8.0, slot_w * (0.86 if is_hist else 0.65))
    zero_y = pad_t + plot_h - ((0.0 - lo) / (hi - lo)) * plot_h
    palette = ("#8f6bff", "#5ec2f2", "#2fd18c", "#f0b44c", "#e36bae", "#a98dff")
    parts = [f'<line x1="{pad_l}" y1="{zero_y:.1f}" x2="{w - pad_r}" y2="{zero_y:.1f}" stroke="#383d49" stroke-width="1"/>']
    for i, (lbl, val) in enumerate(zip(labels, values)):
        vy = pad_t + plot_h - ((val - lo) / (hi - lo)) * plot_h
        ty = min(vy, zero_y)
        bh = max(3.0, abs(zero_y - vy))
        bx = pad_l + i * slot_w + (slot_w - bar_w) / 2.0
        col = "#a98dff" if is_hist else palette[i % len(palette)]
        short = escape(lbl[:11] + ("…" if len(lbl) > 11 else ""))
        parts.append(
            f'<rect x="{bx:.1f}" y="{ty:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="4" fill="{col}"/>'
            f'<text x="{bx + bar_w / 2:.1f}" y="{h - 12}" text-anchor="middle" fill="#a3a9b8" font-size="10">{short}</text>'
        )
    return f'<svg viewBox="0 0 {w} {h}" class="chart-svg" xmlns="http://www.w3.org/2000/svg">{"".join(parts)}</svg>'


def _svg_scatter(data: dict[str, Any]) -> str:
    pts = data.get("points") or []
    if len(pts) < 2:
        return '<div class="empty-chart">No scatter points available.</div>'
    xs = [float(pt[0]) for pt in pts]
    ys = [float(pt[1]) for pt in pts]
    x_lo, x_hi = min(xs), max(xs)
    y_lo, y_hi = min(ys), max(ys)
    x_hi = x_lo + 1.0 if x_hi <= x_lo else x_hi
    y_hi = y_lo + 1.0 if y_hi <= y_lo else y_hi
    w, h = 520, 220
    pad_l, pad_r, pad_t, pad_b = 48, 16, 16, 28
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b
    dots = "".join(
        f'<circle cx="{pad_l + ((x - x_lo) / (x_hi - x_lo)) * pw:.1f}" '
        f'cy="{pad_t + ph - ((y - y_lo) / (y_hi - y_lo)) * ph:.1f}" r="3.4" fill="#5ec2f2" fill-opacity="0.75"/>'
        for x, y in zip(xs, ys)
    )
    return f'<svg viewBox="0 0 {w} {h}" class="chart-svg" xmlns="http://www.w3.org/2000/svg">{dots}</svg>'


def _svg_pie_chart(data: dict[str, Any]) -> str:
    labels = [str(x) for x in (data.get("labels") or [])]
    values = [max(0.0, float(v)) for v in (data.get("values") or [])]
    total = sum(values)
    if not labels or total <= 0:
        return '<div class="empty-chart">No positive category values for pie chart.</div>'

    w, h = 520, 220
    cx, cy, r = 115.0, 110.0, 82.0
    palette = ("#8f6bff", "#5ec2f2", "#2fd18c", "#f0b44c", "#e36bae", "#a98dff")
    parts: list[str] = []
    angle = -math.pi / 2.0

    if len(values) == 1:
        parts.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{palette[0]}"/>')
    else:
        for i, val in enumerate(values):
            frac = val / total
            sweep = frac * 2.0 * math.pi
            x1 = cx + r * math.cos(angle)
            y1 = cy + r * math.sin(angle)
            angle += sweep
            x2 = cx + r * math.cos(angle)
            y2 = cy + r * math.sin(angle)
            large = 1 if sweep > math.pi else 0
            col = palette[i % len(palette)]
            d = f"M {cx:.1f} {cy:.1f} L {x1:.1f} {y1:.1f} A {r:.1f} {r:.1f} 0 {large} 1 {x2:.1f} {y2:.1f} Z"
            parts.append(f'<path d="{d}" fill="{col}" stroke="#151822" stroke-width="2"/>')

    # Legend
    ly = max(24.0, (h - len(labels) * 26.0) / 2.0)
    for i, (lbl, val) in enumerate(zip(labels, values)):
        col = palette[i % len(palette)]
        pct = val / total * 100.0
        y = ly + i * 26.0
        short = escape(lbl[:22] + ("…" if len(lbl) > 22 else ""))
        parts.append(
            f'<rect x="235" y="{y:.1f}" width="11" height="11" rx="3" fill="{col}"/>'
            f'<text x="254" y="{y + 10:.1f}" fill="#e8eaf2" font-size="12" font-family="Segoe UI, sans-serif">{short} ({pct:.1f}%)</text>'
        )

    return f'<svg viewBox="0 0 {w} {h}" class="chart-svg" xmlns="http://www.w3.org/2000/svg">{"".join(parts)}</svg>'


def _svg_for_chart_spec(spec: dict[str, Any], pred: dict[str, Any], rc: dict[str, Any]) -> str:
    ctype = str(spec.get("chart_type", "")).lower()
    data = spec.get("data") or {}
    if ctype == "line":
        return _svg_forecast_chart({
            "history": [{"label": l, "value": v} for l, v in zip(data.get("labels") or [], data.get("values") or [])],
            "forecast": [
                {"label": l, "value": v, "lower": lo, "upper": hi}
                for l, v, lo, hi in zip(
                    data.get("forecast_labels") or [],
                    data.get("forecast_values") or [],
                    data.get("lower") or [],
                    data.get("upper") or [],
                )
            ],
        })
    if ctype in ("pie", "donut"):
        return _svg_pie_chart(data)
    if ctype in ("bar", "histogram"):
        return _svg_bar_or_hist(data, is_hist=(ctype == "histogram"))
    if ctype == "scatter":
        return _svg_scatter(data)
    if ctype == "heatmap":
        return _svg_root_cause_chart(rc)
    return '<div class="empty-chart">Chart preview</div>'


def build_cool_html_report(analysis: dict[str, Any], output_path: str | Path | None = None) -> str:
    """Render a sleek dark-glass + neon-purple self-contained HTML analytics report."""
    dataset = escape(str(analysis.get("dataset_name", "Dataset")))
    generated_at = escape(str(analysis.get("generated_at", "")))
    target = escape(str(analysis.get("target_col") or "N/A"))

    summary = analysis["summary"]
    ov = summary["overview"]
    rc = analysis["root_cause"]
    pred = analysis["predictive"]
    ai = analysis["ai_narrative"]
    dashboard = analysis.get("dashboard") or {}
    dash_charts = dashboard.get("charts") or []
    biz_problems = analysis.get("business_problems") or rc.get("business_problems") or []
    action_summary = analysis.get("ai_action_summary")

    biz_problems_html = "".join(
        f"""
        <div class="rec-card">
          <span class="pill prio-{escape(str(p.get('severity', 'MEDIUM')).lower())}">{escape(str(p.get('severity', 'MEDIUM')))} · {escape(str(p.get('category', 'Business')))}</span>
          <h4>{escape(str(p.get('title', '')))}</h4>
          <p>{escape(str(p.get('detail', '')))}</p>
        </div>
        """
        for p in biz_problems
    ) or '<p class="sub">No acute business bottlenecks flagged.</p>'

    if action_summary is not None:
        if action_summary.get("available"):
            sols_html = "".join(
                f"""
                <div class="rec-card">
                  <span class="pill prio-low">SOLUTION</span>
                  <h4>{escape(str(s.get('problem', 'Business Opportunity')))}</h4>
                  <p>{escape(str(s.get('solution', '')))}</p>
                  <p class="sub" style="margin-top:6px;color:var(--pos);">Impact: {escape(str(s.get('expected_impact', '')))}</p>
                </div>
                """
                for s in (action_summary.get("solutions") or [])
            )
            acts_html = "".join(
                f"""
                <div class="rec-card">
                  <span class="pill prio-{escape(str(a.get('priority', 'MEDIUM')).lower())}">{escape(str(a.get('priority', 'MEDIUM')))}</span>
                  <h4>{escape(str(a.get('title', '')))}</h4>
                  <p>{escape(str(a.get('detail', '')))}</p>
                </div>
                """
                for a in (action_summary.get("actions") or [])
            )
            ai_action_block_html = f"""
            <div class="card sec" data-sec="ai">
              <div class="eyebrow">{escape(str(action_summary.get('mode', 'AI Generated')))}</div>
              <h2>AI Business Logic, Solutions & Action Summary</h2>
              <p>{escape(str(ai.get("executive_summary", "")))}</p>
              <h3>Business Logic</h3>
              <p class="sub">{escape(str(action_summary.get("business_logic", "")))}</p>
              <h3>AI Solutions</h3>
              <div class="rec-grid">{sols_html}</div>
              <h3>Action Summary</h3>
              <div class="rec-grid">{acts_html}</div>
            </div>
            """
        else:
            ai_action_block_html = f"""
            <div class="card sec" data-sec="ai">
              <div class="eyebrow">AI ACTION SUMMARY</div>
              <h2>AI Business Logic, Solutions & Action Summary</h2>
              <div class="empty-chart">{escape(str(action_summary.get('message', 'AI Action Summary is unavailable until an AI API key is provided.')))}</div>
            </div>
            """
    else:
        ai_action_block_html = ""

    dash_cards_html = "".join(
        f"""
        <div class="card">
          <div class="eyebrow">{escape(str(ch.get('chart_type', '')).upper())}</div>
          <h2>{escape(str(ch.get('title', 'Chart')))}</h2>
          <p class="sub">{escape(str(ch.get('subtitle', '')))}</p>
          {_svg_for_chart_spec(ch, pred, rc)}
          <p class="sub" style="margin-top:8px;color:var(--accent-hi);">AI Choice: {escape(str(ch.get('reason', '')))}</p>
        </div>
        """
        for ch in dash_charts
    )
    dash_section_html = (
        f"""
        <div class="card sec" data-sec="dashboard">
          <div class="eyebrow">{escape(str(dashboard.get('mode', 'AI Dashboard Planner')))}</div>
          <h2>AI-Built Analytics Dashboard</h2>
          <p>{escape(str(dashboard.get('strategy_summary', '')))}</p>
          <p class="sub"><strong>Output Plan:</strong> {escape(str(dashboard.get('output_recommendation', '')))}</p>
        </div>
        <div class="grid-2 sec" data-sec="dashboard">{dash_cards_html}</div>
        """
        if dash_charts
        else ""
    )

    qual = float(ov.get("data_quality") or 0.0)
    qual_col = "#2fd18c" if qual >= 85 else ("#f0b44c" if qual >= 60 else "#f06565")
    growth = float(pred.get("growth_pct") or 0.0)
    growth_col = "#2fd18c" if growth >= 0 else "#f06565"

    highlights_html = "".join(f"<li>{escape(str(h))}</li>" for h in summary.get("highlights", []))
    rc_findings_html = "".join(f"<li>{escape(str(f))}</li>" for f in rc.get("findings", []))
    pred_insights_html = "".join(f"<li>{escape(str(i))}</li>" for i in pred.get("insights", []))

    recs_html = "".join(
        f"""
        <div class="rec-card">
          <span class="pill prio-{escape(str(r.get('priority', 'MEDIUM')).lower())}">{escape(str(r.get('priority', 'MEDIUM')))}</span>
          <h4>{escape(str(r.get('title', '')))}</h4>
          <p>{escape(str(r.get('detail', '')))}</p>
        </div>
        """
        for r in ai.get("recommendations", [])
    )

    num_driver_rows = "".join(
        f"<tr><td>{escape(str(d['feature']))}</td><td>{d['correlation']:+.3f}</td><td>{d['impact_score']:.1f}%</td>"
        f"<td class=\"{'pos' if d['correlation'] >= 0 else 'neg'}\">{escape(d['direction'])}</td></tr>"
        for d in rc.get("numeric_drivers", [])
    ) or '<tr><td colspan="4" class="dim">No numeric correlations available.</td></tr>'

    seg_driver_rows = "".join(
        f"<tr><td>{escape(str(s['dimension']))}</td><td>{escape(str(s['segment']))}</td>"
        f"<td>{s['rows']:,}</td><td>{s['segment_mean']:,.2f}</td>"
        f"<td class=\"{'pos' if s['lift_pct'] >= 0 else 'neg'}\">{s['lift_pct']:+.1f}%</td></tr>"
        for s in rc.get("segment_drivers", [])
    ) or '<tr><td colspan="5" class="dim">No categorical segments available.</td></tr>'

    fc_rows = "".join(
        f"<tr><td>{escape(str(p['label']))}</td><td>{p['value']:,.2f}</td>"
        f"<td>{p['lower']:,.2f} .. {p['upper']:,.2f}</td></tr>"
        for p in pred.get("forecast", [])
    ) or '<tr><td colspan="3" class="dim">No forecast points available.</td></tr>'

    col_rows = "".join(
        f"<tr><td>{escape(str(col))}</td><td>{escape(str(info.get('data_type', '—')))}</td>"
        f"<td>{int(info.get('null_count') or 0):,} ({float(info.get('null_percentage') or 0):.1f}%)</td>"
        f"<td>{int(info.get('unique_count') or 0):,}</td>"
        f"<td>{_fmt(info.get('mean'))}</td><td>{_fmt(info.get('max'))}</td></tr>"
        for col, info in (summary.get("column_profiles") or {}).items()
    )

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>ORBIT AI Analytics Report — {dataset}</title>
<style>
  :root {{
    --bg: #11141c;
    --surface: #1b1f2b;
    --surface2: #151822;
    --border: rgba(169, 141, 255, 0.18);
    --text: #e8eaf2;
    --muted: #9ca3b5;
    --accent: #8f6bff;
    --accent-hi: #a98dff;
    --pos: #2fd18c;
    --warn: #f0b44c;
    --neg: #f06565;
    --cyan: #5ec2f2;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 28px 20px 60px;
    font-family: "Segoe UI", Inter, system-ui, -apple-system, sans-serif;
    background: radial-gradient(circle at 12% 8%, rgba(143,107,255,0.16), transparent 38%),
                radial-gradient(circle at 88% 15%, rgba(94,194,242,0.12), transparent 36%),
                var(--bg);
    color: var(--text);
    line-height: 1.55;
  }}
  .wrap {{ max-width: 1180px; margin: 0 auto; }}
  .hero {{
    background: linear-gradient(135deg, rgba(44,38,72,0.85), rgba(23,27,38,0.94));
    border: 1px solid var(--border);
    border-radius: 22px;
    padding: 26px 30px;
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 18px;
    box-shadow: 0 20px 45px rgba(0,0,0,0.45);
  }}
  .eyebrow {{
    font-size: 11px;
    letter-spacing: 2px;
    text-transform: uppercase;
    color: var(--accent-hi);
    font-weight: 700;
  }}
  h1 {{ margin: 6px 0 4px; font-size: 28px; font-weight: 700; }}
  .sub {{ color: var(--muted); font-size: 13px; margin: 0; }}
  .hero-actions {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }}
  .pill {{
    display: inline-block;
    padding: 4px 12px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.7px;
    background: rgba(143,107,255,0.18);
    color: var(--accent-hi);
    border: 1px solid rgba(169,141,255,0.3);
  }}
  .prio-high {{ background: rgba(240,101,101,0.18); color: var(--neg); border-color: rgba(240,101,101,0.35); }}
  .prio-medium {{ background: rgba(240,180,76,0.18); color: var(--warn); border-color: rgba(240,180,76,0.35); }}
  .prio-low {{ background: rgba(47,209,140,0.16); color: var(--pos); border-color: rgba(47,209,140,0.35); }}
  .btn {{
    background: linear-gradient(135deg, var(--accent), var(--accent-hi));
    color: #fff;
    border: none;
    border-radius: 10px;
    padding: 9px 16px;
    font-weight: 600;
    font-size: 12.5px;
    cursor: pointer;
  }}
  .tabs {{
    display: flex;
    gap: 8px;
    margin: 20px 0;
    flex-wrap: wrap;
  }}
  .tab-btn {{
    background: var(--surface);
    color: var(--muted);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 15px;
    font-size: 12.5px;
    font-weight: 600;
    cursor: pointer;
  }}
  .tab-btn.active {{
    background: rgba(143,107,255,0.22);
    color: #fff;
    border-color: var(--accent-hi);
  }}
  .kpi-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 14px;
    margin-bottom: 18px;
  }}
  .card {{
    background: linear-gradient(165deg, rgba(35,40,56,0.9), rgba(23,26,35,0.96));
    border: 1px solid var(--border);
    border-radius: 18px;
    padding: 20px 22px;
    box-shadow: 0 12px 30px rgba(0,0,0,0.32);
    margin-bottom: 18px;
  }}
  .kpi-val {{ font-size: 25px; font-weight: 700; margin: 8px 0 2px; }}
  .kpi-sub {{ font-size: 12px; color: var(--muted); }}
  .grid-2 {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(460px, 1fr));
    gap: 16px;
  }}
  .rec-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
    gap: 12px;
    margin-top: 12px;
  }}
  .rec-card {{
    background: var(--surface2);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 15px;
  }}
  .rec-card h4 {{ margin: 8px 0 6px; font-size: 14px; }}
  .rec-card p {{ margin: 0; font-size: 12.5px; color: var(--muted); }}
  h2 {{ margin: 0 0 12px; font-size: 17px; color: #fff; }}
  h3 {{ margin: 14px 0 8px; font-size: 13.5px; color: var(--accent-hi); text-transform: uppercase; letter-spacing: 0.8px; }}
  ul {{ margin: 8px 0; padding-left: 18px; }}
  li {{ margin-bottom: 6px; color: #d5d9e6; font-size: 13.5px; }}
  .chart-svg {{ width: 100%; height: auto; background: var(--surface2); border-radius: 12px; border: 1px solid rgba(255,255,255,0.06); padding: 6px; }}
  .empty-chart {{ padding: 26px; text-align: center; color: var(--muted); background: var(--surface2); border-radius: 12px; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 12.5px; }}
  th, td {{ text-align: left; padding: 9px 10px; border-bottom: 1px solid rgba(255,255,255,0.06); }}
  th {{ color: var(--accent-hi); font-size: 11px; text-transform: uppercase; letter-spacing: 0.8px; background: var(--surface2); }}
  .pos {{ color: var(--pos); font-weight: 600; }}
  .neg {{ color: var(--neg); font-weight: 600; }}
  .dim {{ color: var(--muted); text-align: center; }}
  .search {{
    width: 100%; max-width: 320px; padding: 8px 12px; border-radius: 10px;
    border: 1px solid var(--border); background: var(--surface2); color: var(--text); margin-bottom: 10px;
  }}
  @media print {{
    body {{ background: #fff; color: #111; }}
    .tabs, .btn, .search {{ display: none; }}
    .card, .hero, .rec-card {{ background: #fff; color: #111; border: 1px solid #ccc; box-shadow: none; }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hero">
    <div>
      <div class="eyebrow">⬢ ORBIT · AUTONOMOUS ANALYTICS</div>
      <h1>AI Analytics Executive Report — {dataset}</h1>
      <p class="sub">Target KPI: <strong>{target}</strong> · Generated: {generated_at}</p>
    </div>
    <div class="hero-actions">
      <span class="pill">{escape(str(ai.get("mode", "Default Template")))}</span>
      <button class="btn" onclick="window.print()">Print / Save PDF</button>
    </div>
  </div>

  <div class="tabs">
    <button class="tab-btn active" onclick="filterSec('all', this)">All Sections</button>
    <button class="tab-btn" onclick="filterSec('dashboard', this)">AI Dashboard</button>
    <button class="tab-btn" onclick="filterSec('ai', this)">AI Executive Brief</button>
    <button class="tab-btn" onclick="filterSec('summary', this)">Summary Analysis</button>
    <button class="tab-btn" onclick="filterSec('rootcause', this)">Root Cause</button>
    <button class="tab-btn" onclick="filterSec('predictive', this)">Predictive Forecast</button>
  </div>

  <div class="kpi-grid">
    <div class="card"><div class="eyebrow">DATASET SHAPE</div><div class="kpi-val">{ov.get('total_rows', 0):,} × {ov.get('total_columns', 0)}</div><div class="kpi-sub">{ov.get('duplicated_rows', 0):,} duplicate rows</div></div>
    <div class="card"><div class="eyebrow">DATA QUALITY</div><div class="kpi-val" style="color:{qual_col}">{qual:.1f}%</div><div class="kpi-sub">{ov.get('missing_percentage', 0.0):.2f}% missing cells</div></div>
    <div class="card"><div class="eyebrow">KPI MEAN ({target})</div><div class="kpi-val">{_fmt(summary.get('target_mean'))}</div><div class="kpi-sub">Total: {_fmt(summary.get('target_sum'))}</div></div>
    <div class="card"><div class="eyebrow">6-STEP FORECAST</div><div class="kpi-val" style="color:{growth_col}">{growth:+.1f}%</div><div class="kpi-sub">{escape(str(pred.get('trend_label', '')))} (R² = {pred.get('r2', 0):.2f})</div></div>
  </div>

  {dash_section_html}

  {ai_action_block_html or f'''<div class="card sec" data-sec="ai">
    <h2>AI Executive Brief & Prescriptive Plan</h2>
    <p>{escape(str(ai.get("executive_summary", "")))}</p>
    <div class="rec-grid">{recs_html}</div>
  </div>'''}

  <div class="card sec" data-sec="summary">
    <h2>Summary Analysis</h2>
    <ul>{highlights_html}</ul>
    <input class="search" placeholder="Filter columns..." oninput="filterCols(this.value)"/>
    <table id="colTable">
      <thead><tr><th>Column</th><th>Type</th><th>Nulls</th><th>Unique</th><th>Mean</th><th>Max</th></tr></thead>
      <tbody>{col_rows}</tbody>
    </table>
  </div>

  <div class="grid-2">
    <div class="card sec" data-sec="rootcause">
      <h2>Diagnostic & Root Cause Analysis</h2>
      <p class="sub">{escape(str(ai.get("root_cause_narrative", "")))}</p>
      <h3>Business Problems Detected</h3>
      <div class="rec-grid">{biz_problems_html}</div>
      <ul>{rc_findings_html}</ul>
      {_svg_root_cause_chart(rc)}
      <h3>Numeric Drivers</h3>
      <table><thead><tr><th>Feature</th><th>Corr (r)</th><th>Impact</th><th>Direction</th></tr></thead><tbody>{num_driver_rows}</tbody></table>
      <h3>Segment Drivers</h3>
      <table><thead><tr><th>Dimension</th><th>Segment</th><th>Rows</th><th>Mean</th><th>Lift</th></tr></thead><tbody>{seg_driver_rows}</tbody></table>
    </div>

    <div class="card sec" data-sec="predictive">
      <h2>Predictive Forecast ({escape(str(pred.get("trend_label", "")))})</h2>
      <p class="sub">{escape(str(ai.get("predictive_narrative", "")))}</p>
      <ul>{pred_insights_html}</ul>
      {_svg_forecast_chart(pred)}
      <h3>6-Step Projection</h3>
      <table><thead><tr><th>Horizon</th><th>Predicted Value</th><th>95% Confidence Band</th></tr></thead><tbody>{fc_rows}</tbody></table>
    </div>
  </div>
</div>
<script>
function filterSec(sec, btn) {{
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('.sec').forEach(el => {{
    el.style.display = (sec === 'all' || el.dataset.sec === sec) ? '' : 'none';
  }});
}}
function filterCols(q) {{
  q = q.toLowerCase();
  document.querySelectorAll('#colTable tbody tr').forEach(tr => {{
    tr.style.display = tr.textContent.toLowerCase().includes(q) ? '' : 'none';
  }});
}}
</script>
</body>
</html>"""

    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html, encoding="utf-8")
    return html
