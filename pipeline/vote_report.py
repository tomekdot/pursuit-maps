#!/usr/bin/env python3
"""Vote report generator: vote_report.md + SVG charts + interactive HTML.

Uses only the Python standard library and emits a self-contained HTML file
(no CDN, no external JS/CSS).  All trend metrics are based on 5-Star votes.
"""

import argparse
import html
import json
import math
import sys
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:  # script mode: python3 pipeline/vote_report.py
    from periodic_report import (
        clean_spaced_name,
        clean_text,
        fetch_sheet_maps,
        index_maps_by_uid,
        incomplete_star_state,
        parse_snapshot_ts,
    )
except ImportError:  # package mode: python3 -m pipeline.vote_report
    from pipeline.periodic_report import (
        clean_spaced_name,
        clean_text,
        fetch_sheet_maps,
        index_maps_by_uid,
        incomplete_star_state,
        parse_snapshot_ts,
    )

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
HISTORY_PATH = DATA_DIR / "vote_history.json"
FEEDBACK_CACHE = DATA_DIR / "feedback_full_json"
REPORT_PATH = BASE_DIR / "vote_report.md"
CHARTS_DIR = BASE_DIR / "reports" / "charts"
EXPLORER_PATH = BASE_DIR / "reports" / "vote_history.html"

MIN_VOTES = 20
LOW_VOTES = 5
TREND_EPS = 0.05
SPARK_CHARS = "▁▂▃▄▅▆▇█"
SPARK_FLAT = "▄"
CATEGORY_ORDER = ("rising", "falling", "flat", "new", "anomaly")
CATEGORY_TITLES = {
    "rising": "📈 Rising",
    "falling": "📉 Falling",
    "flat": "➖ Flat",
    "new": "🆕 New / ⏳ Too few votes",
    "anomaly": "⚠️ Anomaly",
}
CATEGORY_COLORS = {
    "rising": "#16a34a",
    "falling": "#be123c",
    "flat": "#64748b",
    "new": "#2563eb",
    "anomaly": "#ea580c",
}


# ── Small helpers ────────────────────────────────────────────────────────────


def _f(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _i(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def clean_map_name(name):
    """Decode HTML entities, fix spaced-out names, collapse whitespace."""
    return clean_spaced_name(html.unescape(str(name or "")))


def md_cell(value, max_len=0):
    """Safe Markdown table cell (escaped pipe, optional truncation)."""
    text = clean_text(str(value if value is not None else ""))
    if max_len and len(text) > max_len:
        text = text[:max_len]
    return text.replace("|", "\\|")


def fmt_avg(value, suffix=True):
    value = _f(value)
    if value <= 0:
        return "—"
    return f"{value:.1f}/5" if suffix else f"{value:.1f}"


def fmt_delta(delta):
    if delta is None:
        return "—"
    return f"{delta:+.2f}"


def sparkline(values, max_len=14):
    """Unicode sparkline (▁..█) for a numeric series.

    Empty input -> "—", a single point -> "▄", a constant series -> repeated
    "▄" (flat mid-level glyph).  Longer series are bucket-averaged to max_len.
    """
    vals = []
    for v in values or []:
        if v is None:
            continue
        try:
            vals.append(float(v))
        except (TypeError, ValueError):
            continue
    if not vals:
        return "—"
    if len(vals) == 1:
        return SPARK_FLAT
    if len(vals) > max_len:
        buckets = []
        step = len(vals) / float(max_len)
        for i in range(max_len):
            start = int(i * step)
            end = max(start + 1, int((i + 1) * step))
            chunk = vals[start:end]
            buckets.append(sum(chunk) / len(chunk))
        vals = buckets
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-9:
        return SPARK_FLAT * len(vals)
    out = []
    for v in vals:
        level = int(round((v - lo) / (hi - lo) * 7))
        out.append(SPARK_CHARS[max(0, min(7, level))])
    return "".join(out)


def valid_rating_point(avg, votes):
    """A usable 5★ rating point (positive average and at least one vote)."""
    return avg > 0 and votes > 0


def bad_rating_point(avg, votes):
    """Corrupt snapshot point: rating present but vote count is zero."""
    return avg > 0 and votes <= 0


def fmt_ts_label(timestamp):
    dt = parse_snapshot_ts(timestamp)
    if dt is not None:
        return dt.strftime("%Y-%m-%d %H:%M")
    return str(timestamp or "unknown").strip() or "unknown"


def load_history(history_path=HISTORY_PATH):
    path = Path(history_path)
    if not path.exists():
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    snaps = data.get("snapshots", []) if isinstance(data, dict) else data
    return snaps if isinstance(snaps, list) else []


def load_current_maps():
    """Current map rows: sheet first (metadata + tracked count), else cache."""
    try:
        rows = fetch_sheet_maps()
    except Exception:
        rows = None
    if rows:
        return rows, "sheet"
    if FEEDBACK_CACHE.exists():
        try:
            with open(FEEDBACK_CACHE, encoding="utf-8") as f:
                rows = json.load(f)
            if isinstance(rows, list) and rows:
                return rows, "feedback cache"
        except (OSError, json.JSONDecodeError):
            pass
    return [], "none"


# ── Analysis ─────────────────────────────────────────────────────────────────


def _timeline(snapshots, now_dt):
    """Normalised chronological snapshot entries with maps keyed by UID."""
    entries = []
    for pos, snap in enumerate(snapshots):
        if not isinstance(snap, dict):
            continue
        raw_ts = snap.get("timestamp")
        dt = parse_snapshot_ts(raw_ts)
        maps = index_maps_by_uid(
            [m for m in snap.get("maps", []) or [] if isinstance(m, dict)],
            f"daily history {raw_ts}")
        maps = {uid: m for uid, m in maps.items() if not incomplete_star_state(m)}
        entries.append({
            "pos": pos,
            "raw_ts": raw_ts,
            "dt": dt,
            "label": fmt_ts_label(raw_ts),
            "maps": maps,
        })
    if all(e["dt"] is not None for e in entries):
        entries.sort(key=lambda e: (e["dt"], e["pos"]))
    dates = [e["label"] for e in entries]
    now_label = now_dt.strftime("%Y-%m-%d %H:%M")
    dates.append(now_label)
    return entries, dates, len(dates) - 1


def _anomaly_reasons(current_avg, current_votes, seq):
    """Detect impossible 5★ data in the latest state / valid transitions."""
    reasons = []
    if bad_rating_point(current_avg, current_votes):
        reasons.append(
            f"5★ rating {current_avg:.1f}/5 but 5★ vote count is 0")
    for (_, prev_avg, prev_votes), (_, cur_avg, cur_votes) in zip(seq, seq[1:]):
        if prev_votes > 0 and cur_votes < prev_votes:
            msg = (f"5★ votes dropped by {prev_votes - cur_votes} "
                   f"({prev_votes} → {cur_votes})")
            if msg not in reasons:
                reasons.append(msg)
        delta_votes = cur_votes - prev_votes
        if (delta_votes > 0 and prev_votes > 0
                and prev_avg > 0 and cur_avg > 0):
            total = prev_votes + delta_votes
            lowest = (prev_votes * prev_avg + delta_votes * 1.0) / total
            highest = (prev_votes * prev_avg + delta_votes * 5.0) / total
            if cur_avg < lowest - 0.061 or cur_avg > highest + 0.061:
                msg = (
                    f"5★ avg changed {cur_avg - prev_avg:+.2f} with only "
                    f"{delta_votes} new vote(s) — mathematically impossible")
                if msg not in reasons:
                    reasons.append(msg)
    return reasons


def _analyse_map(uid, hist_entries, current, now_idx):
    """Build one map record (5★ trend, sparkline, sparse series, anomalies)."""
    raw = []  # (timeline index, avg, votes)
    for idx, entry in enumerate(hist_entries):
        hm = entry["maps"].get(uid)
        if not hm:
            continue
        raw.append((idx, _f(hm.get("stars_avg")), _i(hm.get("stars_total"))))

    cur_avg = _f(current.get("stars_avg"))
    cur_votes = _i(current.get("stars_total"))

    # Sparse points for the explorer: drop corrupt historical points
    # (rating > 0 but 0 votes), collapse unchanged snapshots, keep changes.
    stored = []
    for idx, avg, votes in raw:
        if bad_rating_point(avg, votes):
            continue
        avg_r = round(avg, 2)
        if stored and stored[-1][1] == avg_r and stored[-1][2] == votes:
            continue
        stored.append([idx, avg_r, votes])
    now_point = [now_idx, round(cur_avg, 2), cur_votes]
    if not stored or stored[-1][1] != now_point[1] or stored[-1][2] != now_point[2]:
        stored.append(now_point)
    # If unchanged, keep the last stored index; JS carries the value forward.

    # Start = first usable historical observation (0/0 is allowed as "no rating").
    start_point = None
    for idx, avg, votes in raw:
        if bad_rating_point(avg, votes):
            continue
        start_point = (idx, avg, votes)
        break
    start_exists = start_point is not None
    start_avg = None
    start_votes = None
    if start_exists:
        start_avg = start_point[1] if start_point[1] > 0 else None
        start_votes = start_point[2]

    now_avg = cur_avg if cur_avg > 0 else None
    delta = None
    if start_avg is not None and now_avg is not None:
        delta = now_avg - start_avg
    new_votes = (cur_votes - start_votes) if start_exists else cur_votes

    # Transitions use valid positive-vote points + current state (also if bad).
    seq = [(idx, avg, votes) for idx, avg, votes in raw
           if valid_rating_point(avg, votes)]
    if cur_avg > 0 or cur_votes > 0:
        if not seq or (round(seq[-1][1], 2), seq[-1][2]) != (round(cur_avg, 2), cur_votes):
            seq.append((now_idx, cur_avg, cur_votes))
    reasons = _anomaly_reasons(cur_avg, cur_votes, seq)

    # Trend classification: 5★ only.
    if reasons:
        category = "anomaly"
    elif cur_votes < LOW_VOTES or start_avg is None or now_avg is None:
        category = "new"
    elif delta is not None and delta >= TREND_EPS:
        category = "rising"
    elif delta is not None and delta <= -TREND_EPS:
        category = "falling"
    else:
        category = "flat"

    if category == "anomaly":
        trend_label = "⚠ Anomaly"
    elif category == "new":
        trend_label = "🆕 New" if (not start_exists or start_avg is None) else "⏳ Too few votes"
    elif category == "rising":
        trend_label = "📈 Rising"
    elif category == "falling":
        trend_label = "📉 Falling"
    else:
        trend_label = "➖ Flat"

    # Rated values for the Unicode sparkline (corrupt points skipped).
    rated_values = [avg for _, avg, votes in raw
                    if valid_rating_point(avg, votes)]
    if cur_avg > 0:
        rated_values.append(cur_avg)
    spark = sparkline(rated_values)

    # Rated history for the standalone SVG charts (sparse changes are fine).
    chart_points = []
    last_chart = None
    for idx, avg, votes in raw:
        if not valid_rating_point(avg, votes):
            continue
        avg_r = round(avg, 2)
        if last_chart != avg_r:
            chart_points.append((idx, avg_r))
            last_chart = avg_r
    if cur_avg > 0 and last_chart != round(cur_avg, 2):
        chart_points.append((now_idx, round(cur_avg, 2)))

    return {
        "uid": uid,
        "name": clean_map_name(current.get("name")),
        "author": clean_text(current.get("author") or ""),
        "env": clean_text(current.get("env") or ""),
        "category": category,
        "trend_label": trend_label,
        "spark": spark,
        "start_exists": start_exists,
        "start_avg": start_avg,
        "now_avg": now_avg,
        "start_votes": start_votes if start_exists else None,
        "now_votes": cur_votes,
        "delta": delta,
        "new_votes": new_votes,
        "reasons": reasons,
        "points": stored,
        "chart_points": chart_points,
    }


def _daily_summary(hist_entries, current_unique, now_dt):
    """Movement in the last 24 h (baseline = newest snapshot <= now - 24h)."""
    if not hist_entries:
        return {
            "baseline": "—", "changed": 0, "risers": 0, "fallers": 0,
            "new_votes": 0, "new_maps": 0, "compared": 0,
        }
    target = now_dt - timedelta(hours=24)
    dated = [e for e in hist_entries if e["dt"] is not None and e["dt"] <= target]
    baseline = dated[-1] if dated else hist_entries[-1]
    prev_maps = baseline["maps"]
    risers = fallers = new_maps = new_votes = compared = 0
    for uid, cur in current_unique.items():
        prev = prev_maps.get(uid)
        if prev is None:
            new_maps += 1
            continue
        compared += 1
        cv = _i(cur.get("stars_total"))
        pv = _i(prev.get("stars_total"))
        if cv > pv:
            new_votes += cv - pv
        ca = _f(cur.get("stars_avg"))
        pa = _f(prev.get("stars_avg"))
        if valid_rating_point(ca, cv) and valid_rating_point(pa, pv):
            delta = ca - pa
            if delta >= TREND_EPS:
                risers += 1
            elif delta <= -TREND_EPS:
                fallers += 1
    return {
        "baseline": baseline["label"],
        "baseline_raw": baseline.get("raw_ts") or "—",
        "changed": risers + fallers,
        "risers": risers,
        "fallers": fallers,
        "new_votes": new_votes,
        "new_maps": new_maps,
        "compared": compared,
    }


def _overview(hist_entries, current_maps, now_idx, dates_len):
    """Aggregate 5★ average and total vote counts for every timeline point."""
    out = []
    for idx, entry in enumerate(hist_entries):
        rated = []
        votes = 0
        for m in entry["maps"].values():
            avg = _f(m.get("stars_avg"))
            total = _i(m.get("stars_total"))
            if valid_rating_point(avg, total):
                rated.append(avg)
                votes += total
        if rated:
            out.append({
                "idx": idx,
                "avg": sum(rated) / len(rated),
                "votes": votes,
                "rated": len(rated),
            })
    rated = []
    votes = 0
    for m in current_maps:
        avg = _f(m.get("stars_avg"))
        total = _i(m.get("stars_total"))
        if valid_rating_point(avg, total):
            rated.append(avg)
            votes += total
    if rated:
        out.append({
            "idx": now_idx,
            "avg": sum(rated) / len(rated),
            "votes": votes,
            "rated": len(rated),
        })
    return out


def build_model(snapshots, current_maps, now=None):
    """Build the complete report model from history + current rows."""
    now_dt = now or datetime.now(timezone.utc)
    if isinstance(now_dt, str):
        now_dt = parse_snapshot_ts(now_dt) or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    hist_entries, dates, now_idx = _timeline(snapshots, now_dt)
    current = []
    indexed = index_maps_by_uid(current_maps or [], "daily report input")
    for row in indexed.values():
        if not isinstance(row, dict):
            continue
        uid = str(row.get("uid") or "")
        if not uid:
            continue
        current.append(row)

    # Union of current rows (including any duplicated sheet row) and
    # history-only maps.
    seen_uids = set()
    source_rows = list(current)
    for row in current:
        uid = str(row.get("uid") or "")
        if uid:
            seen_uids.add(uid)
    for entry in hist_entries:
        for uid, hm in entry["maps"].items():
            if uid in seen_uids:
                continue
            seen_uids.add(uid)
            source_rows.append({
                "uid": uid,
                "name": hm.get("name", ""),
                "author": "",
                "env": "",
                "stars_avg": hm.get("stars_avg", 0),
                "stars_total": hm.get("stars_total", 0),
            })

    maps = []
    for idx, row in enumerate(source_rows):
        uid = str(row.get("uid") or "")
        rec = _analyse_map(uid, hist_entries, row, now_idx)
        rec["idx"] = idx
        maps.append(rec)

    # Unique current maps (first sheet row wins) for summaries/rankings.
    current_unique = OrderedDict()
    for row in current:
        uid = str(row.get("uid") or "")
        if uid and uid not in current_unique:
            current_unique[uid] = row
    first_by_uid = {}
    for rec in maps:
        first_by_uid.setdefault(rec["uid"], rec)

    today = _daily_summary(hist_entries, current_unique, now_dt)

    counts = {key: 0 for key in CATEGORY_ORDER}
    for rec in maps:
        counts[rec["category"]] = counts.get(rec["category"], 0) + 1

    top_pool = []
    for uid, row in current_unique.items():
        avg = _f(row.get("stars_avg"))
        votes = _i(row.get("stars_total"))
        if avg > 0 and votes >= MIN_VOTES:
            top_pool.append((avg, votes, clean_map_name(row.get("name")),
                             clean_text(row.get("author") or ""),
                             clean_text(row.get("env") or ""), uid))
    top_pool.sort(key=lambda t: (-t[0], -t[1], t[2].casefold()))
    top10 = []
    for rank, (avg, votes, name, author, env, uid) in enumerate(top_pool[:10], 1):
        rec = first_by_uid.get(uid)
        top10.append({
            "rank": rank, "name": name, "author": author, "env": env,
            "avg": avg, "votes": votes,
            "delta": rec["delta"] if rec else None,
        })

    tracked = len(current) if current else len(maps)
    rated = sum(1 for row in current if _f(row.get("stars_avg")) > 0)
    if not current:
        rated = sum(1 for rec in maps if rec["now_avg"] is not None)

    first_ts = snapshots[0].get("timestamp") if snapshots else None
    last_ts = snapshots[-1].get("timestamp") if snapshots else None
    if hist_entries:
        first_ts = hist_entries[0]["raw_ts"]
        last_ts = hist_entries[-1]["raw_ts"]

    kpis = [
        {"label": "Tracked maps", "value": str(tracked),
         "sub": f"{rated} rated of {tracked} tracked"},
        {"label": "Rising", "value": str(counts["rising"]), "sub": "5★ avg up"},
        {"label": "Falling", "value": str(counts["falling"]), "sub": "5★ avg down"},
        {"label": "Flat", "value": str(counts["flat"]), "sub": "no big change"},
        {"label": "New / low votes", "value": str(counts["new"]),
         "sub": f"< {LOW_VOTES} votes or no baseline"},
        {"label": "Anomalies", "value": str(counts["anomaly"]),
         "sub": "inconsistent 5★ data"},
    ]

    return {
        "generated": now_dt.strftime("%Y-%m-%d %H:%M UTC"),
        "now_dt": now_dt,
        "now_idx": now_idx,
        "dates": dates,
        "snapshots": snapshots,
        "hist_entries": hist_entries,
        "snapshot_count": len(snapshots),
        "first_ts": first_ts,
        "last_ts": last_ts,
        "tracked": tracked,
        "rated": rated,
        "maps": maps,
        "counts": counts,
        "today": today,
        "top10": top10,
        "overview": _overview(hist_entries, current, now_idx, len(dates)),
        "kpis": kpis,
        "anomalies": [m for m in maps if m["reasons"]],
    }


# ── Standalone SVG charts ────────────────────────────────────────────────────


def _svg_esc(value):
    return html.escape(str(value), quote=True)


def _axis_ticks(lo, hi, count=4):
    if count < 2:
        return [lo]
    if abs(hi - lo) < 1e-9:
        return [lo]
    return [lo + (hi - lo) * i / (count - 1) for i in range(count)]


def _empty_svg(title, width, height, message):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
        f'height="{height}" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{_svg_esc(title)}">'
        f'<rect width="{width}" height="{height}" rx="14" fill="#f8fafc"/>'
        f'<text x="24" y="34" font-family="system-ui, -apple-system, Segoe UI, sans-serif" '
        f'font-size="16" font-weight="700" fill="#0f172a">{_svg_esc(title)}</text>'
        f'<text x="{width / 2}" y="{height / 2 + 12}" text-anchor="middle" '
        f'font-family="system-ui, -apple-system, Segoe UI, sans-serif" '
        f'font-size="13" fill="#64748b">{_svg_esc(message)}</text>'
        f'</svg>'
    )


def render_line_chart_svg(title, subtitle, series, dates, y_min=1.0, y_max=5.0,
                          width=820, height=390, empty_message="No 5★ history yet"):
    """Render a multi-line SVG chart (lines over shared timeline indices)."""
    usable = [s for s in series if s.get("points")]
    if not usable:
        return _empty_svg(title, width, height, empty_message)

    n_dates = max(2, len(dates))
    legend_rows = min(3, max(1, (len(usable) + 1) // 2))
    top = 86 + (legend_rows - 1) * 18
    left, right, bottom = 48, 18, 40
    plot_w = width - left - right
    plot_h = height - top - bottom
    if plot_h < 40:
        plot_h = 40

    def x_of(idx):
        return left + (max(0, min(n_dates - 1, idx)) / (n_dates - 1)) * plot_w

    def y_of(val):
        span = (y_max - y_min) or 1.0
        frac = (max(y_min, min(y_max, val)) - y_min) / span
        return top + (1.0 - frac) * plot_h

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{_svg_esc(title)}">',
        '<rect width="100%" height="100%" rx="14" fill="#f8fafc"/>',
        f'<text x="24" y="30" font-family="system-ui, -apple-system, Segoe UI, sans-serif" '
        f'font-size="16" font-weight="700" fill="#0f172a">{_svg_esc(title)}</text>',
        f'<text x="24" y="49" font-family="system-ui, -apple-system, Segoe UI, sans-serif" '
        f'font-size="11" fill="#64748b">{_svg_esc(subtitle)}</text>',
    ]
    # Legend (2 columns)
    for i, s in enumerate(usable[:6]):
        col = i % 2
        row = i // 2
        lx = 24 + col * (width - 48) / 2
        ly = 68 + row * 18
        color = s.get("color") or "#2563eb"
        out.append(
            f'<line x1="{lx:.1f}" y1="{ly - 4:.1f}" x2="{lx + 16:.1f}" y2="{ly - 4:.1f}" '
            f'stroke="{color}" stroke-width="3" stroke-linecap="round"/>')
        label = s.get("label", "")
        if len(label) > 34:
            label = label[:33] + "…"
        out.append(
            f'<text x="{lx + 22:.1f}" y="{ly:.1f}" '
            f'font-family="system-ui, -apple-system, Segoe UI, sans-serif" '
            f'font-size="11" fill="#334155">{_svg_esc(label)}</text>')

    # Grid + Y labels
    for val in _axis_ticks(y_min, y_max, 5):
        yy = y_of(val)
        out.append(
            f'<line x1="{left}" y1="{yy:.1f}" x2="{width - right}" y2="{yy:.1f}" '
            f'stroke="#e2e8f0" stroke-width="1"/>')
        out.append(
            f'<text x="{left - 8}" y="{yy + 4:.1f}" text-anchor="end" '
            f'font-family="system-ui, sans-serif" font-size="10" fill="#64748b">'
            f'{val:.1f}</text>')
    # X labels
    tick_positions = sorted(set([0, (n_dates - 1) // 3, (n_dates - 1) * 2 // 3, n_dates - 1]))
    for idx in tick_positions:
        if not dates:
            break
        label = str(dates[idx])[:10]
        out.append(
            f'<text x="{x_of(idx):.1f}" y="{height - 14}" text-anchor="middle" '
            f'font-family="system-ui, sans-serif" font-size="10" fill="#64748b">'
            f'{_svg_esc(label)}</text>')
    # Lines
    for s in usable[:6]:
        color = s.get("color") or "#2563eb"
        pts = s["points"]
        if len(pts) == 1:
            idx, val = pts[0]
            out.append(
                f'<circle cx="{x_of(idx):.1f}" cy="{y_of(val):.1f}" r="4" '
                f'fill="{color}"/>')
            continue
        d = " ".join(
            ("M" if i == 0 else "L") + f"{x_of(idx):.1f},{y_of(val):.1f}"
            for i, (idx, val) in enumerate(pts))
        out.append(
            f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2.4" '
            f'stroke-linejoin="round" stroke-linecap="round"/>')
        idx, val = pts[-1]
        out.append(
            f'<circle cx="{x_of(idx):.1f}" cy="{y_of(val):.1f}" r="3.4" '
            f'fill="{color}" stroke="#f8fafc" stroke-width="1.5"/>')
    out.append("</svg>")
    return "\n".join(out)


def render_overview_svg(overview, dates, width=820, height=400):
    """Two-panel overview SVG: average 5★ rating + total 5★ votes."""
    title = "5★ Rating & Vote Volume Across History"
    usable = [p for p in overview if p.get("avg") is not None]
    if not usable:
        return _empty_svg(title, width, height, "No 5★ history yet")
    n_dates = max(2, len(dates))
    left, right = 52, 22
    plot_w = width - left - right
    top1, bottom1 = 62, 176
    top2, bottom2 = 226, 350
    h1 = bottom1 - top1
    h2 = bottom2 - top2

    def x_of(idx):
        return left + (max(0, min(n_dates - 1, idx)) / (n_dates - 1)) * plot_w

    def y1(val):
        frac = (max(1.0, min(5.0, val)) - 1.0) / 4.0
        return top1 + (1.0 - frac) * h1

    max_votes = max([1] + [p.get("votes", 0) for p in usable])
    max_votes = max(1, int(math.ceil(max_votes / 1000.0) * 1000))

    def y2(val):
        return top2 + (1.0 - max(0, min(max_votes, val)) / max_votes) * h2

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{_svg_esc(title)}">',
        '<rect width="100%" height="100%" rx="14" fill="#f8fafc"/>',
        f'<text x="24" y="28" font-family="system-ui, -apple-system, Segoe UI, sans-serif" '
        f'font-size="16" font-weight="700" fill="#0f172a">{_svg_esc(title)}</text>',
        f'<text x="24" y="46" font-family="system-ui, -apple-system, Segoe UI, sans-serif" '
        f'font-size="11" fill="#64748b">All tracked maps · valid 5★ snapshots only</text>',
        f'<text x="{left}" y="{top1 - 8}" font-family="system-ui, sans-serif" '
        f'font-size="11" font-weight="600" fill="#334155">Average 5★ rating</text>',
        f'<text x="{left}" y="{top2 - 8}" font-family="system-ui, sans-serif" '
        f'font-size="11" font-weight="600" fill="#334155">Total 5★ votes</text>',
    ]
    for val in _axis_ticks(1.0, 5.0, 5):
        yy = y1(val)
        out.append(
            f'<line x1="{left}" y1="{yy:.1f}" x2="{width - right}" y2="{yy:.1f}" '
            f'stroke="#e2e8f0" stroke-width="1"/>')
        out.append(
            f'<text x="{left - 8}" y="{yy + 4:.1f}" text-anchor="end" '
            f'font-family="system-ui, sans-serif" font-size="10" fill="#64748b">'
            f'{val:.1f}</text>')
    for val in _axis_ticks(0, max_votes, 4):
        yy = y2(val)
        out.append(
            f'<line x1="{left}" y1="{yy:.1f}" x2="{width - right}" y2="{yy:.1f}" '
            f'stroke="#e2e8f0" stroke-width="1"/>')
        out.append(
            f'<text x="{left - 8}" y="{yy + 4:.1f}" text-anchor="end" '
            f'font-family="system-ui, sans-serif" font-size="10" fill="#64748b">'
            f'{int(round(val)):,}</text>')
    # x ticks
    tick_positions = sorted(set([0, (n_dates - 1) // 3, (n_dates - 1) * 2 // 3, n_dates - 1]))
    for idx in tick_positions:
        if not dates:
            break
        out.append(
            f'<text x="{x_of(idx):.1f}" y="{height - 14}" text-anchor="middle" '
            f'font-family="system-ui, sans-serif" font-size="10" fill="#64748b">'
            f'{_svg_esc(str(dates[idx])[:10])}</text>')
    # Lines + subtle fill for votes
    for key, color, y_fn, top_p, bottom_p in (
            ("avg", "#0284c7", y1, top1, bottom1),
            ("votes", "#16a34a", y2, top2, bottom2)):
        pts = [(p["idx"], p[key]) for p in usable]
        if len(pts) == 1:
            out.append(
                f'<circle cx="{x_of(pts[0][0]):.1f}" cy="{y_fn(pts[0][1]):.1f}" '
                f'r="4" fill="{color}"/>')
            continue
        d = " ".join(
            ("M" if i == 0 else "L") + f"{x_of(idx):.1f},{y_fn(val):.1f}"
            for i, (idx, val) in enumerate(pts))
        area = (d + f" L{x_of(pts[-1][0]):.1f},{bottom_p:.1f} "
                     f"L{x_of(pts[0][0]):.1f},{bottom_p:.1f} Z")
        out.append(
            f'<path d="{area}" fill="{color}" opacity="0.08"/>')
        out.append(
            f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2.4" '
            f'stroke-linejoin="round" stroke-linecap="round"/>')
        out.append(
            f'<circle cx="{x_of(pts[-1][0]):.1f}" cy="{y_fn(pts[-1][1]):.1f}" '
            f'r="3.4" fill="{color}" stroke="#f8fafc" stroke-width="1.5"/>')
    last = usable[-1]
    out.append(
        f'<text x="{width - right}" y="{top1 - 8}" text-anchor="end" '
        f'font-family="system-ui, sans-serif" font-size="11" font-weight="700" '
        f'fill="#0284c7">{last["avg"]:.2f}/5</text>')
    out.append(
        f'<text x="{width - right}" y="{top2 - 8}" text-anchor="end" '
        f'font-family="system-ui, sans-serif" font-size="11" font-weight="700" '
        f'fill="#16a34a">{int(last["votes"]):,} votes</text>')
    out.append("</svg>")
    return "\n".join(out)


def write_charts(model, charts_dir=CHARTS_DIR):
    """Write the three standalone SVG charts embedded in vote_report.md."""
    charts_dir = Path(charts_dir)
    charts_dir.mkdir(parents=True, exist_ok=True)
    dates = model["dates"]
    maps = model["maps"]

    overview = render_overview_svg(model["overview"], dates)
    with open(charts_dir / "vote_trends_overview.svg", "w", encoding="utf-8") as f:
        f.write(overview)

    def top_series(category, reverse=True):
        pool = [m for m in maps
                if m["category"] == category and m["chart_points"]]
        if category == "rising":
            pool.sort(key=lambda m: (-(m["delta"] or 0), -m["new_votes"], m["name"].casefold()))
        else:
            pool.sort(key=lambda m: ((m["delta"] or 0), -m["new_votes"], m["name"].casefold()))
        pool = pool[:6]
        palette = (["#16a34a", "#0ea5e9", "#7c3aed", "#f59e0b", "#db2777", "#0d9488"]
                   if category == "rising" else
                   ["#be123c", "#ea580c", "#7c3aed", "#0ea5e9", "#db2777", "#475569"])
        series = []
        for i, m in enumerate(pool):
            label = f"{m['name']} ({m['delta']:+.2f})" if m["delta"] is not None else m["name"]
            series.append({
                "label": label,
                "color": palette[i % len(palette)],
                "points": sorted(m["chart_points"]),
            })
        return series

    risers = render_line_chart_svg(
        "Top 5★ Risers — first snapshot to now",
        "5★ rating over time · top 6 rising maps (minimum change +0.05)",
        top_series("rising"), dates, empty_message="No rising maps in this history yet")
    with open(charts_dir / "vote_trends_risers.svg", "w", encoding="utf-8") as f:
        f.write(risers)

    fallers = render_line_chart_svg(
        "Top 5★ Fallers — first snapshot to now",
        "5★ rating over time · top 6 falling maps (minimum change -0.05)",
        top_series("falling"), dates, empty_message="No falling maps in this history yet")
    with open(charts_dir / "vote_trends_fallers.svg", "w", encoding="utf-8") as f:
        f.write(fallers)
    return {
        "overview": charts_dir / "vote_trends_overview.svg",
        "risers": charts_dir / "vote_trends_risers.svg",
        "fallers": charts_dir / "vote_trends_fallers.svg",
    }


# ── Markdown report ──────────────────────────────────────────────────────────


def _md_map_row(m):
    if m["spark"] and m["spark"] != "—":
        spark = f"`{m['spark']}`"
    else:
        spark = "—"
    start_avg = fmt_avg(m["start_avg"], suffix=False) if m["start_exists"] else "—"
    now_avg = fmt_avg(m["now_avg"], suffix=False)
    start_votes = str(m["start_votes"]) if m["start_exists"] else "—"
    return "| " + " | ".join([
        md_cell(m["name"] or "—"),
        md_cell(m["author"] or "—"),
        md_cell(m["trend_label"]),
        spark,
        md_cell(f"{start_avg} → {now_avg}"),
        md_cell(fmt_delta(m["delta"])),
        md_cell(f"{start_votes} → {m['now_votes']}"),
        md_cell(f"{m['new_votes']:+d}"),
    ]) + " |"


def render_markdown(model):
    lines = []
    add = lines.append
    today = model["today"]
    counts = model["counts"]
    first = fmt_ts_label(model["first_ts"]) if model["first_ts"] else "—"
    last = fmt_ts_label(model["last_ts"]) if model["last_ts"] else "—"

    add(f"# 🗳️ Vote Report — {model['generated']}")
    add("")
    add("[Interactive per-map charts](reports/vote_history.html)")
    add("")
    add(f"_Generated: {model['generated']} · "
        f"Vote history: {first} → {last} · "
        f"{model['snapshot_count']} snapshots_")
    add("")
    add("## Snapshot")
    add("")
    add(f"- **{model['rated']} rated of {model['tracked']} tracked** maps "
        f"(5★ rating > 0; all maps in the sheet are tracked)")
    add(f"- **5★ rating is the only trend metric** — YES/NO columns are not used")
    add(f"- **History window:** {first} → {last} · "
        f"**{model['snapshot_count']} snapshots** + current sheet state")
    add("")

    add("## Summary")
    add("")
    add(f"### Last 24 hours / latest snapshot")
    add("")
    add(f"_Compared with `{today.get('baseline_raw', today['baseline'])}` "
        f"(newest snapshot at or before 24 h ago)._")
    add("")
    add(f"- Maps compared: **{today['compared']}** · "
        f"5★ rating changes: **{today['changed']}** "
        f"({today['risers']} up, {today['fallers']} down)")
    add(f"- New 5★ votes: **+{today['new_votes']:,}** · "
        f"Maps not in 24 h baseline: **{today['new_maps']}**")
    add("")
    add("### Full history")
    add("")
    add(f"- 📈 Rising: **{counts['rising']}** · "
        f"📉 Falling: **{counts['falling']}** · "
        f"➖ Flat: **{counts['flat']}**")
    add(f"- 🆕 New / ⏳ Too few votes (< {LOW_VOTES} votes or no baseline): "
        f"**{counts['new']}**")
    add(f"- ⚠️ Data anomalies: **{counts['anomaly']}**")
    add("")

    add("## Charts")
    add("")
    add("![5★ rating and vote volume across history]"
        "(reports/charts/vote_trends_overview.svg)")
    add("")
    add("![Top 5★ risers](reports/charts/vote_trends_risers.svg)")
    add("")
    add("![Top 5★ fallers](reports/charts/vote_trends_fallers.svg)")
    add("")

    add(f"## Top 10 by 5-Star Rating (min. {MIN_VOTES} votes)")
    add("")
    add(f"_Only maps with at least **{MIN_VOTES}** 5★ votes; 1-vote maps are excluded._")
    add("")
    add("| # | Map | Author | Env | 5★ Avg | 5★ Votes | Δ 5★ |")
    add("|---|-----|--------|-----|--------|----------|------|")
    if model["top10"]:
        for row in model["top10"]:
            add("| " + " | ".join([
                str(row["rank"]),
                md_cell(row["name"] or "—"),
                md_cell(row["author"] or "—"),
                md_cell(row["env"] or "—"),
                md_cell(fmt_avg(row["avg"])),
                str(row["votes"]),
                md_cell(fmt_delta(row["delta"])),
            ]) + " |")
    else:
        add(f"| — | No maps with at least {MIN_VOTES} 5★ votes | — | — | — | — | — |")
    add("")

    if model["anomalies"]:
        add("## ⚠️ Data Anomalies")
        add("")
        add("_These rows have inconsistent or impossible 5★ data. "
            "Check the sheet cells; charts skip corrupt historical snapshots._")
        add("")
        for m in model["anomalies"]:
            name = md_cell(m["name"] or "—")
            author = md_cell(m["author"] or "—")
            reasons = "; ".join(m["reasons"])
            add(f"- **{name}** ({author}): {reasons}")
        add("")

    add("## All Maps — 5★ History & Sparklines")
    add("")
    add("_Sparkline: 5★ average over available snapshots (`▁` low → `█` high; "
        "flat level is `▄`). `Start → Now` compares the first usable snapshot "
        "with the current sheet row. Corrupt zero-vote history points are skipped._")
    add("")
    for cat in CATEGORY_ORDER:
        rows = [m for m in model["maps"] if m["category"] == cat]
        if not rows:
            continue
        if cat == "rising":
            rows.sort(key=lambda m: (-(m["delta"] or 0), -m["new_votes"],
                                     m["name"].casefold()))
        elif cat == "falling":
            rows.sort(key=lambda m: ((m["delta"] or 0), -m["new_votes"],
                                     m["name"].casefold()))
        elif cat == "new":
            rows.sort(key=lambda m: (-m["now_votes"], m["name"].casefold()))
        elif cat == "flat":
            rows.sort(key=lambda m: (-m["now_votes"], m["name"].casefold()))
        else:
            rows.sort(key=lambda m: m["name"].casefold())
        add(f"### {CATEGORY_TITLES[cat]} ({len(rows)})")
        add("")
        add("| Map | Author | Trend | 5★ Sparkline | Start → Now | Δ 5★ | Votes (Start → Now) | New 5★ |")
        add("|---|---|---|---|---|---|---|---|")
        for m in rows:
            add(_md_map_row(m))
        add("")
    return "\n".join(lines).rstrip() + "\n"


# ── Interactive HTML explorer ────────────────────────────────────────────────


EXPLORER_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Vote History — Pursuit Maps</title>
<style>
:root {
  --bg: #f1f5f9;
  --panel: #ffffff;
  --panel-2: #f8fafc;
  --ink: #0f172a;
  --muted: #64748b;
  --line: #e2e8f0;
  --accent: #2563eb;
  --shadow: 0 1px 2px rgba(15, 23, 42, .06), 0 8px 24px rgba(15, 23, 42, .06);
}
html[data-theme="dark"] {
  --bg: #0b1220;
  --panel: #111a2e;
  --panel-2: #0e1628;
  --ink: #e2e8f0;
  --muted: #94a3b8;
  --line: #22304a;
  --accent: #60a5fa;
  --shadow: 0 1px 2px rgba(0, 0, 0, .4), 0 8px 24px rgba(0, 0, 0, .35);
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  background: var(--bg);
  color: var(--ink);
  font: 14px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  -webkit-font-smoothing: antialiased;
}
a { color: var(--accent); }
.wrap { width: min(1560px, 100% - 32px); margin: 0 auto; }
.top {
  background: var(--panel);
  border-bottom: 1px solid var(--line);
  padding: 22px 0 18px;
}
.eyebrow {
  margin: 0 0 4px;
  color: var(--muted);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: .1em;
  text-transform: uppercase;
}
h1 { margin: 0; font-size: clamp(22px, 3vw, 34px); letter-spacing: -.02em; }
.sub { margin: 6px 0 0; color: var(--muted); max-width: 820px; }
.top-actions { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-top: 14px; }
.btn, button.pill, select, input[type="search"] {
  font: inherit;
  color: var(--ink);
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 999px;
  padding: 7px 12px;
}
.btn, button.pill { cursor: pointer; }
.btn:hover, button.pill:hover { border-color: var(--accent); }
a.btn { text-decoration: none; display: inline-flex; align-items: center; }
main { padding: 18px 0 56px; }
.kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  margin: 0 0 14px;
}
.kpi {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 11px 13px;
  box-shadow: var(--shadow);
}
.kpi .label { color: var(--muted); font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; }
.kpi .value { font-size: 23px; font-weight: 800; letter-spacing: -.02em; line-height: 1.15; margin-top: 2px; }
.kpi .sub { color: var(--muted); font-size: 11px; margin-top: 2px; }
.controls {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 16px;
  padding: 12px 14px;
  box-shadow: var(--shadow);
  margin-bottom: 10px;
  display: grid;
  gap: 10px;
}
.search-row { display: flex; flex-wrap: wrap; gap: 10px; }
input[type="search"] { flex: 1 1 260px; min-width: 190px; border-radius: 10px; padding: 9px 12px; }
select { border-radius: 10px; padding: 9px 10px; }
.pills { display: flex; flex-wrap: wrap; gap: 7px; align-items: center; }
.pills .caption { color: var(--muted); font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: .05em; margin-right: 2px; }
button.pill { border-radius: 999px; padding: 5px 11px; font-size: 12px; background: var(--panel-2); }
button.pill[aria-pressed="true"] { background: var(--accent); border-color: var(--accent); color: #fff; }
button.pill .count { opacity: .75; margin-left: 4px; font-variant-numeric: tabular-nums; }
.status { color: var(--muted); font-size: 12px; margin: 6px 2px 12px; }
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(330px, 1fr));
  gap: 12px;
}
.card {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 16px;
  padding: 12px 12px 10px;
  box-shadow: var(--shadow);
  cursor: pointer;
  transition: transform .12s ease, border-color .12s ease;
  min-width: 0;
}
.card:hover, .card:focus-visible { transform: translateY(-1px); border-color: var(--accent); outline: none; }
.card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
.card h3 {
  margin: 0;
  font-size: 14px;
  line-height: 1.3;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.meta { margin: 3px 0 0; color: var(--muted); font-size: 11px; }
.badge {
  flex: 0 0 auto;
  font-size: 11px;
  font-weight: 800;
  border-radius: 999px;
  padding: 3px 8px;
  white-space: nowrap;
  border: 1px solid currentColor;
  font-variant-numeric: tabular-nums;
}
.badge.rising { color: #16a34a; background: rgba(22, 163, 74, .1); }
.badge.falling { color: #be123c; background: rgba(190, 18, 60, .1); }
.badge.flat { color: #64748b; background: rgba(100, 116, 139, .12); }
.badge.new { color: #2563eb; background: rgba(37, 99, 235, .1); }
.badge.anomaly { color: #ea580c; background: rgba(234, 88, 12, .12); }
html[data-theme="dark"] .badge.rising { color: #4ade80; }
html[data-theme="dark"] .badge.falling { color: #fb7185; }
html[data-theme="dark"] .badge.flat { color: #94a3b8; }
html[data-theme="dark"] .badge.new { color: #7dd3fc; }
html[data-theme="dark"] .badge.anomaly { color: #fb923c; }
.card-figure { margin: 7px 0 4px; }
.chart { display: block; width: 100%; height: auto; overflow: visible; }
.chart text { user-select: none; }
.card-foot {
  display: flex; flex-wrap: wrap; gap: 4px 12px;
  color: var(--muted); font-size: 11px; margin-top: 5px;
  font-variant-numeric: tabular-nums;
}
.card-foot strong { color: var(--ink); font-weight: 700; }
.sentinel { display: flex; justify-content: center; padding: 22px 0 0; min-height: 44px; }
.sentinel button { padding: 8px 18px; }
.sentinel button[hidden] { display: none; }
.modal[hidden] { display: none; }
.modal {
  position: fixed; inset: 0; z-index: 50;
  background: rgba(2, 6, 23, .62);
  display: flex; align-items: flex-start; justify-content: center;
  padding: 28px 14px;
  overflow-y: auto;
}
.modal-card {
  position: relative;
  width: min(920px, 100%);
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 18px;
  padding: 20px 20px 22px;
  box-shadow: 0 24px 60px rgba(0, 0, 0, .35);
}
.modal-card h2 { margin: 0 36px 4px 0; font-size: clamp(18px, 2.4vw, 26px); line-height: 1.22; }
.modal-card h3 { margin: 18px 0 6px; font-size: 13px; text-transform: uppercase; letter-spacing: .05em; color: var(--muted); }
#modalClose {
  position: absolute; top: 12px; right: 12px;
  width: 34px; height: 34px; border-radius: 50%;
  border: 1px solid var(--line); background: var(--panel-2); color: var(--ink);
  font-size: 16px; cursor: pointer;
}
.warn {
  margin: 10px 0 0; padding: 9px 11px;
  border: 1px solid rgba(234, 88, 12, .45);
  background: rgba(234, 88, 12, .08);
  border-radius: 10px;
  font-size: 12px;
}
.warn ul { margin: 5px 0 0 18px; padding: 0; }
.modal-chart { margin: 10px 0 0; }
.table-wrap { max-height: 260px; overflow: auto; border: 1px solid var(--line); border-radius: 10px; }
table.points { width: 100%; border-collapse: collapse; font-size: 12px; font-variant-numeric: tabular-nums; }
table.points th, table.points td { padding: 6px 9px; border-bottom: 1px solid var(--line); text-align: right; white-space: nowrap; }
table.points th:first-child, table.points td:first-child { text-align: left; }
table.points thead th { position: sticky; top: 0; background: var(--panel-2); z-index: 1; }
.tooltip {
  position: fixed; z-index: 100; pointer-events: none;
  background: #0f172a; color: #f8fafc;
  padding: 5px 8px; border-radius: 7px; font-size: 11px; white-space: nowrap;
  box-shadow: 0 6px 18px rgba(0, 0, 0, .3);
}
html[data-theme="dark"] .tooltip { background: #e2e8f0; color: #0f172a; }
.chart .pt { cursor: crosshair; }
@media (max-width: 640px) {
  .wrap { width: min(1560px, 100% - 20px); }
  .grid { grid-template-columns: 1fr; }
  .modal { padding: 10px; }
  .modal-card { padding: 16px 12px 18px; }
}
@media print {
  html, body { background: #fff !important; color: #000 !important; }
  .top { border-bottom: 1px solid #ccc; padding: 8px 0; }
  .top-actions, .controls, .status, .sentinel, .modal, .tooltip { display: none !important; }
  .wrap { width: 100%; }
  main { padding: 8px 0; }
  .kpis { grid-template-columns: repeat(6, 1fr); }
  .kpi, .card { box-shadow: none; border: 1px solid #ccc; break-inside: avoid; }
  .grid { grid-template-columns: repeat(2, 1fr); gap: 8px; }
  .card { cursor: default; }
}
</style>
</head>
<body>
<header class="top">
  <div class="wrap">
    <p class="eyebrow">Pursuit Maps · 5★ vote history</p>
    <h1>Every map's 5★ rating, over time</h1>
    <p class="sub">Interactive explorer for all tracked maps: rating curve, vote volume, anomalies, and every history point. Built from <code>data/vote_history.json</code> plus the latest sheet state.</p>
    <div class="top-actions">
      <a class="btn" href="../vote_report.md">Open vote_report.md</a>
      <button id="themeToggle" class="btn" type="button" aria-label="Toggle light and dark theme">🌙 Dark</button>
    </div>
  </div>
</header>
<main class="wrap">
  <section id="kpis" class="kpis" aria-label="Key numbers"></section>
  <section class="controls" aria-label="Filters">
    <div class="search-row">
      <input id="search" type="search" placeholder="Search map name or author…" autocomplete="off" aria-label="Search map or author">
      <select id="sort" aria-label="Sort maps">
        <option value="rise">Biggest rise</option>
        <option value="drop">Biggest drop</option>
        <option value="newvotes">Most new votes</option>
        <option value="votes">Most votes</option>
        <option value="alpha">Alphabetical</option>
      </select>
    </div>
    <div class="pills" id="catFilters" role="group" aria-label="Trend filter"></div>
    <div class="pills" id="envFilters" role="group" aria-label="Environment filter"></div>
  </section>
  <p id="status" class="status" role="status"></p>
  <section id="grid" class="grid" aria-live="polite"></section>
  <div id="sentinel" class="sentinel"><button id="moreBtn" type="button">Load more</button></div>
</main>
<div id="modal" class="modal" hidden role="dialog" aria-modal="true" aria-labelledby="modalTitle">
  <div class="modal-card" role="document">
    <button id="modalClose" type="button" aria-label="Close map details">✕</button>
    <div id="modalBody"></div>
  </div>
</div>
<div id="tooltip" class="tooltip" hidden></div>
<script>
const DATA = __DATA__;
(function () {
  "use strict";
  const dates = DATA.dates || [];
  const maps = DATA.maps || [];
  const BATCH = 36;
  const state = { cat: "all", env: "all", q: "", sort: "rise", shown: 0, filtered: [] };
  const grid = document.getElementById("grid");
  const statusEl = document.getElementById("status");
  const sentinel = document.getElementById("sentinel");
  const moreBtn = document.getElementById("moreBtn");
  const modal = document.getElementById("modal");
  const modalBody = document.getElementById("modalBody");
  const tooltip = document.getElementById("tooltip");
  const themeBtn = document.getElementById("themeToggle");
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }
  function colorFor(cat) {
    return { rising: "#16a34a", falling: "#be123c", flat: "#64748b", new: "#2563eb", anomaly: "#ea580c" }[cat] || "#64748b";
  }
  function avgText(v) { return (v != null && v > 0) ? Number(v).toFixed(1) + "/5" : "—"; }
  function avgShort(v) { return (v != null && v > 0) ? Number(v).toFixed(1) : "—"; }
  function deltaText(d) { return (d == null) ? "—" : (d >= 0 ? "+" : "") + Number(d).toFixed(2); }
  function badgeText(m) {
    if (m.c === "anomaly") return "⚠ Anomaly";
    if (m.c === "new") return (m.sa == null || m.sv == null) ? "🆕 New" : "⏳ Low votes";
    if (m.c === "rising") return "▲ " + deltaText(m.d);
    if (m.c === "falling") return "▼ " + deltaText(m.d);
    return "→ " + deltaText(m.d == null ? 0 : m.d);
  }
  function fullSeries(m) {
    if (m._full) return m._full;
    const p = m.p || [];
    const out = [];
    if (!p.length) { m._full = out; return out; }
    let k = 0;
    let cur = null;
    const lastIdx = Math.max(dates.length - 1, p[p.length - 1][0]);
    for (let i = p[0][0]; i <= lastIdx; i++) {
      while (k < p.length && p[k][0] === i) {
        cur = { i: i, avg: p[k][1], votes: p[k][2] };
        k++;
      }
      if (cur) out.push(cur);
    }
    m._full = out;
    return out;
  }
  function niceMax(v) {
    if (!(v > 0)) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    const n = v / p;
    return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
  }
  function buildChart(m, big, full) {
    const W = big ? 840 : 330;
    const H = big ? 350 : 152;
    const padL = big ? 46 : 32;
    const padR = big ? 16 : 10;
    const padT = 10;
    const padB = big ? 26 : 18;
    const plotW = W - padL - padR;
    const lineH = big ? 185 : 78;
    const gap = big ? 28 : 14;
    const barsTop = padT + lineH + gap;
    const barsH = H - barsTop - padB;
    const lastIdx = Math.max(1, dates.length - 1);
    const color = colorFor(m.c);
    const x = function (i) { return padL + (Math.max(0, Math.min(lastIdx, i)) / lastIdx) * plotW; };
    const yLine = function (v) { return padT + (1 - (Math.max(1, Math.min(5, v)) - 1) / 4) * lineH; };
    let maxV = 1;
    for (let i = 0; i < full.length; i++) maxV = Math.max(maxV, full[i].votes || 0);
    maxV = niceMax(maxV);
    const yBar = function (v) { return barsTop + barsH - (Math.max(0, Math.min(maxV, v)) / maxV) * barsH; };
    const parts = [];
    parts.push('<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="5-Star rating and vote history for ' + esc(m.n) + '">');
    // line grid 1..5
    for (let v = 1; v <= 5; v++) {
      const yy = yLine(v);
      parts.push('<line x1="' + padL + '" y1="' + yy.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + yy.toFixed(1) + '" stroke="currentColor" stroke-opacity="0.11" stroke-width="1"/>');
      if (big || v === 1 || v === 3 || v === 5) {
        parts.push('<text x="' + (padL - 5) + '" y="' + (yy + 3.5).toFixed(1) + '" text-anchor="end" font-size="' + (big ? 10 : 8) + '" fill="currentColor" opacity="0.55">' + v + '</text>');
      }
    }
    // vote bars: draw a block for each change point over the span it covers
    const changes = [];
    for (let j = 0; j < full.length; j++) {
      if (j === 0 || full[j].votes !== full[j - 1].votes) changes.push(full[j]);
    }
    const unit = plotW / lastIdx;
    for (let j = 0; j < changes.length; j++) {
      const p0 = changes[j];
      const nextIdx = (j + 1 < changes.length) ? changes[j + 1].i : lastIdx;
      const x0 = x(p0.i) - unit * 0.35;
      const x1 = x(nextIdx) + unit * 0.35;
      const yy = yBar(p0.votes);
      const hh = barsTop + barsH - yy;
      if (hh > 0.2) {
        parts.push('<rect x="' + Math.max(padL, x0).toFixed(1) + '" y="' + yy.toFixed(1) + '" width="' + Math.max(1.5, Math.min(W - padR, x1) - Math.max(padL, x0)).toFixed(1) + '" height="' + hh.toFixed(1) + '" rx="' + (big ? 2 : 1) + '" fill="' + color + '" opacity="0.22"/>');
      }
    }
    // rating line
    const rated = full.filter(function (p) { return p.avg > 0; });
    if (rated.length === 1) {
      parts.push('<circle cx="' + x(rated[0].i).toFixed(1) + '" cy="' + yLine(rated[0].avg).toFixed(1) + '" r="' + (big ? 4 : 3) + '" fill="' + color + '"/>');
    } else if (rated.length > 1) {
      let d = "";
      for (let j = 0; j < rated.length; j++) {
        d += (j === 0 ? "M" : "L") + x(rated[j].i).toFixed(1) + "," + yLine(rated[j].avg).toFixed(1);
        if (j < rated.length - 1) d += " ";
      }
      parts.push('<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="' + (big ? 2.6 : 2) + '" stroke-linejoin="round" stroke-linecap="round"/>');
      if (!big) {
        const lastR = rated[rated.length - 1];
        parts.push('<circle cx="' + x(lastR.i).toFixed(1) + '" cy="' + yLine(lastR.avg).toFixed(1) + '" r="2.6" fill="' + color + '"/>');
      }
    } else {
      parts.push('<text x="' + (padL + plotW / 2) + '" y="' + (padT + lineH / 2) + '" text-anchor="middle" font-size="' + (big ? 12 : 9) + '" fill="currentColor" opacity="0.5">No 5★ rating yet</text>');
    }
    if (big && rated.length) {
      for (let j = 0; j < rated.length; j++) {
        const p = rated[j];
        const prev = j > 0 ? rated[j - 1] : null;
        const dlt = prev ? p.avg - prev.avg : null;
        const tip = dates[p.i] + " | " + avgText(p.avg) + " | " + p.votes + " votes | Δ " + deltaText(dlt);
        parts.push('<circle class="pt" cx="' + x(p.i).toFixed(1) + '" cy="' + yLine(p.avg).toFixed(1) + '" r="7" fill="transparent" data-tip="' + esc(tip) + '"/>');
        parts.push('<circle cx="' + x(p.i).toFixed(1) + '" cy="' + yLine(p.avg).toFixed(1) + '" r="2.1" fill="' + color + '" pointer-events="none"/>');
      }
    }
    // x labels
    const tickIdx = big ? [0, Math.floor(lastIdx / 3), Math.floor(lastIdx * 2 / 3), lastIdx] : [0, lastIdx];
    const seen = {};
    for (let j = 0; j < tickIdx.length; j++) {
      const idx = tickIdx[j];
      if (seen[idx]) continue;
      seen[idx] = true;
      const label = (dates[idx] || "").slice(0, 10);
      parts.push('<text x="' + x(idx).toFixed(1) + '" y="' + (H - 5) + '" text-anchor="' + (idx === 0 ? "start" : idx === lastIdx ? "end" : "middle") + '" font-size="' + (big ? 10 : 8) + '" fill="currentColor" opacity="0.55">' + esc(label) + '</text>');
    }
    // baseline for bars
    parts.push('<line x1="' + padL + '" y1="' + (barsTop + barsH) + '" x2="' + (W - padR) + '" y2="' + (barsTop + barsH) + '" stroke="currentColor" stroke-opacity="0.18" stroke-width="1"/>');
    parts.push('</svg>');
    return parts.join("");
  }
  function cardFoot(m) {
    const sa = (m.sa != null) ? avgShort(m.sa) : "—";
    const na = (m.na != null) ? avgShort(m.na) : "—";
    const sv = (m.sv != null) ? m.sv : "—";
    const g = (m.g >= 0 ? "+" : "") + m.g;
    return '<span><strong>' + sa + ' → ' + na + '</strong> · Δ ' + deltaText(m.d) + '</span>' +
      '<span>Votes <strong>' + sv + ' → ' + m.nv + '</strong></span>' +
      '<span>New 5★ <strong>' + g + '</strong></span>';
  }
  function cardHTML(m) {
    const full = fullSeries(m);
    const badge = '<span class="badge ' + m.c + '">' + esc(badgeText(m)) + '</span>';
    return '<article class="card" tabindex="0" role="button" data-idx="' + m.idx + '" aria-label="Open chart for ' + esc(m.n) + '">' +
      '<div class="card-head"><div><h3>' + esc(m.n) + '</h3><p class="meta">' + esc(m.a || "—") + ' · ' + esc(m.e || "—") + '</p></div>' + badge + '</div>' +
      '<div class="card-figure">' + buildChart(m, false, full) + '</div>' +
      '<div class="card-foot">' + cardFoot(m) + '</div></article>';
  }
  function sortMaps(arr) {
    const d = function (m) { return m.d == null ? 0 : m.d; };
    const byName = function (a, b) { return a.n.localeCompare(b.n, undefined, { sensitivity: "base" }); };
    switch (state.sort) {
      case "drop": return arr.sort(function (a, b) { return d(a) - d(b) || b.g - a.g || byName(a, b); });
      case "newvotes": return arr.sort(function (a, b) { return b.g - a.g || d(b) - d(a) || byName(a, b); });
      case "votes": return arr.sort(function (a, b) { return b.nv - a.nv || d(b) - d(a) || byName(a, b); });
      case "alpha": return arr.sort(byName);
      default: return arr.sort(function (a, b) { return d(b) - d(a) || b.g - a.g || byName(a, b); });
    }
  }
  function applyFilters() {
    const q = state.q.trim().toLowerCase();
    const list = maps.filter(function (m) {
      if (state.cat !== "all" && m.c !== state.cat) return false;
      if (state.env !== "all" && m.e !== state.env) return false;
      if (!q) return true;
      return (m.n || "").toLowerCase().indexOf(q) !== -1 || (m.a || "").toLowerCase().indexOf(q) !== -1;
    });
    sortMaps(list);
    state.filtered = list;
    state.shown = 0;
    grid.innerHTML = "";
    renderBatch();
  }
  function renderBatch() {
    const list = state.filtered;
    if (state.shown >= list.length) { updateStatus(); return; }
    const next = list.slice(state.shown, state.shown + BATCH);
    const frag = document.createDocumentFragment();
    const tpl = document.createElement("template");
    for (let i = 0; i < next.length; i++) {
      tpl.innerHTML = cardHTML(next[i]);
      const node = tpl.content.firstElementChild;
      frag.appendChild(node);
    }
    grid.appendChild(frag);
    state.shown += next.length;
    updateStatus();
    if (io) { io.unobserve(sentinel); io.observe(sentinel); }
  }
  function updateStatus() {
    const total = state.filtered.length;
    statusEl.textContent = "Showing " + state.shown + " of " + total + " matching maps · " +
      DATA.kpis[0].value + " tracked (" + DATA.kpis[0].sub + ") · " + DATA.dates.length + " timeline points";
    moreBtn.hidden = state.shown >= total;
  }
  function renderKpis() {
    const box = document.getElementById("kpis");
    box.innerHTML = DATA.kpis.map(function (k) {
      return '<div class="kpi"><div class="label">' + esc(k.label) + '</div><div class="value">' + esc(k.value) + '</div><div class="sub">' + esc(k.sub) + '</div></div>';
    }).join("");
  }
  function renderPills() {
    const catBox = document.getElementById("catFilters");
    const cats = [["all", "All"], ["rising", "Rising"], ["falling", "Falling"], ["flat", "Flat"], ["new", "New / Low votes"], ["anomaly", "Anomaly"]];
    const counts = { all: maps.length, rising: 0, falling: 0, flat: 0, new: 0, anomaly: 0 };
    maps.forEach(function (m) { counts[m.c] = (counts[m.c] || 0) + 1; });
    catBox.innerHTML = '<span class="caption">Trend</span>' + cats.map(function (c) {
      return '<button type="button" class="pill" data-cat="' + c[0] + '" aria-pressed="' + (state.cat === c[0]) + '">' + esc(c[1]) + '<span class="count">' + counts[c[0]] + '</span></button>';
    }).join("");
    const envBox = document.getElementById("envFilters");
    const envs = [["all", "All envs"], ["Stadium", "Stadium"], ["Canyon", "Canyon"], ["Lagoon", "Lagoon"], ["Valley", "Valley"]];
    envBox.innerHTML = '<span class="caption">Environment</span>' + envs.map(function (e) {
      return '<button type="button" class="pill" data-env="' + e[0] + '" aria-pressed="' + (state.env === e[0]) + '">' + esc(e[1]) + '</button>';
    }).join("");
    catBox.addEventListener("click", function (ev) {
      const btn = ev.target.closest("button[data-cat]");
      if (!btn) return;
      state.cat = btn.getAttribute("data-cat");
      catBox.querySelectorAll("button").forEach(function (b) { b.setAttribute("aria-pressed", String(b === btn)); });
      applyFilters();
    });
    envBox.addEventListener("click", function (ev) {
      const btn = ev.target.closest("button[data-env]");
      if (!btn) return;
      state.env = btn.getAttribute("data-env");
      envBox.querySelectorAll("button").forEach(function (b) { b.setAttribute("aria-pressed", String(b === btn)); });
      applyFilters();
    });
  }
  function showTip(el, ev) {
    tooltip.textContent = el.getAttribute("data-tip") || "";
    tooltip.hidden = false;
    moveTip(ev);
  }
  function moveTip(ev) {
    const pad = 12;
    let left = ev.clientX + pad;
    let top = ev.clientY + pad;
    if (left + tooltip.offsetWidth > window.innerWidth - 8) left = ev.clientX - tooltip.offsetWidth - pad;
    if (top + tooltip.offsetHeight > window.innerHeight - 8) top = ev.clientY - tooltip.offsetHeight - pad;
    tooltip.style.left = Math.max(4, left) + "px";
    tooltip.style.top = Math.max(4, top) + "px";
  }
  function hideTip() { tooltip.hidden = true; }
  function openModal(m) {
    const full = fullSeries(m);
    const rows = full.map(function (p, j) {
      const prev = j > 0 ? full[j - 1] : null;
      const dlt = prev && p.avg > 0 && prev.avg > 0 ? p.avg - prev.avg : null;
      return '<tr><td>' + esc(dates[p.i] || "") + '</td><td>' + avgText(p.avg) + '</td><td>' + p.votes + '</td><td>' + deltaText(dlt) + '</td><td>' + (j === 0 ? "first" : (dlt == null ? "—" : (Math.abs(dlt) >= 0.05 ? (dlt > 0 ? "▲" : "▼") : "→"))) + '</td></tr>';
    }).join("");
    const warn = (m.r && m.r.length) ? '<div class="warn"><strong>⚠ Data anomaly:</strong><ul>' + m.r.map(function (r) { return '<li>' + esc(r) + '</li>'; }).join("") + '</ul></div>' : "";
    modalBody.innerHTML = '<h2 id="modalTitle">' + esc(m.n) + '</h2>' +
      '<p class="meta">' + esc(m.a || "—") + ' · ' + esc(m.e || "—") + ' · <span class="badge ' + m.c + '">' + esc(badgeText(m)) + '</span></p>' +
      '<p class="meta">' + cardFoot(m) + '</p>' + warn +
      '<div class="modal-chart">' + buildChart(m, true, full) + '</div>' +
      '<h3>History points (' + full.length + ')</h3>' +
      '<div class="table-wrap"><table class="points"><thead><tr><th>Date</th><th>5★ Avg</th><th>5★ Votes</th><th>Δ 5★</th><th></th></tr></thead><tbody>' + rows + '</tbody></table></div>';
    modal.hidden = false;
    document.body.style.overflow = "hidden";
    modalBody.querySelectorAll(".pt").forEach(function (el) {
      el.addEventListener("mouseenter", function (ev) { showTip(el, ev); });
      el.addEventListener("mousemove", moveTip);
      el.addEventListener("mouseleave", hideTip);
    });
    document.getElementById("modalClose").focus();
  }
  function closeModal() {
    modal.hidden = true;
    document.body.style.overflow = "";
    hideTip();
  }
  function setTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    themeBtn.textContent = theme === "dark" ? "☀️ Light" : "🌙 Dark";
    themeBtn.setAttribute("aria-pressed", String(theme === "dark"));
  }
  let savedTheme = null;
  try { savedTheme = localStorage.getItem("pursuitVoteTheme"); } catch (e) {}
  setTheme(savedTheme || (prefersDark ? "dark" : "light"));
  themeBtn.addEventListener("click", function () {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    setTheme(next);
    try { localStorage.setItem("pursuitVoteTheme", next); } catch (e) {}
  });
  document.getElementById("search").addEventListener("input", function (ev) {
    state.q = ev.target.value;
    applyFilters();
  });
  document.getElementById("sort").addEventListener("change", function (ev) {
    state.sort = ev.target.value;
    applyFilters();
  });
  grid.addEventListener("click", function (ev) {
    const card = ev.target.closest(".card");
    if (!card) return;
    const m = maps[Number(card.getAttribute("data-idx"))];
    if (m) openModal(m);
  });
  grid.addEventListener("keydown", function (ev) {
    if (ev.key !== "Enter" && ev.key !== " ") return;
    const card = ev.target.closest(".card");
    if (!card) return;
    ev.preventDefault();
    const m = maps[Number(card.getAttribute("data-idx"))];
    if (m) openModal(m);
  });
  modal.addEventListener("click", function (ev) {
    if (ev.target === modal) closeModal();
  });
  document.getElementById("modalClose").addEventListener("click", closeModal);
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && !modal.hidden) closeModal();
  });
  moreBtn.addEventListener("click", renderBatch);
  let io = null;
  if ("IntersectionObserver" in window) {
    io = new IntersectionObserver(function (entries) {
      if (entries.some(function (e) { return e.isIntersecting; })) renderBatch();
    }, { rootMargin: "600px 0px" });
    io.observe(sentinel);
  }
  renderKpis();
  renderPills();
  applyFilters();
})();
</script>
</body>
</html>
"""


def _explorer_payload(model):
    maps_payload = []
    for m in model["maps"]:
        maps_payload.append({
            "idx": m["idx"],
            "u": m["uid"],
            "n": m["name"],
            "a": m["author"],
            "e": m["env"],
            "c": m["category"],
            "d": None if m["delta"] is None else round(m["delta"], 2),
            "sa": None if m["start_avg"] is None else round(m["start_avg"], 2),
            "na": None if m["now_avg"] is None else round(m["now_avg"], 2),
            "sv": m["start_votes"],
            "nv": m["now_votes"],
            "g": m["new_votes"],
            "r": m["reasons"],
            "p": m["points"],
        })
    first = fmt_ts_label(model["first_ts"]) if model["first_ts"] else "—"
    last = fmt_ts_label(model["last_ts"]) if model["last_ts"] else "—"
    return {
        "generated": model["generated"],
        "dates": model["dates"],
        "first": first,
        "last": last,
        "snapshots": model["snapshot_count"],
        "kpis": model["kpis"],
        "maps": maps_payload,
    }


def render_explorer_html(model):
    payload = _explorer_payload(model)
    data_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # Keep the inline JSON safe inside <script>.
    data_json = data_json.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return EXPLORER_TEMPLATE.replace("__DATA__", data_json)


# ── Output + snapshot append ─────────────────────────────────────────────────


def append_history_snapshot(history_path, maps, now_dt=None, max_snapshots=90):
    """Append a slim snapshot only when the vote state changed."""
    indexed = index_maps_by_uid(maps, "daily snapshot")
    if len(indexed) != len(maps) or any(
            m.get("_incomplete_votes") or incomplete_star_state(m) for m in maps):
        print("WARNING: incomplete or duplicate vote data; daily snapshot not written", file=sys.stderr)
        return 0
    path = Path(history_path)
    history = {"snapshots": []}
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                history = loaded
        except (OSError, json.JSONDecodeError):
            pass
    snaps = history.setdefault("snapshots", [])
    slim = [{
        "uid": str(m.get("uid") or ""),
        "name": clean_map_name(m.get("name")),
        "yn_rating": _f(m.get("yn_rating")),
        "yn_votes": _i(m.get("yn_votes")),
        "stars_avg": _f(m.get("stars_avg")),
        "stars_total": _i(m.get("stars_total")),
    } for m in maps if isinstance(m, dict) and m.get("uid")]
    if snaps:
        prev = index_maps_by_uid(snaps[-1].get("maps", []), "daily snapshot baseline")

        def same(m):
            p = prev.get(m["uid"])
            if p is None:
                return False
            return (abs(m["stars_avg"] - _f(p.get("stars_avg"))) < 0.001
                    and m["stars_total"] == _i(p.get("stars_total"))
                    and abs(m["yn_rating"] - _f(p.get("yn_rating"))) < 0.001
                    and m["yn_votes"] == _i(p.get("yn_votes")))

        if len(prev) == len(slim) and all(same(m) for m in slim):
            return len(snaps)
    now_dt = now_dt or datetime.now(timezone.utc)
    if isinstance(now_dt, str):
        now_dt = parse_snapshot_ts(now_dt) or datetime.now(timezone.utc)
    snaps.append({
        "timestamp": now_dt.strftime("%Y-%m-%d %H:%M UTC"),
        "maps": slim,
    })
    if len(snaps) > max_snapshots:
        history["snapshots"] = snaps[-max_snapshots:]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)
    return len(history["snapshots"])


def generate_vote_report(current_maps=None, history_path=HISTORY_PATH,
                         report_path=REPORT_PATH, charts_dir=CHARTS_DIR,
                         explorer_path=EXPLORER_PATH, now=None,
                         append_snapshot=False, snapshot_maps=None):
    """Generate vote_report.md, SVG charts and reports/vote_history.html."""
    snapshots = load_history(history_path)
    source = "provided"
    if current_maps is None:
        current_maps, source = load_current_maps()
    if not current_maps:
        if snapshots and snapshots[-1].get("maps"):
            current_maps = snapshots[-1]["maps"]
            source = "latest snapshot"
        else:
            return None
    now_dt = now or datetime.now(timezone.utc)
    if isinstance(now_dt, str):
        now_dt = parse_snapshot_ts(now_dt) or datetime.now(timezone.utc)
    model = build_model(snapshots, current_maps, now=now_dt)

    report_path = Path(report_path)
    explorer_path = Path(explorer_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    explorer_path.parent.mkdir(parents=True, exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(render_markdown(model))
    chart_paths = write_charts(model, charts_dir=charts_dir)
    with open(explorer_path, "w", encoding="utf-8") as f:
        f.write(render_explorer_html(model))

    if append_snapshot:
        to_append = snapshot_maps if snapshot_maps is not None else current_maps
        if (len(index_maps_by_uid(current_maps, "daily current sheet")) != len(current_maps)
                or any(m.get("_incomplete_votes") or incomplete_star_state(m) for m in current_maps)):
            print("WARNING: current sheet is ambiguous; snapshot not written", file=sys.stderr)
        else:
            append_history_snapshot(history_path, to_append, now_dt=now_dt)

    model["paths"] = {
        "report": report_path,
        "explorer": explorer_path,
        "charts": chart_paths,
    }
    model["source"] = source
    return model


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate vote report + charts + HTML explorer")
    parser.add_argument("--history", default=str(HISTORY_PATH))
    parser.add_argument("--report", default=str(REPORT_PATH))
    parser.add_argument("--charts-dir", default=str(CHARTS_DIR))
    parser.add_argument("--explorer", default=str(EXPLORER_PATH))
    parser.add_argument("--append-snapshot", action="store_true",
                        help="Append the current vote state to vote_history.json")
    parser.add_argument("--current-json",
                        help="Use this JSON file (list of map dicts) as current rows")
    parser.add_argument("--now", help="Override current UTC timestamp")
    args = parser.parse_args(argv)
    current = None
    if args.current_json:
        with open(args.current_json, encoding="utf-8") as f:
            current = json.load(f)
    model = generate_vote_report(
        current_maps=current,
        history_path=args.history,
        report_path=args.report,
        charts_dir=args.charts_dir,
        explorer_path=args.explorer,
        now=args.now,
        append_snapshot=args.append_snapshot,
    )
    if model is None:
        print("No current maps or history found; nothing generated.", file=sys.stderr)
        return 1
    print(
        f"Vote report: {model['tracked']} tracked, {model['rated']} rated, "
        f"{model['snapshot_count']} snapshots, "
        f"{model['counts']['rising']} rising / {model['counts']['falling']} falling / "
        f"{model['counts']['flat']} flat / {model['counts']['new']} new-low / "
        f"{model['counts']['anomaly']} anomaly")
    for label, path in model["paths"].items():
        if label == "charts":
            for p in path.values():
                print(f"  {p} ({p.stat().st_size:,} bytes)")
        else:
            print(f"  {path} ({path.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
