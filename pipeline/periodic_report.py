#!/usr/bin/env python3
"""
Pursuit Maps - Periodic (Lunar-phase) Report Generator
=======================================================

Generates comprehensive community-facing reports on a lunar cadence:
one report every ~4 moon phases (~7 days = new moon, first quarter,
full moon, last quarter). The report surfaces NEW characteristics of the
map pool that the daily vote_report does not:

  * How ratings changed over time (needs >= 2 vote_history snapshots)
  * Which maps are best / most popular / most improved / most declined
  * Which maps are being actively rated right now ("commonly played"
    proxy = fastest-growing vote counts, since raw play logs are unavailable)
  * Distribution by environment, author and map type (with ASCII charts)
  * 5-Star / YN rating histograms
  * New maps that appeared since the previous periodic report

DATA SOURCE: the Google Sheet via the public gviz API (source of truth,
includes all maps + author/env/maptype/notes + YN and 5-Star votes).
The script ALSO appends a snapshot to data/vote_history.json on every run
so the time-series for "how ratings changed" grows automatically.

No third-party dependencies (pure stdlib). Charts are ASCII bars so the
markdown renders anywhere (GitHub, chat, Sheet).

Usage:
    python3 periodic_report.py                 # generate now (weekly cadence)
    python3 periodic_report.py --cadence weekly
    python3 periodic_report.py --cadence monthly
    python3 periodic_report.py --auto          # only generate if due
    python3 periodic_report.py --no-snapshot   # don't append to vote_history
"""

import argparse
import html
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sheet_columns

# ── Paths ────────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent.parent.resolve()
DATA_DIR = BASE_DIR / "data"
CURATED = DATA_DIR / "feedback_full.json"
HISTORY_PATH = DATA_DIR / "vote_history.json"
REPORTS_DIR = BASE_DIR / "reports" / "periodic"
LATEST_PATH = BASE_DIR / "reports" / "latest_periodic.md"
LAST_RUN_PATH = DATA_DIR / "last_periodic_run.json"
LAST_REPORT_PATH = DATA_DIR / "last_periodic_report.json"

# ── Sheet (gviz, public read) ─────────────────────────────────────────────────
SHEET_ID = "1PwcF1PXHnYhyE23-VPqHewkD_lcNMPIg7LXDN_NaVHQ"
SHEET_GID = 763170857
SHEET_API = (f"https://docs.google.com/spreadsheets/d/{SHEET_ID}"
             f"/gviz/tq?gid={SHEET_GID}&tqx=out:json&headers=1")

WEEK_SECONDS = 7 * 24 * 3600
MONTH_SECONDS = 28 * 24 * 3600
MIN_VOTES = 20  # ignore low-sample noise in "best map" rankings

# Known new moon (UTC) for phase computation.
NEWMOON_REF = datetime(2000, 1, 6, 18, 14, 0, tzinfo=timezone.utc)
SYNODIC = 29.53058867  # days


# ── Helpers ──────────────────────────────────────────────────────────────────
def now_utc():
    return datetime.now(timezone.utc)


def moon_phase_name(dt):
    days = (dt - NEWMOON_REF).total_seconds() / 86400.0
    frac = (days % SYNODIC) / SYNODIC
    candidates = [(0.0, "New Moon"), (0.25, "First Quarter"),
                  (0.5, "Full Moon"), (0.75, "Last Quarter")]
    best = min(candidates, key=lambda c: min(abs(frac - c[0]),
                                              abs(frac - (c[0] + 1))))
    return best[1]


def clean_text(value):
    """Decode HTML entities (Google Sheets escapes quotes) and strip whitespace."""
    if not isinstance(value, str):
        return value
    return html.unescape(value).strip()


def md_cell(value, max_len=48):
    """Make a value safe for a Markdown table cell, then trim to max_len."""
    text = clean_text(str(value))
    if max_len and len(text) > max_len:
        text = text[:max_len]
    return text.replace("|", "\\|")


def parse_snapshot_ts(timestamp):
    """Parse either history timestamp format ('... UTC' or ISO with Z)."""
    if not timestamp:
        return None
    text = str(timestamp).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M UTC"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def find_baseline_snapshot(snaps, target_dt):
    """Return the newest snapshot at or before target_dt, else oldest snapshot."""
    if not snaps:
        return None
    older = []
    for snap in snaps:
        ts = parse_snapshot_ts(snap.get("timestamp"))
        if ts is not None and ts <= target_dt:
            older.append((ts, snap))
    if older:
        return max(older, key=lambda item: item[0])[1]
    return snaps[0]


def http_get(url, timeout=30, retries=2):
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (PursuitMaps-Report/1.0)"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8")
        except Exception:
            time.sleep(1)
    return None


def _parse_rating(value):
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        m = re.match(r"^\s*(\d{1,2}(?:\.\d+)?)\s*/\s*5\s*$", value)
        if m:
            return float(m.group(1))
        try:
            return float(value.strip())
        except ValueError:
            return 0.0
    return 0.0


def _parse_count(value):
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"\s*\d+(?:\.0+)?\s*", value):
        return int(float(value))
    return 0


def fetch_sheet_maps():
    """Fetch all maps from the Sheet via gviz. Returns list of dicts.

    The header row reported in gviz ``table.cols`` labels is authoritative:
    columns are resolved by name through ``sheet_columns.resolve_columns`` and
    each field is read from its own column, including empty ratings and Notes.
    Only if the header row is missing/old do we fall back to parsing cells by
    value shape ("N.N/5" = rating, plain number = count), logging rows with an
    ambiguous single rating so a shifted row is not silently misread.
    """
    raw = http_get(SHEET_API)
    if not raw:
        return None
    try:
        data = json.loads(raw.split("(", 1)[1].rsplit(");", 1)[0])
    except (IndexError, json.JSONDecodeError):
        return None

    table = data.get("table", {})
    rating_re = re.compile(r"^\d{1,2}(\.\d+)?/5$")

    def gc(cells, i):
        if i < len(cells) and cells[i]:
            v = cells[i].get("v")
            if v is None:
                return ""
            if isinstance(v, str):
                return v.strip()
            return v
        return ""

    labels = [c.get("label", "") for c in table.get("cols", [])]
    try:
        colmap = sheet_columns.resolve_columns(labels, strict=True)
    except sheet_columns.ColumnLayoutError:
        colmap = None

    out = []
    weird = []
    for row_number, row in enumerate(table.get("rows", []), start=2):
        cells = row.get("c", [])
        if len(cells) < 6:
            continue

        if colmap is not None:
            uid = gc(cells, colmap["uid"])
            if not uid:
                continue
            yn_rating = _parse_rating(gc(cells, colmap["yn_rating"]))
            yn_votes = _parse_count(gc(cells, colmap["yn_votes"]))
            stars_avg = _parse_rating(gc(cells, colmap["stars_avg"]))
            stars_total = _parse_count(gc(cells, colmap["stars_total"]))
            notes = clean_text(gc(cells, colmap["notes"])) or ""
        else:
            uid = gc(cells, 5)
            if not uid:
                continue
            # ── Value-shape parsing of the vote columns (idx >= 7) ──
            ratings, ints = [], []
            for v in cells[7:]:
                if not v:
                    continue
                sval = v.get("v")
                if sval is None:
                    continue
                if isinstance(sval, str):
                    s = sval.strip()
                    if rating_re.match(s):
                        ratings.append(float(s.split("/")[0]))
                    elif re.fullmatch(r"\d+(\.\d+)?", s):
                        ints.append(int(float(s)))
                elif isinstance(sval, (int, float)):
                    ints.append(int(sval))
            if len(ratings) == 1:
                weird.append((row_number, uid))
            yn_rating = ratings[0] if len(ratings) >= 1 else 0.0
            stars_avg = ratings[1] if len(ratings) >= 2 else 0.0
            yn_votes = ints[0] if len(ints) >= 1 else 0
            stars_total = ints[1] if len(ints) >= 2 else 0
            notes = clean_text(gc(cells, 11)) or ""

        # Date cells come back as Date(2015,2,8,...) -> normalize
        uploaded = gc(cells, colmap["uploaded"] if colmap else 4)
        if isinstance(uploaded, str) and uploaded.startswith("Date("):
            m = re.match(r"Date\((\d+),(\d+),(\d+),(\d+),(\d+),(\d+)\)", uploaded)
            if m:
                y, mo, d, hh, mm, ss = (int(x) for x in m.groups())
                uploaded = f"{y}-{mo+1:02d}-{d:02d} {hh:02d}:{mm:02d}:{ss:02d}"

        idx = colmap or {"name": 1, "author": 2, "env": 3, "maptype": 6}
        out.append({
            "uid": str(uid).strip(),
            "name": clean_text(gc(cells, idx["name"])),
            "author": clean_text(gc(cells, idx["author"])),
            "env": clean_text(gc(cells, idx["env"])),
            "uploaded": uploaded,
            "maptype": clean_text(gc(cells, idx["maptype"])),
            "notes": notes,
            "yn_rating": yn_rating,
            "yn_votes": yn_votes,
            "stars_avg": stars_avg,
            "stars_total": stars_total,
        })

    if weird:
        preview = ", ".join(f"row {rn} ({uid})" for rn, uid in weird[:5])
        print(f"WARNING: {len(weird)} row(s) have exactly one rating cell in a "
              f"headerless sheet; YN Rating may be misread: {preview}",
              file=sys.stderr)
    return out


def load_history():
    if not HISTORY_PATH.exists():
        return []
    with open(HISTORY_PATH, encoding="utf-8") as f:
        data = json.load(f)
    return data.get("snapshots", [])


def append_snapshot(maps):
    """Append current maps to vote_history.json (keeps last 180 snapshots)."""
    history = {"snapshots": []}
    if HISTORY_PATH.exists():
        try:
            with open(HISTORY_PATH, encoding="utf-8") as f:
                history = json.load(f)
        except Exception:
            history = {"snapshots": []}
    snaps = history.get("snapshots", [])
    if snaps:
        last = {m["uid"]: m for m in snaps[-1]["maps"]}

        def unchanged(m):
            prev = last.get(m["uid"])
            if prev is None:
                return False
            return (
                abs((m.get("stars_avg", 0) or 0) - (prev.get("stars_avg", 0) or 0)) < 0.001
                and int(m.get("stars_total", 0) or 0) == int(prev.get("stars_total", 0) or 0)
                and abs((m.get("yn_rating", 0) or 0) - (prev.get("yn_rating", 0) or 0)) < 0.001
                and int(m.get("yn_votes", 0) or 0) == int(prev.get("yn_votes", 0) or 0)
            )

        # skip if identical to last snapshot (avoid flooding history with
        # duplicate runs); a replaced map with the same count still differs
        same = all(unchanged(m) for m in maps)
        if same and len(last) == len(maps):
            return len(snaps)  # unchanged, don't append
    # minimal snapshot to keep file small
    slim = [{
        "uid": m["uid"], "name": m["name"],
        "yn_rating": m.get("yn_rating", 0) or 0,
        "yn_votes": int(m.get("yn_votes", 0) or 0),
        "stars_avg": m.get("stars_avg", 0) or 0,
        "stars_total": int(m.get("stars_total", 0) or 0),
    } for m in maps]
    snaps.append({"timestamp": now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "maps": slim})
    if len(snaps) > 180:
        snaps = snaps[-180:]
    history["snapshots"] = snaps
    DATA_DIR.mkdir(exist_ok=True)
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)
    return len(snaps)


def ascii_bar(value, max_value, width=28, label=""):
    if max_value <= 0:
        filled = 0
    else:
        filled = max(1, int(round(width * value / max_value))) if value > 0 else 0
    bar = "█" * filled + "░" * (width - filled)
    short = str(label)[:24]
    return f"{short:<24s} {bar} {value}"


def fmt_r(v):
    return f"{v:.1f}/5" if v else "—"


def is_due(cadence):
    if not LAST_RUN_PATH.exists():
        return True
    try:
        with open(LAST_RUN_PATH, encoding="utf-8") as f:
            last = json.load(f)["ts"]
        elapsed = (now_utc().timestamp() - last)
    except Exception:
        return True
    limit = WEEK_SECONDS if cadence == "weekly" else MONTH_SECONDS
    return elapsed >= limit


# ── Report builders ──────────────────────────────────────────────────────────
def top_by_stars(maps, n=10):
    ranked = [m for m in maps if (m.get("stars_total", 0) or 0) >= MIN_VOTES]
    ranked.sort(key=lambda x: (-(x.get("stars_avg", 0) or 0),
                                -(x.get("stars_total", 0) or 0)))
    return ranked[:n]


def most_voted(maps, n=10):
    ranked = sorted(maps, key=lambda x: -(x.get("stars_total", 0) or 0))
    return ranked[:n]


def top_by_yn(maps, n=10):
    ranked = [m for m in maps if (m.get("yn_votes", 0) or 0) >= MIN_VOTES]
    ranked.sort(key=lambda x: (-(x.get("yn_rating", 0) or 0),
                                -(x.get("yn_votes", 0) or 0)))
    return ranked[:n]


def most_active(maps, prev_snap, n=10):
    """Maps with the biggest increase in total votes vs previous snapshot.

    This is the best available proxy for 'commonly played right now' —
    we have no raw play logs, but a map people are actively choosing will
    keep gaining votes between snapshots.
    """
    if not prev_snap:
        # fallback: newest maps with the most votes already accumulated
        recent = [m for m in maps if (m.get("stars_total", 0) or 0) >= MIN_VOTES]
        recent.sort(key=lambda x: -(x.get("stars_total", 0) or 0))
        return [(m, 0) for m in recent[:n]], "newest maps with most votes (no history yet)"
    prev = {m["uid"]: m for m in prev_snap}
    movers = []
    for m in maps:
        p = prev.get(m["uid"])
        if not p:
            continue
        d = (int(m.get("stars_total", 0) or 0) - int(p.get("stars_total", 0) or 0))
        d += (int(m.get("yn_votes", 0) or 0) - int(p.get("yn_votes", 0) or 0))
        if d > 0:
            movers.append((m, d))
    movers.sort(key=lambda x: -x[1])
    note = "biggest vote growth since baseline snapshot (proxy for 'actively played/rated')"
    return [(m, d) for m, d in movers[:n]], note


def rating_histogram(maps, key):
    buckets = {i / 2: 0 for i in range(11)}
    for m in maps:
        v = m.get(key, 0) or 0
        if v <= 0:
            continue
        b = round(v * 2) / 2
        b = min(5.0, max(0.0, b))
        buckets[b] += 1
    return buckets


def count_by(maps, key):
    counts = {}
    for m in maps:
        v = m.get(key, "") or "Unknown"
        counts[v] = counts.get(v, 0) + 1
    return counts


def map_type_counts(maps):
    """MapType counts with the TrackMania\\ prefix stripped case-insensitively."""
    merged = {}
    for k, v in count_by(maps, "maptype").items():
        name = re.sub(r"(?i)^trackmania\\", "", str(k)) or "Unknown"
        merged[name] = merged.get(name, 0) + v
    return dict(sorted(merged.items(), key=lambda x: -x[1]))


def trend_movers(snapshots, min_votes=10):
    """Biggest rating changes between first and last snapshot.

    Deltas are only counted for a rating system when both snapshots have a
    rating above zero and the latest snapshot has at least ``min_votes`` votes
    for that system, so first-time ratings and 1-3 vote swings do not dominate.
    """
    if len(snapshots) < 2:
        return [], []
    first = {m["uid"]: m for m in snapshots[0]["maps"]}
    last = {m["uid"]: m for m in snapshots[-1]["maps"]}
    improved, declined = [], []
    for uid, lm in last.items():
        fm = first.get(uid)
        if not fm:
            continue
        st_f = float(fm.get("stars_avg", 0) or 0)
        st_l = float(lm.get("stars_avg", 0) or 0)
        yn_f = float(fm.get("yn_rating", 0) or 0)
        yn_l = float(lm.get("yn_rating", 0) or 0)
        stars_total = int(lm.get("stars_total", 0) or 0)
        yn_votes = int(lm.get("yn_votes", 0) or 0)
        delta = 0.0
        if st_f > 0 and st_l > 0 and stars_total >= min_votes:
            delta += st_l - st_f
        if yn_f > 0 and yn_l > 0 and yn_votes >= min_votes:
            delta += (yn_l - yn_f) * 0.5
        if abs(delta) < 0.1:
            continue
        entry = {
            "name": lm["name"], "delta": delta,
            "prev_st": st_f, "curr_st": st_l,
            "prev_yn": yn_f, "curr_yn": yn_l,
            "stars_total": stars_total, "yn_votes": yn_votes,
        }
        (improved if delta > 0 else declined).append((entry, delta))
    improved.sort(key=lambda x: -x[1])
    declined.sort(key=lambda x: x[1])
    return [e for e, _ in improved], [e for e, _ in declined]


def build_report(cadence, do_snapshot=True):
    dt = now_utc()
    phase = moon_phase_name(dt)
    maps = fetch_sheet_maps()
    if not maps:
        # fall back to curated cache
        if CURATED.exists():
            with open(CURATED, encoding="utf-8") as f:
                maps = json.load(f)
        if not maps:
            print("ERROR: cannot fetch sheet and no cache", file=sys.stderr)
            sys.exit(1)
    snaps = load_history()
    if do_snapshot:
        ns = append_snapshot(maps)
        # include the snapshot just written in this run's analysis
        snaps = load_history()
    else:
        ns = len(snaps)

    total_yn_votes = sum(int(m.get("yn_votes", 0) or 0) for m in maps)
    total_star_votes = sum(int(m.get("stars_total", 0) or 0) for m in maps)
    rated = [m for m in maps if (m.get("stars_avg", 0) or 0) > 0]
    avg_star = (sum(m["stars_avg"] for m in rated) / len(rated)) if rated else 0
    rated_yn = [m for m in maps if (m.get("yn_rating", 0) or 0) > 0]
    avg_yn = (sum(m["yn_rating"] for m in rated_yn) / len(rated_yn)) if rated_yn else 0

    cadence_word = "Weekly" if cadence == "weekly" else "Monthly"
    cadence_desc = "~weekly" if cadence == "weekly" else "~monthly"
    L = []
    L.append(f"# 🌙 {cadence_word} Pursuit Maps Report — {dt.strftime('%Y-%m-%d')}")
    L.append("")
    L.append(f"_Generated {dt.strftime('%Y-%m-%d %H:%M UTC')} · Moon phase: **{phase}** · "
             f"Reports every 4 moon phases ({cadence_desc})_")
    L.append("")

    # ── Summary ──
    L.append("## 📊 Snapshot")
    L.append("")
    L.append(f"- Total maps tracked: **{len(maps)}**")
    L.append(f"- Maps with a 5-Star rating: **{len(rated)}**")
    L.append(f"- Maps with a YES/NO rating: **{len(rated_yn)}**")
    L.append(f"- Total YES/NO votes cast: **{total_yn_votes:,}**")
    L.append(f"- Total 5-Star votes cast: **{total_star_votes:,}**")
    L.append(f"- Average 5-Star rating: **{avg_star:.2f}/5**")
    L.append(f"- Average YES/NO rating: **{avg_yn:.2f}/5**")
    L.append(f"- Vote-history snapshots on file: **{ns}**")
    L.append("")

    # ── Best maps ──
    L.append("## 🏆 Best Maps (by 5-Star, min. " + str(MIN_VOTES) + " votes)")
    L.append("")
    L.append("| # | Map | 5★ Avg | Votes | YN |")
    L.append("|---|-----|--------|-------|----|")
    for i, m in enumerate(top_by_stars(maps), 1):
        L.append(f"| {i} | {md_cell(m['name'], 48)} | {fmt_r(m.get('stars_avg'))} | "
                 f"{int(m.get('stars_total',0) or 0)} | {fmt_r(m.get('yn_rating'))} |")
    L.append("")

    L.append("## 🔥 Most Popular (by 5-Star vote count)")
    L.append("")
    L.append("| # | Map | 5★ Votes | 5★ Avg |")
    L.append("|---|-----|----------|--------|")
    for i, m in enumerate(most_voted(maps), 1):
        L.append(f"| {i} | {md_cell(m['name'], 48)} | {int(m.get('stars_total',0) or 0)} | "
                 f"{fmt_r(m.get('stars_avg'))} |")
    L.append("")

    L.append("## ✅ Community Favourites (by YES/NO, min. " + str(MIN_VOTES) + " votes)")
    L.append("")
    tbyn = top_by_yn(maps)
    if tbyn:
        L.append("| # | Map | YN Rating | YN Votes |")
        L.append("|---|-----|-----------|----------|")
        for i, m in enumerate(tbyn, 1):
            L.append(f"| {i} | {md_cell(m['name'], 48)} | {fmt_r(m.get('yn_rating'))} | "
                     f"{int(m.get('yn_votes',0) or 0)} |")
    else:
        L.append("_No maps have enough YES/NO votes yet._")
    L.append("")

    # ── How maps are being rated / played right now ──
    L.append("## 🎮 How Maps Are Being Rated Right Now")
    L.append("")
    L.append("_We don't have raw play logs, so 'commonly played' is inferred from "
             "vote activity: maps whose vote counts grow fastest between snapshots "
             "are the ones people are actively choosing and rating._")
    L.append("")
    target_days = 7 if cadence == "weekly" else 28
    baseline = find_baseline_snapshot(snaps, dt - timedelta(days=target_days))
    if baseline is not None and len(snaps) == 1:
        baseline = None  # only the current snapshot is on file
    prev_snap = baseline["maps"] if baseline else None
    active, note = most_active(maps, prev_snap)
    if baseline:
        note = f"{note} (baseline: {baseline.get('timestamp', '?')})"
    L.append(f"**{note}**")
    L.append("")
    if active:
        L.append("| # | Map | 5★ Total | YN Votes | Recent vote growth |")
        L.append("|---|-----|----------|----------|--------------------|")
        for i, (m, d) in enumerate(active, 1):
            L.append(f"| {i} | {md_cell(m['name'], 44)} | {int(m.get('stars_total',0) or 0)} | "
                     f"{int(m.get('yn_votes',0) or 0)} | +{d} |")
    else:
        L.append("_No vote growth detected yet between snapshots. This section "
                 "fills in once history accumulates._")
    L.append("")

    # ── Distributions with charts ──
    L.append("## 🌍 Maps by Environment")
    L.append("")
    env_counts = dict(sorted(count_by(maps, "env").items(), key=lambda x: -x[1]))
    mx = max(env_counts.values()) if env_counts else 0
    for k, v in env_counts.items():
        L.append(ascii_bar(v, mx, label=k or "Unknown"))
    L.append("")

    L.append("## 🎯 Maps by Mode (MapType)")
    L.append("")
    mt_counts = map_type_counts(maps)
    mx = max(mt_counts.values()) if mt_counts else 0
    for k, v in mt_counts.items():
        L.append(ascii_bar(v, mx, label=k or "Unknown"))
    L.append("")

    L.append("## 👤 Top Authors (by map count, top 12)")
    L.append("")
    auth_counts = dict(sorted(count_by(maps, "author").items(),
                              key=lambda x: -x[1])[:12])
    mx = max(auth_counts.values()) if auth_counts else 0
    for k, v in auth_counts.items():
        L.append(ascii_bar(v, mx, label=k or "Unknown"))
    L.append("")

    L.append("## ⭐ 5-Star Rating Distribution")
    L.append("")
    hist = rating_histogram(maps, "stars_avg")
    mx = max(hist.values()) if hist else 0
    for k in sorted(hist):
        L.append(ascii_bar(hist[k], mx, label=f"{k:.1f}"))
    L.append("")

    # ── Time trend ──
    L.append("## 📈 How Ratings Changed Over Time")
    L.append("")
    if len(snaps) >= 2:
        L.append(f"_Comparing first snapshot ({snaps[0].get('timestamp','?')}) "
                 f"with latest ({snaps[-1].get('timestamp','?')})._")
        L.append("")
        improved, declined = trend_movers(snaps)
        if improved:
            L.append("**▲ Most improved**")
            L.append("")
            L.append("| # | Map | 5★ before→after | YN before→after | Votes (5★ / YN) |")
            L.append("|---|-----|-----------------|-----------------|-----------------|")
            for i, e in enumerate(improved[:10], 1):
                L.append(f"| {i} | {md_cell(e['name'], 44)} | {fmt_r(e['prev_st'])}→{fmt_r(e['curr_st'])} | "
                         f"{fmt_r(e['prev_yn'])}→{fmt_r(e['curr_yn'])} | "
                         f"{e['stars_total']} / {e['yn_votes']} |")
            L.append("")
        if declined:
            L.append("**▼ Most declined**")
            L.append("")
            L.append("| # | Map | 5★ before→after | YN before→after | Votes (5★ / YN) |")
            L.append("|---|-----|-----------------|-----------------|-----------------|")
            for i, e in enumerate(declined[:10], 1):
                L.append(f"| {i} | {md_cell(e['name'], 44)} | {fmt_r(e['prev_st'])}→{fmt_r(e['curr_st'])} | "
                         f"{fmt_r(e['prev_yn'])}→{fmt_r(e['curr_yn'])} | "
                         f"{e['stars_total']} / {e['yn_votes']} |")
            L.append("")
        if improved or declined:
            L.append("_Only systems rated above 0 in both snapshots with at least 10 votes of that kind are compared._")
            L.append("")
        if not improved and not declined:
            L.append("_No significant rating changes between snapshots yet._")
            L.append("")
    else:
        L.append(f"_Time-series not available yet — only **{ns}** snapshot(s) on file "
                 f"(this run just created one)._")
        L.append("Each periodic run appends a snapshot, so this section populates "
                 "automatically as history builds up (a few weeks of runs).")
        L.append("")

    # ── New maps since last periodic report ──
    L.append("## 🆕 New Since Last Report")
    L.append("")
    current_uids = {m["uid"] for m in maps}
    prev = {}
    if LAST_REPORT_PATH.exists():
        try:
            with open(LAST_REPORT_PATH, encoding="utf-8") as f:
                prev = json.load(f)
        except Exception:
            prev = {}
    prev_uids = set(prev.get("uids", []))
    new_uids = current_uids - prev_uids
    if prev_uids and new_uids:
        L.append(f"**{len(new_uids)}** map(s) added since the last periodic report "
                 f"({prev.get('date', '?')}):")
        L.append("")
        L.append("| # | Map | Author | Env | 5★ Avg |")
        L.append("|---|-----|--------|-----|--------|")
        for i, uid in enumerate(sorted(new_uids), 1):
            m = next((x for x in maps if x["uid"] == uid), None)
            if not m:
                continue
            L.append(f"| {i} | {md_cell(m['name'], 44)} | {md_cell(m.get('author','') or '—', 24)} | "
                     f"{md_cell(m.get('env','') or '—', 24)} | {fmt_r(m.get('stars_avg'))} |")
        L.append("")
    elif not prev_uids:
        L.append("_This is the first periodic report, so all tracked maps form the "
                 "baseline for future 'new maps' comparisons._")
        L.append("")
    else:
        L.append("_No new maps since the previous periodic report._")
        L.append("")

    report = "\n".join(L)

    # Persist state
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    LATEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    dated = REPORTS_DIR / f"{dt.strftime('%Y-%m-%d')}.md"
    dated.write_text(report, encoding="utf-8")
    LATEST_PATH.write_text(report, encoding="utf-8")
    with open(LAST_RUN_PATH, "w", encoding="utf-8") as f:
        json.dump({"ts": dt.timestamp(), "date": dt.strftime("%Y-%m-%d"),
                   "cadence": cadence, "phase": phase}, f, indent=2)
    with open(LAST_REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump({"date": dt.strftime("%Y-%m-%d"), "uids": sorted(current_uids)},
                  f, indent=2)
    return report, dated


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="Pursuit Maps periodic report")
    ap.add_argument("--cadence", choices=["weekly", "monthly"], default="weekly")
    ap.add_argument("--auto", action="store_true",
                    help="Only generate if enough time passed since last run")
    ap.add_argument("--force", action="store_true", help="Ignore due-check")
    ap.add_argument("--no-snapshot", action="store_true",
                    help="Don't append to vote_history.json")
    args = ap.parse_args()

    if args.auto and not args.force and not is_due(args.cadence):
        print("Periodic report not due yet (cadence=%s). Skipping." % args.cadence)
        return 0

    report, path = build_report(args.cadence, do_snapshot=not args.no_snapshot)
    print(f"Report written: {path}")
    print(f"Length: {len(report)} chars, {report.count(chr(10))+1} lines")
    return 0


if __name__ == "__main__":
    sys.exit(main())
