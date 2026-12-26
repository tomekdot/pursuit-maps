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
  * Which maps are rarely played (fewest votes) and deserve more plays
  * Whether new maps were well received or need improvement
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
    python3 periodic_report.py --cadence full-moon
    python3 periodic_report.py --auto          # only generate if due
    python3 periodic_report.py --no-snapshot   # don't append to vote_history
"""

import argparse
import html
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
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
FULL_MOON_HISTORY_PATH = DATA_DIR / "full_moon_history.json"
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
NEW_MIN_VOTES = 5  # votes needed before judging a new map's reception

# Reference epoch for lunar phase computations.
NEWMOON_REF = datetime(2000, 1, 6, 18, 14, 0, tzinfo=timezone.utc)
SYNODIC = 29.53058867  # days


# ── Helpers ──────────────────────────────────────────────────────────────────
def now_utc():
    return datetime.now(timezone.utc)


def _julian_day_to_utc(jde):
    """Convert a Julian Day (TT) to a UTC datetime (deltaT ~= 70 s)."""
    seconds = (jde - 2440587.5) * 86400.0 - 70.0
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)


def _full_moon_k(dt):
    """Meeus cycle number of the full moon nearest to dt."""
    raw_k = (dt - NEWMOON_REF).total_seconds() / 86400.0 / SYNODIC
    return round(raw_k - 0.5) + 0.5


def _full_moon_for_k(k):
    """UTC instant of the Meeus full moon for cycle k."""
    T = k / 1236.85
    jde = (2451550.09765 + 29.530588853 * k + 0.0001337 * T**2
           - 0.000000150 * T**3 + 0.00000000073 * T**4)
    M = math.radians(2.5534 + 29.10535670 * k - 0.0000014 * T**2
                     - 0.00000011 * T**3)
    Mp = math.radians(201.5643 + 385.81693528 * k + 0.0107582 * T**2
                      + 0.00001238 * T**3 - 0.000000058 * T**4)
    F = math.radians(160.7108 + 390.67050284 * k - 0.0016118 * T**2
                     - 0.00000227 * T**3 + 0.000000011 * T**4)
    Om = math.radians(124.7746 - 1.56375580 * k + 0.0020672 * T**2
                      + 0.00000215 * T**3)
    E = 1.0 - 0.002516 * T - 0.0000074 * T**2
    corr = (
        -0.40614 * math.sin(Mp)
        + 0.17302 * E * math.sin(M)
        + 0.01614 * math.sin(2 * Mp)
        + 0.01043 * math.sin(2 * F)
        + 0.00734 * E * math.sin(Mp - M)
        - 0.00515 * E * math.sin(Mp + M)
        + 0.00209 * E**2 * math.sin(2 * M)
        - 0.00111 * math.sin(Mp - 2 * F)
        - 0.00057 * math.sin(Mp + 2 * F)
        + 0.00056 * E * math.sin(2 * Mp + M)
        - 0.00042 * math.sin(3 * Mp)
        + 0.00042 * E * math.sin(M + 2 * F)
        + 0.00038 * E * math.sin(M - 2 * F)
        - 0.00024 * E * math.sin(2 * Mp - M)
        - 0.00017 * math.sin(Om)
        - 0.00007 * math.sin(Mp + 2 * M)
        + 0.00004 * math.sin(2 * Mp - 2 * F)
        + 0.00004 * math.sin(3 * M)
        + 0.00003 * math.sin(Mp + M - 2 * F)
        + 0.00003 * math.sin(2 * Mp + 2 * F)
        - 0.00003 * math.sin(Mp + M + 2 * F)
        + 0.00003 * math.sin(Mp - M + 2 * F)
        - 0.00002 * math.sin(Mp - M - 2 * F)
        - 0.00002 * math.sin(3 * Mp + M)
        + 0.00002 * math.sin(4 * Mp)
    )
    return _julian_day_to_utc(jde + corr)


def full_moon_datetime(year, month, day=15):
    """UTC instant of the full moon nearest to the given UTC date.

    Uses the Meeus mean full-moon phase plus the main periodic corrections,
    so the full moon lands on the right UTC date (e.g. 2026-12-24).
    """
    approx = datetime(year, month, day, tzinfo=timezone.utc)
    return _full_moon_for_k(_full_moon_k(approx))


def last_full_moon(dt=None):
    """UTC instant of the most recent full moon at or before dt."""
    dt = (dt or now_utc()).astimezone(timezone.utc)
    k = _full_moon_k(dt)
    fm = _full_moon_for_k(k)
    if fm > dt:
        fm = _full_moon_for_k(k - 1)
    return fm


def is_full_moon_day(dt=None):
    """True when dt's UTC date contains the astronomical full moon instant."""
    dt = (dt or now_utc()).astimezone(timezone.utc)
    dates = set()
    for delta in (-1, 0, 1):
        day = dt + timedelta(days=delta)
        dates.add(full_moon_datetime(day.year, day.month, day.day).date())
    return dt.date() in dates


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


def append_full_moon_snapshot(maps):
    """Append a full-moon snapshot to an untruncated history file."""
    history = {"snapshots": []}
    if FULL_MOON_HISTORY_PATH.exists():
        try:
            with open(FULL_MOON_HISTORY_PATH, encoding="utf-8") as f:
                history = json.load(f)
        except Exception:
            history = {"snapshots": []}
    snaps = history.get("snapshots", [])
    slim = [{
        "uid": m["uid"], "name": m["name"],
        "yn_rating": m.get("yn_rating", 0) or 0,
        "yn_votes": int(m.get("yn_votes", 0) or 0),
        "stars_avg": m.get("stars_avg", 0) or 0,
        "stars_total": int(m.get("stars_total", 0) or 0),
    } for m in maps]
    if snaps and snaps[-1].get("maps") == slim:
        return len(snaps)
    snaps.append({"timestamp": now_utc().strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "maps": slim})
    history["snapshots"] = snaps
    DATA_DIR.mkdir(exist_ok=True)
    with open(FULL_MOON_HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)
    return len(snaps)


def share_pct(value, total):
    if not total:
        return "0%"
    pct = 100.0 * value / total
    if pct >= 10:
        return f"{int(pct + 0.5)}%"
    return f"{pct:.1f}%"


def fmt_r(v):
    return f"{v:.1f}/5" if v else "—"


def is_due(cadence):
    now = now_utc()
    if cadence == "full-moon":
        fm = last_full_moon(now)
        # Allow a ~72 h window so a delayed CI run (1-2 days late) still publishes.
        if now - fm > timedelta(hours=72):
            return False
        full_moon_date = fm.strftime("%Y-%m-%d")
        if LAST_RUN_PATH.exists():
            try:
                with open(LAST_RUN_PATH, encoding="utf-8") as f:
                    last = json.load(f)
                last_fm = last.get("full_moon_date")
                if (last.get("cadence") == "full-moon"
                        and (last_fm == full_moon_date
                             or (not last_fm and last.get("date") == full_moon_date))):
                    return False
            except Exception:
                pass
        return True
    if not LAST_RUN_PATH.exists():
        return True
    try:
        with open(LAST_RUN_PATH, encoding="utf-8") as f:
            last = json.load(f)["ts"]
        elapsed = (now.timestamp() - last)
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


def star_votes(m):
    return int(m.get("stars_total", 0) or 0)


def total_votes(m):
    """5-Star vote count (Y/N is never mixed into activity statistics)."""
    return star_votes(m)


def map_vote_status(m):
    """Classify how a map was received from its 5-Star rating votes only."""
    votes = star_votes(m)
    avg = float(m.get("stars_avg", 0) or 0)
    if votes == 0 or avg <= 0:
        return "No votes yet"
    if votes < NEW_MIN_VOTES:
        return "Too few votes"
    if avg < 3.0:
        return "Needs improvement"
    if avg >= 3.5:
        return "Well received" if votes >= MIN_VOTES else "Good, needs plays"
    return "Mixed"


def least_played(maps, n=10):
    """Maps with the fewest total votes (proxy for rarely played/clicked).

    Ties prefer the better-rated map, then name, so hidden gems surface.
    """
    ranked = sorted(maps, key=lambda m: (
        total_votes(m),
        -(m.get("stars_avg", 0) or 0),
        (m.get("name") or "").casefold(),
    ))
    return ranked[:n]


def vote_change(m, prev_m):
    """5-Star vote growth and 5-Star rating direction vs a baseline row.

    Returns ``(new_star_votes, star_delta, trend)``.  ``prev_m=None`` means
    the map is new.  Trend is ``up``, ``down``, ``flat``, ``new_rating``
    or ``no_rating``.
    """
    cur_votes = star_votes(m)
    cur_avg = float(m.get("stars_avg", 0) or 0)
    if prev_m is None:
        return cur_votes, 0.0, "new"
    prev_votes = int(prev_m.get("stars_total", 0) or 0)
    prev_avg = float(prev_m.get("stars_avg", 0) or 0)
    new_votes = cur_votes - prev_votes
    if cur_avg > 0 and prev_avg > 0:
        delta = cur_avg - prev_avg
        if delta >= 0.05:
            trend = "up"
        elif delta <= -0.05:
            trend = "down"
        else:
            trend = "flat"
    elif cur_avg > 0:
        delta = 0.0
        trend = "new_rating"
    else:
        delta = 0.0
        trend = "no_rating"
    return new_votes, delta, trend


def change_columns(m, prev_by_uid):
    """Format (New 5★, 5★ Trend) cells using 5-Star votes only."""
    if not prev_by_uid:
        return "—", "—"
    prev_m = prev_by_uid.get(m["uid"])
    if prev_m is None:
        return f"+{star_votes(m)}", "new"
    new_votes, delta, trend = vote_change(m, prev_m)
    if trend == "up":
        label = f"▲ {delta:+.2f}"
    elif trend == "down":
        label = f"▼ {delta:+.2f}"
    elif trend == "flat":
        label = f"→ {delta:+.2f}"
    elif trend == "new_rating":
        label = "new rating"
    else:
        label = "—"
    return f"{new_votes:+d}", label


def data_warnings(maps, prev_by_uid=None):
    """Rows whose stored 5-Star data looks inconsistent or dropped."""
    warnings = []
    prev_by_uid = prev_by_uid or {}
    for m in maps:
        issues = []
        avg = float(m.get("stars_avg", 0) or 0)
        votes = star_votes(m)
        if avg > 0 and votes == 0:
            issues.append(f"5★ rating {fmt_r(avg)} but 5★ vote count is 0")
        prev_m = prev_by_uid.get(m["uid"])
        if prev_m is not None:
            dropped = votes - int(prev_m.get("stars_total", 0) or 0)
            if dropped < 0:
                issues.append(f"5★ votes dropped by {-dropped} vs baseline")
        if issues:
            warnings.append([m.get("name") or "", "; ".join(issues)])
    return warnings


def uploaded_date(m):
    text = (m.get("uploaded") or "").strip()
    return text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", text) else ""


def map_attention(maps, prev_by_uid, now=None, limit=12):
    """Maps that need attention, classified with 5-Star data only.

    Reasons: low rating, falling rating, old and ignored / fresh / low votes,
    and hidden gems. Returns ``(rows, total_count)``.
    """
    now = (now or now_utc()).astimezone(timezone.utc)
    reason_order = ["Low rating", "Rating falling", "Old and ignored",
                    "Fresh - collecting votes", "Low votes", "Hidden gem"]
    entries = []
    for m in maps:
        votes = star_votes(m)
        avg = float(m.get("stars_avg", 0) or 0)
        prev_m = prev_by_uid.get(m["uid"]) if prev_by_uid else None
        if not prev_by_uid or prev_m is None:
            new_votes, delta, trend = votes, 0.0, "new"
        else:
            new_votes, delta, trend = vote_change(m, prev_m)
        uploaded = uploaded_date(m)
        age_days = None
        if uploaded:
            try:
                up_dt = datetime.strptime(uploaded, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                age_days = (now.date() - up_dt.date()).days
            except ValueError:
                age_days = None
        reasons = []
        if votes >= NEW_MIN_VOTES and avg > 0 and avg < 3.0:
            reasons.append("Low rating")
        if (prev_m is not None and votes >= NEW_MIN_VOTES
                and trend == "down" and delta <= -0.20):
            reasons.append("Rating falling")
        if votes < NEW_MIN_VOTES:
            if age_days is not None and age_days <= 30:
                reasons.append("Fresh - collecting votes")
            elif prev_m is not None and new_votes <= 0:
                reasons.append("Old and ignored")
            else:
                reasons.append("Low votes")
        if (NEW_MIN_VOTES <= votes < MIN_VOTES and avg >= 3.8
                and "Low rating" not in reasons and "Rating falling" not in reasons):
            reasons.append("Hidden gem")
        if not reasons:
            continue
        priority = min(reason_order.index(r) for r in reasons)
        if not prev_by_uid:
            new_cell, delta_cell = "—", "—"
        elif prev_m is None:
            new_cell, delta_cell = f"+{votes}", "new"
        elif trend in ("up", "down", "flat"):
            new_cell, delta_cell = f"{new_votes:+d}", f"{delta:+.2f}"
        elif trend == "new_rating":
            new_cell, delta_cell = f"{new_votes:+d}", "new rating"
        else:
            new_cell, delta_cell = f"{new_votes:+d}", "—"
        entries.append({
            "priority": priority,
            "votes": votes,
            "avg": avg,
            "reasons": reasons,
            "name": m.get("name") or "",
            "author": m.get("author", "") or "Unknown",
            "row": [
                m["name"], m.get("author", "") or "—", m.get("env", "") or "—",
                str(votes), new_cell, fmt_r(avg), delta_cell, uploaded or "—",
                "; ".join(reasons), m.get("notes", "") or "",
            ],
        })
    entries.sort(key=lambda e: (
        e["priority"],
        e["votes"] if e["priority"] < 4 else -e["avg"],
        e["name"].casefold(),
    ))
    total = len(entries)
    picked = []
    per_group = {}
    for entry in entries:
        group = entry["priority"]
        per_group[group] = per_group.get(group, 0) + 1
        if per_group[group] <= limit:
            picked.append(entry)
    rows = [[str(i), *e["row"]] for i, e in enumerate(picked, 1)]
    author_stats = {}
    low_reasons = ("Low rating", "Rating falling")
    for entry in entries:
        stat = author_stats.setdefault(entry["author"], {
            "count": 0, "low": 0, "other": 0, "sum": 0.0, "rated": 0})
        stat["count"] += 1
        if any(r in low_reasons for r in entry["reasons"]):
            stat["low"] += 1
        else:
            stat["other"] += 1
        if entry["avg"] > 0:
            stat["sum"] += entry["avg"]
            stat["rated"] += 1
    authors = []
    for name, stat in author_stats.items():
        avg_text = (fmt_r(stat["sum"] / stat["rated"])
                    if stat["rated"] else "—")
        authors.append((name, stat["count"], stat["low"], stat["other"], avg_text))
    authors.sort(key=lambda item: (-item[2], -item[3], -item[1],
                                   -(float(item[4].split("/")[0])
                                     if item[4] != "—" else 0),
                                   item[0].casefold()))
    return rows, total, [[n, str(c), str(low), str(other), a]
                         for n, c, low, other, a in authors]


def most_active(maps, prev_snap, n=10):
    """Maps with the biggest 5-Star vote growth vs the baseline snapshot."""
    if not prev_snap:
        recent = [m for m in maps if star_votes(m) >= MIN_VOTES]
        recent.sort(key=lambda x: -star_votes(x))
        return [(m, 0) for m in recent[:n]], "maps with most 5★ votes (no history yet)"
    prev = {m["uid"]: m for m in prev_snap}
    movers = []
    for m in maps:
        p = prev.get(m["uid"])
        if not p:
            continue
        d = star_votes(m) - int(p.get("stars_total", 0) or 0)
        if d > 0:
            movers.append((m, d))
    movers.sort(key=lambda x: -x[1])
    note = "biggest 5★ vote growth since baseline snapshot (proxy for 'actively played/rated')"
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
    """Biggest 5-Star average changes between first and last snapshot.

    Only maps with a 5-Star rating in both snapshots and at least
    ``min_votes`` 5-Star votes in the latest snapshot are compared.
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
        stars_f = int(fm.get("stars_total", 0) or 0)
        stars_l = int(lm.get("stars_total", 0) or 0)
        if st_f <= 0 or st_l <= 0 or stars_l < min_votes:
            continue
        delta = st_l - st_f
        if abs(delta) < 0.05:
            continue
        entry = {
            "name": lm["name"], "delta": delta,
            "prev_st": st_f, "curr_st": st_l,
            "stars_total": stars_l, "new_votes": stars_l - stars_f,
        }
        (improved if delta > 0 else declined).append((entry, delta))
    improved.sort(key=lambda x: -x[1])
    declined.sort(key=lambda x: x[1])
    return [e for e, _ in improved], [e for e, _ in declined]


# ── Report model & renderers ────────────────────────────────────────────────

ICON_PATHS = {
    "moon": '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
    "alert": '<path d="M12 9v4"/><path d="M12 17h.01"/><path d="M10.3 3.9 2.4 17a2 2 0 0 0 1.7 3h15.8a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/>',
    "chart": '<path d="M3 3v18h18"/><rect x="7" y="12" width="3" height="6" rx="1"/><rect x="12" y="8" width="3" height="10" rx="1"/><rect x="17" y="5" width="3" height="13" rx="1"/>',
    "trophy": '<path d="M8 21h8"/><path d="M12 17v4"/><path d="M7 4h10v5a5 5 0 0 1-10 0V4Z"/><path d="M7 6H4a2 2 0 0 0 0 4h3"/><path d="M17 6h3a2 2 0 0 1 0 4h-3"/>',
    "flame": '<path d="M12 2c1 4 5 5 5 10a5 5 0 0 1-10 0c0-2 1-4 2-5 0 2 1 3 2 3-1-3 0-6 1-8Z"/>',
    "check": '<circle cx="12" cy="12" r="9"/><path d="m8.5 12.5 2.5 2.5 4.5-5"/>',
    "activity": '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
    "globe": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a15 15 0 0 1 0 18a15 15 0 0 1 0-18Z"/>',
    "target": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
    "users": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    "star": '<path d="m12 2.5 2.9 6 6.6.9-4.8 4.6 1.2 6.5L12 17.4 6.1 20.5l1.2-6.5L2.5 9.4l6.6-.9Z"/>',
    "trending": '<path d="m3 17 6-6 4 4 8-8"/><path d="M14 7h7v7"/>',
    "sparkles": '<path d="m12 3 1.8 4.7L18.5 9.5l-4.7 1.8L12 16l-1.8-4.7L5.5 9.5l4.7-1.8Z"/><path d="m19 15 .9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9Z"/>',
    "gem": '<path d="M6 3h12l3 6-9 12L3 9Z"/><path d="M3 9h18"/><path d="m9 3-3 6 6 12 6-12-3-6"/>',
    "printer": '<path d="M6 9V3h12v6"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8" rx="1"/>',
}


def svg_icon(name, size=18):
    body = ICON_PATHS.get(name, "")
    return (
        f'<svg class="icon" width="{size}" height="{size}" viewBox="0 0 24 24" '
        'fill="none" stroke="currentColor" stroke-width="1.8" '
        f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{body}</svg>'
    )


def esc(value):
    return html.escape(clean_text(str(value)), quote=True)


def plain_md(value):
    """Strip simple markdown emphasis for HTML text nodes."""
    return str(value).replace("**", "").strip().strip("_")


def md_distribution(title, header, items):
    total = sum(v for _, v in items)
    L = [f"## {title}", "", f"| {header} | Maps | Share |", "|---|---:|---:|"]
    for label, count in items:
        L.append(f"| {md_cell(label or 'Unknown', 40)} | {count} | {share_pct(count, total)} |")
    L.append("")
    return L


def build_model(cadence, do_snapshot=True):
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
        append_snapshot(maps)
        if cadence == "full-moon":
            append_full_moon_snapshot(maps)
        # include the snapshot just written in this run's analysis
        snaps = load_history()
    ns = len(snaps)

    total_yn_votes = sum(int(m.get("yn_votes", 0) or 0) for m in maps)
    total_star_votes = sum(int(m.get("stars_total", 0) or 0) for m in maps)
    rated = [m for m in maps if (m.get("stars_avg", 0) or 0) > 0]
    avg_star = (sum(m["stars_avg"] for m in rated) / len(rated)) if rated else 0
    rated_yn = [m for m in maps if (m.get("yn_rating", 0) or 0) > 0]
    avg_yn = (sum(m["yn_rating"] for m in rated_yn) / len(rated_yn)) if rated_yn else 0

    if cadence == "full-moon":
        cadence_word, cadence_desc = "Full Moon", "every full moon"
    elif cadence == "monthly":
        cadence_word, cadence_desc = "Monthly", "~monthly"
    else:
        cadence_word, cadence_desc = "Weekly", "~weekly"
    date_str = dt.strftime("%Y-%m-%d")
    generated = dt.strftime("%Y-%m-%d %H:%M UTC")
    full_moon_date = last_full_moon(dt).strftime("%Y-%m-%d")

    model = {
        "cadence": cadence,
        "cadence_word": cadence_word,
        "cadence_desc": cadence_desc,
        "date": date_str,
        "generated": generated,
        "full_moon_date": full_moon_date,
        "phase": phase,
        "yn_info": [
            ("Maps with a YES/NO rating", f"{len(rated_yn)}"),
            ("Total YES/NO votes cast", f"{total_yn_votes:,}"),
            ("Average YES/NO rating", f"{avg_yn:.2f}/5"),
        ],
    }

    # Best / popular / favourites rankings
    model["best"] = [
        [str(i), m["name"], fmt_r(m.get("stars_avg")),
         str(int(m.get("stars_total", 0) or 0)), fmt_r(m.get("yn_rating"))]
        for i, m in enumerate(top_by_stars(maps), 1)
    ]
    model["popular"] = [
        [str(i), m["name"], str(int(m.get("stars_total", 0) or 0)), fmt_r(m.get("stars_avg"))]
        for i, m in enumerate(most_voted(maps), 1)
    ]
    model["favourites"] = [
        [str(i), m["name"], fmt_r(m.get("yn_rating")), str(int(m.get("yn_votes", 0) or 0))]
        for i, m in enumerate(top_by_yn(maps), 1)
    ]
    # Baseline snapshot for recent vote/rating movement.
    target_days = 30 if cadence == "full-moon" else (7 if cadence == "weekly" else 28)
    baseline = find_baseline_snapshot(snaps, dt - timedelta(days=target_days))
    if baseline is not None and len(snaps) == 1:
        baseline = None  # only the current snapshot is on file
    prev_snap = baseline["maps"] if baseline else None
    prev_by_uid = {m["uid"]: m for m in prev_snap} if prev_snap else {}
    model["change_baseline"] = baseline.get("timestamp", "?") if baseline else None

    attention_rows, attention_total, attention_authors = map_attention(
        maps, prev_by_uid, dt, limit=12)
    model["attention"] = attention_rows
    model["attention_total"] = attention_total
    model["attention_authors"] = attention_authors[:10]
    model["kpis"] = [
        ("Total maps tracked", f"{len(maps)}"),
        ("Maps with a 5-Star rating", f"{len(rated)}"),
        ("Total 5-Star votes cast", f"{total_star_votes:,}"),
        ("Average 5-Star rating", f"{avg_star:.2f}/5"),
        ("Maps needing attention", f"{attention_total}"),
        ("Vote-history snapshots", f"{ns}"),
    ]
    model["data_warnings"] = data_warnings(maps, prev_by_uid)

    model["least_played"] = [
        [str(i), m["name"], m.get("author", "") or "—", m.get("env", "") or "—",
         uploaded_date(m) or "—", str(star_votes(m)),
         *change_columns(m, prev_by_uid),
         fmt_r(m.get("stars_avg")), map_vote_status(m), m.get("notes", "") or ""]
        for i, m in enumerate(least_played(maps), 1)
    ]

    # How maps are being rated right now
    active, note = most_active(maps, prev_snap)
    if baseline:
        note = f"{note} (baseline: {baseline.get('timestamp', '?')})"
    model["active_note"] = note
    model["active"] = [
        [str(i), m["name"], str(star_votes(m)),
         fmt_r(m.get("stars_avg")), f"+{d}"]
        for i, (m, d) in enumerate(active, 1)
    ]

    # Distributions
    model["env_items"] = sorted(count_by(maps, "env").items(), key=lambda x: -x[1])
    model["mode_items"] = list(map_type_counts(maps).items())
    model["author_items"] = sorted(count_by(maps, "author").items(),
                                   key=lambda x: -x[1])[:12]
    hist = rating_histogram(maps, "stars_avg")
    model["hist_items"] = [(f"{k:.1f}", hist[k]) for k in sorted(hist)]

    # Time trend
    if len(snaps) >= 2:
        trend_base = baseline or snaps[0]
        trend_latest = snaps[-1]
        improved, declined = trend_movers([trend_base, trend_latest])
        model["trend"] = {
            "has": True,
            "range": (f"Comparing baseline snapshot ({trend_base.get('timestamp', '?')}) "
                      f"with latest ({trend_latest.get('timestamp', '?')})."),
            "improved": [
                [str(i), e["name"], f"{fmt_r(e['prev_st'])}→{fmt_r(e['curr_st'])}",
                 f"{e['delta']:+.2f}", f"{e['stars_total']} ({e['new_votes']:+d})"]
                for i, e in enumerate(improved[:10], 1)
            ],
            "declined": [
                [str(i), e["name"], f"{fmt_r(e['prev_st'])}→{fmt_r(e['curr_st'])}",
                 f"{e['delta']:+.2f}", f"{e['stars_total']} ({e['new_votes']:+d})"]
                for i, e in enumerate(declined[:10], 1)
            ],
            "note": "_Only maps with a 5-Star rating in both snapshots and at least 10 5-Star votes are compared._",
        }
        if not improved and not declined:
            model["trend"]["empty"] = "_No significant rating changes between snapshots yet._"
    else:
        model["trend"] = {
            "has": False,
            "note": (f"_Time-series not available yet — only **{ns}** snapshot(s) on file "
                     f"(this run just created one)._"),
            "extra": ("Each periodic run appends a snapshot, so this section populates "
                      "automatically as history builds up (a few weeks of runs)."),
        }

    # New maps since last periodic report. Keep the baseline stable across
    # same-day reruns so the list is not lost when the report runs twice.
    current_uids = {m["uid"] for m in maps}
    prev = {}
    if LAST_REPORT_PATH.exists():
        try:
            with open(LAST_REPORT_PATH, encoding="utf-8") as f:
                prev = json.load(f)
        except Exception:
            prev = {}
    if prev.get("date") == date_str and prev.get("baseline_date") is not None:
        baseline_date = prev.get("baseline_date")
        prev_uids = set(prev.get("baseline_uids", []))
    else:
        baseline_date = prev.get("date")
        prev_uids = set(prev.get("uids", []))
    new_uids = current_uids - prev_uids
    new_section = {"mode": "empty"}
    if prev_uids and new_uids:
        status_order = {
            "Needs improvement": 0, "No votes yet": 1, "Too few votes": 2,
            "Mixed": 3, "Good, needs plays": 4, "Well received": 5,
        }
        fresh = [m for m in maps if m["uid"] in new_uids]
        fresh.sort(key=lambda m: (status_order.get(map_vote_status(m), 9),
                                  (m.get("name") or "").casefold()))
        rows = []
        counts = {}
        for i, m in enumerate(fresh, 1):
            status = map_vote_status(m)
            counts[status] = counts.get(status, 0) + 1
            uploaded = (m.get("uploaded") or "")[:10]
            rows.append([
                str(i), m["name"], m.get("author", "") or "—",
                m.get("env", "") or "—", uploaded or "—",
                str(star_votes(m)),
                *change_columns(m, prev_by_uid),
                fmt_r(m.get("stars_avg")), status,
            ])
        summary = " · ".join(
            f"{counts[k]} {k.lower()}"
            for k in sorted(counts, key=lambda k: status_order.get(k, 9))
        )
        new_section = {
            "mode": "rows",
            "intro": (f"**{len(new_uids)}** map(s) added since the last periodic report "
                      f"({baseline_date or '?'}): {summary}."),
            "rows": rows,
        }
    elif not prev_uids:
        new_section = {
            "mode": "empty",
            "text": ("_This is the first periodic report, so all tracked maps form the "
                     "baseline for future 'new maps' comparisons._"),
        }
    else:
        new_section = {
            "mode": "empty",
            "text": "_No new maps since the previous periodic report._",
        }
    model["new_maps"] = new_section
    model["uids"] = sorted(current_uids)
    model["baseline_date"] = baseline_date
    model["baseline_uids"] = sorted(prev_uids)
    return model


def render_markdown(m):
    L = []
    L.append(f"# 🌙 {m['cadence_word']} Pursuit Maps Report — {m['date']}")
    L.append("")
    L.append(f"_Generated {m['generated']} · Full moon date: {m['full_moon_date']} · "
             f"Moon phase: **{m['phase']}** · Reports every 4 moon phases ({m['cadence_desc']})_")
    L.append("")

    L.append("## 📊 Snapshot")
    L.append("")
    for label, value in m["kpis"]:
        L.append(f"- {label}: **{value}**")
    L.append("")

    warnings = m.get("data_warnings") or []
    if warnings:
        L.append("## ⚠️ Data Warnings")
        L.append("")
        L.append("_Check the sheet cells for these maps; the report shows the stored values._")
        L.append("")
        for name, issue in warnings:
            L.append(f"- **{md_cell(name, 120)}**: {issue}.")
        L.append("")

    L.append("## 🛠️ Maps That Need Attention")
    L.append("")
    L.append("_Only 5-Star ratings are used. Reasons: low rating (< 3.0 with ≥ 5 votes), "
             "falling rating (Δ ≤ -0.20 with ≥ 5 votes), few votes (0–4), and hidden gems "
             "(≥ 3.8 with 5–19 votes)._")
    if m["attention_total"] > len(m["attention"]):
        L.append(f"_Showing {len(m['attention'])} of {m['attention_total']} maps needing attention "
                 "(up to 12 per reason)._" )
    L.append("")
    if m["attention"]:
        show_notes = any((row[10] or "").strip() for row in m["attention"])
        if show_notes:
            L.append("| # | Map | Author | Env | 5★ Votes | New 5★ | 5★ Avg | Δ 5★ | Uploaded | Reason | Notes / Feedback |")
            L.append("|---|-----|--------|-----|----------|--------|--------|------|----------|--------|------------------|")
        else:
            L.append("| # | Map | Author | Env | 5★ Votes | New 5★ | 5★ Avg | Δ 5★ | Uploaded | Reason |")
            L.append("|---|-----|--------|-----|----------|--------|--------|------|----------|--------|")
        for row in m["attention"]:
            rank, name, author, env, votes, new_v, avg, delta, uploaded, reason, notes = row
            base = (f"| {rank} | {md_cell(name, 80)} | {md_cell(author, 24)} | "
                    f"{md_cell(env, 14)} | {votes} | {new_v} | {avg} | {delta} | {uploaded} | "
                    f"{md_cell(reason, 48)} |")
            if show_notes:
                base += f" {md_cell(notes, 80)} |"
            L.append(base)
        if m.get("attention_authors"):
            L.append("")
            L.append("**Creators / Authors with maps needing attention**")
            L.append("")
            L.append("| # | Author | Low / falling | Few votes / fresh / gems | Avg 5★ in section |")
            L.append("|---|--------|---------------|--------------------------|-------------------|")
            for i, (author, count, low, other, avg) in enumerate(m["attention_authors"], 1):
                L.append(f"| {i} | {md_cell(author, 28)} | {low} | {other} | {avg} |")
    else:
        L.append("_No maps need attention right now._")
    L.append("")

    L.append("## 🏆 Best Maps (by 5-Star, min. " + str(MIN_VOTES) + " votes)")
    L.append("")
    L.append("| # | Map | 5★ Avg | Votes |")
    L.append("|---|-----|--------|-------|")
    for rank, name, avg, votes, _yn in m["best"]:
        L.append(f"| {rank} | {md_cell(name, 80)} | {avg} | {votes} |")
    L.append("")

    L.append("## 🔥 Most Popular (by 5-Star vote count)")
    L.append("")
    L.append("| # | Map | 5★ Votes | 5★ Avg |")
    L.append("|---|-----|----------|--------|")
    for rank, name, votes, avg in m["popular"]:
        L.append(f"| {rank} | {md_cell(name, 80)} | {votes} | {avg} |")
    L.append("")

    L.append("## 💎 Rarely Played Maps (fewest votes)")
    L.append("")
    L.append("_We don't have raw play logs, so vote counts are a proxy for how often "
             "a map gets played and clicked. These maps need more plays and votes — "
             "try them and rate them._")
    L.append("")
    if m.get("change_baseline"):
        L.append(f"_Vote movement compared with baseline snapshot "
                 f"({m['change_baseline']})._")
        L.append("")
    show_notes = any((row[10] or "").strip() for row in m["least_played"])
    if show_notes:
        L.append("| # | Map | Author | Env | Uploaded | 5★ Votes | New 5★ | 5★ Trend | 5★ Avg | Status | Notes |")
        L.append("|---|-----|--------|-----|----------|----------|--------|----------|--------|--------|-------|")
    else:
        L.append("| # | Map | Author | Env | Uploaded | 5★ Votes | New 5★ | 5★ Trend | 5★ Avg | Status |")
        L.append("|---|-----|--------|-----|----------|----------|--------|----------|--------|--------|")
    for rank, name, author, env, uploaded, votes, new_votes, trend, avg, status, notes in m["least_played"]:
        base = (f"| {rank} | {md_cell(name, 80)} | {md_cell(author, 24)} | "
                f"{md_cell(env, 14)} | {uploaded} | {votes} | {new_votes} | {trend} | {avg} | "
                f"{status} |")
        if show_notes:
            base += f" {md_cell(notes, 80)} |"
        L.append(base)
    L.append("")

    L.append("## 🎮 How Maps Are Being Rated Right Now")
    L.append("")
    L.append("_We don't have raw play logs, so 'commonly played' is inferred from "
             "5-Star vote activity: maps whose 5-Star vote counts grow fastest between "
             "snapshots are the ones people are actively choosing and rating._")
    L.append("")
    L.append(f"**{m['active_note']}**")
    L.append("")
    if m["active"]:
        L.append("| # | Map | 5★ Votes | 5★ Avg | New 5★ |")
        L.append("|---|-----|----------|--------|--------|")
        for rank, name, votes, avg, growth in m["active"]:
            L.append(f"| {rank} | {md_cell(name, 80)} | {votes} | {avg} | {growth} |")
    else:
        L.append("_No vote growth detected yet between snapshots. This section "
                 "fills in once history accumulates._")
    L.append("")

    L.extend(md_distribution("🌍 Maps by Environment", "Environment", m["env_items"]))
    L.extend(md_distribution("🎯 Maps by Mode (MapType)", "Mode", m["mode_items"]))
    L.extend(md_distribution("👤 Top Authors (by map count, top 12)", "Author", m["author_items"]))
    L.extend(md_distribution("⭐ 5-Star Rating Distribution", "5★ Rating", m["hist_items"]))

    L.append("## 📈 How Ratings Changed Over Time")
    L.append("")
    tr = m["trend"]
    if tr["has"]:
        L.append(f"_{tr['range']}_")
        L.append("")
        for heading, rows in (("**▲ Most improved**", tr["improved"]),
                              ("**▼ Most declined**", tr["declined"])):
            if not rows:
                continue
            L.append(heading)
            L.append("")
            L.append("| # | Map | 5★ before→after | Δ 5★ | 5★ Votes (new) |")
            L.append("|---|-----|-----------------|------|-----------------|")
            for rank, name, st, delta, votes in rows:
                L.append(f"| {rank} | {md_cell(name, 80)} | {st} | {delta} | {votes} |")
            L.append("")
        if tr.get("empty"):
            L.append(tr["empty"])
            L.append("")
        else:
            L.append(tr["note"])
            L.append("")
    else:
        L.append(tr["note"])
        L.append(tr["extra"])
        L.append("")

    L.append("## 🆕 New Since Last Report")
    L.append("")
    nm = m["new_maps"]
    if nm["mode"] == "rows":
        L.append(nm["intro"])
        L.append("")
        L.append("| # | Map | Author | Env | Uploaded | 5★ Votes | New 5★ | 5★ Trend | 5★ Avg | Status |")
        L.append("|---|-----|--------|-----|----------|----------|--------|----------|--------|--------|")
        for rank, name, author, env, uploaded, votes, new_votes, trend, avg, status in nm["rows"]:
            L.append(f"| {rank} | {md_cell(name, 80)} | {md_cell(author, 24)} | "
                     f"{md_cell(env, 14)} | {uploaded} | {votes} | {new_votes} | {trend} | {avg} | {status} |")
        L.append("")
    else:
        L.append(nm["text"])
        L.append("")

    L.append("## ✅ YES/NO Ratings (informational)")
    L.append("")
    for label, value in m["yn_info"]:
        L.append(f"- {label}: **{value}**")
    L.append("")

    L.append("## ✅ Community Favourites (YES/NO, informational, min. " + str(MIN_VOTES) + " votes)")
    L.append("")
    if m["favourites"]:
        L.append("| # | Map | YN Rating | YN Votes |")
        L.append("|---|-----|-----------|----------|")
        for rank, name, rating, votes in m["favourites"]:
            L.append(f"| {rank} | {md_cell(name, 80)} | {rating} | {votes} |")
    else:
        L.append("_No maps have enough YES/NO votes yet._")
    L.append("")
    return "\n".join(L)


REPORT_CSS = """
:root {
  --bg-canvas: #0a0f16;
  --bg-surface: #111925;
  --bg-elevated: #162231;
  --border-subtle: #233246;
  --text: #eaf2fb;
  --text-muted: #9db0c4;
  --accent: #4da3ff;
  --accent-strong: #7cc0ff;
  --radius-sm: 10px;
  --radius-md: 14px;
  --radius-lg: 20px;
  --font: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif;
}
* { box-sizing: border-box; }
html { color-scheme: dark; }
body {
  margin: 0;
  font-family: var(--font);
  color: var(--text);
  background:
    radial-gradient(1200px 520px at 12% -12%, color-mix(in srgb, var(--accent) 16%, transparent), transparent 62%),
    var(--bg-canvas);
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
}
.icon { flex: 0 0 auto; display: block; }
.page {
  max-width: 1120px;
  margin: 0 auto;
  padding: 32px 20px 56px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.card {
  background: linear-gradient(180deg,
    color-mix(in srgb, var(--bg-elevated) 58%, var(--bg-surface)),
    var(--bg-surface));
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  box-shadow: inset 0 1px 0 rgba(255,255,255,.05), 0 14px 34px rgba(0,0,0,.26);
  padding: 22px;
  min-width: 0;
}
.hero {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  flex-wrap: wrap;
  padding: 26px 28px;
}
.eyebrow {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  color: var(--accent-strong);
  font-size: .82rem;
  font-weight: 650;
  letter-spacing: .06em;
  text-transform: uppercase;
}
h1 {
  margin: 10px 0 8px;
  font-size: clamp(1.7rem, 3.2vw, 2.3rem);
  line-height: 1.12;
  letter-spacing: -.025em;
}
.meta { margin: 0; color: var(--text-muted); font-size: .93rem; line-height: 1.55; }
.btn-primary {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: 0;
  border-radius: 999px;
  padding: 10px 16px;
  min-height: 40px;
  background: var(--accent);
  color: #05121f;
  font: inherit;
  font-size: .9rem;
  font-weight: 700;
  cursor: pointer;
  box-shadow: 0 6px 18px color-mix(in srgb, var(--accent) 28%, transparent);
  transition: background .18s ease, transform .18s ease;
}
.btn-primary:hover { background: var(--accent-strong); transform: translateY(-1px); }
.btn-primary:focus-visible { outline: 2px solid var(--accent-strong); outline-offset: 3px; }
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  container-type: inline-size;
}
.kpi {
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  box-shadow: inset 0 1px 0 rgba(255,255,255,.05);
  padding: 16px;
  min-height: 96px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 8px;
}
.kpi-label { color: var(--text-muted); font-size: .82rem; font-weight: 550; line-height: 1.35; }
.kpi-value { font-size: 1.55rem; font-weight: 720; letter-spacing: -.02em; font-variant-numeric: tabular-nums; }
.section-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 18px;
  align-items: start;
}
.section-head { margin-bottom: 14px; }
.section-head h2 {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  margin: 0;
  font-size: 1.12rem;
  letter-spacing: -.01em;
}
.section-head h2 .icon { color: var(--accent); }
.section-sub { margin: 6px 0 0; color: var(--text-muted); font-size: .84rem; }
.note { margin: 0 0 12px; color: var(--text-muted); font-size: .88rem; line-height: 1.55; }
.table-wrap { overflow-x: auto; border-radius: var(--radius-sm); }
table { width: 100%; border-collapse: collapse; font-size: .9rem; }
th {
  text-align: left;
  padding: 8px 10px;
  color: var(--text-muted);
  font-size: .75rem;
  font-weight: 650;
  letter-spacing: .04em;
  text-transform: uppercase;
  border-bottom: 1px solid var(--border-subtle);
  white-space: nowrap;
}
td {
  padding: 9px 10px;
  border-bottom: 1px solid color-mix(in srgb, var(--border-subtle) 58%, transparent);
  vertical-align: top;
  line-height: 1.45;
}
tbody tr:last-child td { border-bottom: 0; }
tbody tr:hover td { background: color-mix(in srgb, var(--accent) 7%, transparent); }
th.num, td.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.map-name { min-width: 220px; }
.bar-list { display: grid; gap: 12px; }
.bar-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 12px;
  margin-bottom: 5px;
  font-size: .9rem;
}
.bar-label { font-weight: 560; overflow-wrap: anywhere; }
.bar-value { font-weight: 650; white-space: nowrap; font-variant-numeric: tabular-nums; }
.bar-share { margin-left: 4px; color: var(--text-muted); font-size: .82rem; font-weight: 500; }
.bar-track {
  height: 8px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--bg-elevated) 78%, var(--border-subtle));
  overflow: hidden;
}
.bar-fill {
  width: var(--pct, 0%);
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, var(--accent), var(--accent-strong));
}
.footer { color: var(--text-muted); font-size: .8rem; text-align: center; padding-top: 4px; }
@container (max-width: 520px) {
  .kpi-grid { grid-template-columns: repeat(2, 1fr); }
}
@media (max-width: 900px) {
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 720px) {
  .page { padding: 16px 12px 36px; gap: 14px; }
  .card { padding: 16px; border-radius: 16px; }
  .hero { padding: 18px; }
  .kpi { min-height: 88px; padding: 13px; }
  .kpi-value { font-size: 1.3rem; }
}
@media print {
  @page { size: A4 landscape; margin: 10mm; }
  :root {
    --bg-canvas: #ffffff;
    --bg-surface: #ffffff;
    --bg-elevated: #f5f8fc;
    --border-subtle: #d5dde8;
    --text: #111827;
    --text-muted: #4b5563;
    --accent: #2563eb;
    --accent-strong: #1d4ed8;
  }
  html { color-scheme: light; }
  html, body { width: auto; overflow: visible; }
  body { background: #ffffff; color: var(--text); -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  .page { max-width: none; width: 100%; padding: 0; gap: 10px; }
  .card {
    background: #ffffff;
    box-shadow: none;
    border: 1px solid #d5dde8;
    border-radius: 0;
    padding: 10px 12px;
    box-sizing: border-box;
    width: 100%;
    overflow: visible;
    break-inside: auto;
    page-break-inside: auto;
    box-decoration-break: slice;
    -webkit-box-decoration-break: slice;
  }
  .hero { border: 1px solid #d5dde8; padding: 12px 14px; break-inside: avoid; page-break-inside: avoid; }
  .btn-primary { display: none !important; }
  .kpi-grid { grid-template-columns: repeat(4, 1fr); gap: 8px; break-inside: avoid; page-break-inside: avoid; }
  .kpi { min-height: 0; padding: 10px 12px; break-inside: avoid; page-break-inside: avoid; }
  .kpi-value { font-size: 1.15rem; }
  h1 { font-size: 1.55rem; }
  .section-head { break-after: avoid; page-break-after: avoid; }
  .section-grid { grid-template-columns: 1fr; gap: 10px; }
  .table-wrap { overflow: visible; border-radius: 0; }
  table { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: 7.5pt; }
  thead { display: table-header-group; }
  tr { break-inside: avoid; page-break-inside: avoid; }
  th, td { padding: 4px 6px; }
  th {
    white-space: normal;
    overflow-wrap: break-word;
    word-break: normal;
    line-height: 1.25;
    font-size: 6.8pt;
    letter-spacing: .02em;
  }
  td { word-break: normal; overflow-wrap: break-word; line-height: 1.35; }
  th.num { white-space: normal; }
  td.num { white-space: nowrap; }
  .map-name { min-width: 0; }
  .bar-row { break-inside: avoid; page-break-inside: avoid; }
  .bar-fill { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
}
"""


def html_table(headers, rows, numeric=(), widths=None):
    out = ['<div class="table-wrap"><table>']
    if widths:
        cols = "".join(f'<col style="width:{w}%">' for w in widths)
        out.append(f"<colgroup>{cols}</colgroup>")
    out.append("<thead><tr>")
    for i, h in enumerate(headers):
        cls = ' class="num"' if i in numeric else ""
        out.append(f"<th{cls}>{esc(h)}</th>")
    out.append("</tr></thead><tbody>")
    for row in rows:
        out.append("<tr>")
        for i, cell in enumerate(row):
            classes = []
            if i in numeric:
                classes.append("num")
            if i == 1 and len(row) >= 4 and not str(cell).lstrip("+-").isdigit():
                classes.append("map-name")
            cls = f' class="{" ".join(classes)}"' if classes else ""
            out.append(f"<td{cls}>{esc(cell)}</td>")
        out.append("</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def html_distribution(title, icon_name, items, label_header):
    total = sum(v for _, v in items)
    mx = max((v for _, v in items), default=0) or 1
    out = ['<section class="card">']
    out.append(f'<div class="section-head"><h2>{svg_icon(icon_name)}<span>{esc(title)}</span></h2></div>')
    if not items:
        out.append('<p class="note">_No data yet._</p>')
    else:
        out.append('<div class="bar-list">')
        for label, count in items:
            pct = round(100.0 * count / mx, 1)
            share = share_pct(count, total)
            shown = label or "Unknown"
            out.append(
                '<div class="bar-row">'
                '<div class="bar-head">'
                f'<span class="bar-label">{esc(label or "Unknown")}</span>'
                f'<span class="bar-value">{count}<span class="bar-share">{share}</span></span>'
                '</div>'
                f'<div class="bar-track" role="img" aria-label="{esc(label or "Unknown")}: {count} of {total} ({share})">'
                f'<div class="bar-fill" style="--pct:{pct}%"></div></div>'
                '</div>'
            )
        out.append("</div>")
    out.append("</section>")
    return "\n".join(out)


def render_html(m):
    parts = []
    parts.append("<!doctype html>")
    parts.append('<html lang="en"><head><meta charset="utf-8">')
    parts.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    parts.append(f"<title>{esc(m['cadence_word'])} Pursuit Maps Report — {esc(m['date'])}</title>")
    parts.append(f"<style>{REPORT_CSS}</style></head><body><main class=\"page\">")

    parts.append(f"""
<header class="hero card">
  <div>
    <p class="eyebrow">{svg_icon('moon', 16)}<span>{esc(m['cadence_word'])} report · Moon phase: {esc(m['phase'])}</span></p>
    <h1>Pursuit Maps Report</h1>
    <p class="meta">Generated {esc(m['generated'])} · Full moon date: {esc(m['full_moon_date'])} · Reports every 4 moon phases ({esc(m['cadence_desc'])})</p>
  </div>
  <button class="btn-primary" type="button" onclick="window.print()">{svg_icon('printer', 17)}<span>Save as PDF</span></button>
</header>""")

    parts.append('<section class="kpi-grid" aria-label="Snapshot">')
    for label, value in m["kpis"]:
        parts.append(f'<div class="kpi"><span class="kpi-label">{esc(label)}</span>'
                     f'<span class="kpi-value">{esc(value)}</span></div>')
    parts.append("</section>")

    def section(title, icon_name, body, subtitle=""):
        sub = f'<p class="section-sub">{esc(subtitle)}</p>' if subtitle else ""
        return (f'<section class="card"><div class="section-head">'
                f'<h2>{svg_icon(icon_name)}<span>{esc(title)}</span></h2>{sub}</div>{body}</section>')

    warnings = m.get("data_warnings") or []
    if warnings:
        warn_body = ('<p class="note">Check the sheet cells for these maps; '
                     'the report shows the stored values.</p>')
        warn_body += html_table(["Map", "Warning"], warnings, widths=(38, 62))
        parts.append(section("Data Warnings", "alert", warn_body))

    attention_intro = ('<p class="note">Only 5-Star ratings are used. Reasons: low rating '
                       '(&lt; 3.0 with ≥ 5 votes), falling rating (Δ ≤ -0.20 with ≥ 5 votes), '
                       'few votes (0–4), and hidden gems (≥ 3.8 with 5–19 votes).</p>')
    if m["attention_total"] > len(m["attention"]):
        attention_intro += (f'<p class="note">Showing {len(m["attention"])} of '
                            f'{m["attention_total"]} maps needing attention (up to 12 per reason).</p>')
    if m["attention"]:
        show_notes = any((row[10] or "").strip() for row in m["attention"])
        if show_notes:
            att_headers = ["#", "Map", "Author", "Env", "5★ Votes", "New 5★", "5★ Avg",
                           "Δ 5★", "Uploaded", "Reason", "Notes / Feedback"]
            att_widths = (3, 18, 10, 7, 5, 5, 6, 6, 8, 10, 22)
            att_rows = m["attention"]
        else:
            att_headers = ["#", "Map", "Author", "Env", "5★ Votes", "New 5★", "5★ Avg",
                           "Δ 5★", "Uploaded", "Reason"]
            att_widths = (4, 23, 13, 9, 6, 6, 8, 8, 10, 13)
            att_rows = [r[:10] for r in m["attention"]]
        attention_body = attention_intro + html_table(
            att_headers, att_rows, numeric=(0, 4, 5, 6, 7), widths=att_widths)
        if m.get("attention_authors"):
            attention_body += ('<p class="note"><strong>Creators / Authors with maps needing '
                              'attention</strong></p>')
            attention_body += html_table(
                ["#", "Author", "Low / falling", "Few votes / fresh / gems",
                 "Avg 5★ in section"],
                [[str(i), a, low, other, avg]
                 for i, (a, count, low, other, avg) in enumerate(m["attention_authors"], 1)],
                numeric=(0, 2, 3, 4), widths=(5, 39, 18, 20, 18))
    else:
        attention_body = attention_intro + '<p class="note">No maps need attention right now.</p>'
    parts.append(section("Maps That Need Attention", "sparkles", attention_body))

    parts.append(section(
        f"Best Maps (by 5-Star, min. {MIN_VOTES} votes)", "trophy",
        html_table(["#", "Map", "5★ Avg", "Votes"],
                   [r[:4] for r in m["best"]], numeric=(0, 2, 3),
                   widths=(4, 60, 18, 18))))
    parts.append(section(
        "Most Popular (by 5-Star vote count)", "flame",
        html_table(["#", "Map", "5★ Votes", "5★ Avg"], m["popular"], numeric=(0, 2, 3),
                   widths=(4, 56, 20, 20))))
    least_intro = ('<p class="note">We don\'t have raw play logs, so vote counts are a proxy for '
                   'how often a map gets played and clicked. These maps need more plays and votes '
                   '— try them and rate them.</p>')
    if m.get("change_baseline"):
        least_intro += (f'<p class="note">Vote movement compared with baseline snapshot '
                        f'({esc(m["change_baseline"])}).</p>')
    if any((row[10] or "").strip() for row in m["least_played"]):
        lp_headers = ["#", "Map", "Author", "Env", "Uploaded", "5★ Votes", "New 5★",
                      "5★ Trend", "5★ Avg", "Status", "Notes"]
        lp_widths = (3, 18, 10, 7, 9, 5, 5, 7, 6, 10, 20)
        lp_rows = m["least_played"]
    else:
        lp_headers = ["#", "Map", "Author", "Env", "Uploaded", "5★ Votes", "New 5★",
                      "5★ Trend", "5★ Avg", "Status"]
        lp_widths = (4, 22, 12, 9, 11, 6, 6, 9, 7, 14)
        lp_rows = [r[:10] for r in m["least_played"]]
    parts.append(section(
        "Rarely Played Maps (fewest votes)", "gem",
        least_intro + html_table(lp_headers, lp_rows, numeric=(0, 5, 6, 8),
                                 widths=lp_widths)))

    active_intro = ('<p class="note">We don\'t have raw play logs, so \'commonly played\' is '
                    'inferred from 5-Star vote activity: maps whose 5-Star vote counts grow fastest '
                    'between snapshots are the ones people are actively choosing and rating.</p>')
    active_body = active_intro + f'<p class="note"><strong>{esc(m["active_note"])}</strong></p>'
    if m["active"]:
        active_body += html_table(
            ["#", "Map", "5★ Votes", "5★ Avg", "New 5★"],
            m["active"], numeric=(0, 2, 3, 4), widths=(4, 48, 16, 16, 16))
    else:
        active_body += ('<p class="note">No vote growth detected yet between snapshots. '
                        'This section fills in once history accumulates.</p>')
    parts.append(section("How Maps Are Being Rated Right Now", "activity", active_body))

    parts.append('<div class="section-grid">')
    parts.append(html_distribution("Maps by Environment", "globe", m["env_items"], "Environment"))
    parts.append(html_distribution("Maps by Mode (MapType)", "target", m["mode_items"], "Mode"))
    parts.append(html_distribution("Top Authors (by map count, top 12)", "users",
                                   m["author_items"], "Author"))
    parts.append(html_distribution("5-Star Rating Distribution", "star", m["hist_items"], "5★ Rating"))
    parts.append('</div>')

    tr = m["trend"]
    if tr["has"]:
        trend_body = f'<p class="note">{esc(tr["range"])}</p>'
        for heading, rows in (("▲ Most improved", tr["improved"]),
                              ("▼ Most declined", tr["declined"])):
            if not rows:
                continue
            trend_body += f'<p class="note"><strong>{esc(heading)}</strong></p>'
            trend_body += html_table(
                ["#", "Map", "5★ before→after", "Δ 5★", "5★ Votes (new)"],
                rows, numeric=(0, 3, 4), widths=(4, 44, 18, 14, 20))
        trend_body += f'<p class="note">{esc(plain_md(tr.get("empty") or tr["note"]))}</p>'
    else:
        trend_body = (f'<p class="note">{esc(plain_md(tr["note"]))}</p>'
                      f'<p class="note">{esc(tr["extra"])}</p>')
    parts.append(section("How Ratings Changed Over Time", "trending", trend_body))

    nm = m["new_maps"]
    if nm["mode"] == "rows":
        new_body = f'<p class="note">{esc(plain_md(nm["intro"]))}</p>'
        new_body += html_table(
            ["#", "Map", "Author", "Env", "Uploaded", "5★ Votes", "New 5★",
             "5★ Trend", "5★ Avg", "Status"],
            nm["rows"], numeric=(0, 5, 6, 8),
            widths=(3, 24, 12, 7, 10, 6, 6, 8, 7, 17))
    else:
        new_body = f'<p class="note">{esc(plain_md(nm["text"]))}</p>'
    parts.append(section("New Since Last Report", "sparkles", new_body))

    parts.append(section(
        "YES/NO Ratings (informational)", "check",
        html_table(["Metric", "Value"], m["yn_info"], widths=(60, 40))))

    if m["favourites"]:
        fav_body = html_table(["#", "Map", "YN Rating", "YN Votes"], m["favourites"], numeric=(0, 2, 3),
                              widths=(4, 55, 20, 21))
    else:
        fav_body = '<p class="note">No maps have enough YES/NO votes yet.</p>'
    parts.append(section(
        f"Community Favourites (YES/NO, informational, min. {MIN_VOTES} votes)",
        "check", fav_body))

    parts.append('<footer class="footer">Generated from the live Pursuit Channels New sheet · '
                 'Pursuit Maps Pipeline</footer>')
    parts.append("</main></body></html>")
    return "\n".join(parts)


def find_pdf_browser():
    candidates = []
    for name in ("msedge", "chrome", "google-chrome", "google-chrome-stable",
                 "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    if sys.platform == "win32":
        candidates += [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    for cand in candidates:
        if cand and Path(cand).exists():
            return cand
    return None


def export_pdf(html_path, pdf_path):
    """Render a generated HTML report to PDF using a local headless browser."""
    browser = find_pdf_browser()
    if not browser:
        print("WARNING: no Chromium/Edge/Chrome browser found; PDF skipped.", file=sys.stderr)
        return False
    pdf_path = Path(pdf_path)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    if pdf_path.exists():
        pdf_path.unlink()
    url = Path(html_path).resolve().as_uri()
    profile = tempfile.mkdtemp(prefix="pursuit-report-pdf-")
    try:
        for headless in ("--headless=new", "--headless"):
            cmd = [
                browser, headless, "--disable-gpu", "--no-first-run",
                "--no-default-browser-check", "--disable-extensions",
                f"--user-data-dir={profile}",
                "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}", url,
            ]
            try:
                subprocess.run(cmd, check=False, timeout=90,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as exc:  # pragma: no cover - browser-specific
                print(f"WARNING: PDF export failed: {exc}", file=sys.stderr)
                continue
            # Headless browsers can exit just before the PDF file is flushed.
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if pdf_path.exists() and pdf_path.stat().st_size > 0:
                    return True
                time.sleep(0.25)
            if pdf_path.exists() and pdf_path.stat().st_size > 0:
                return True
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    print("WARNING: PDF export did not produce a file.", file=sys.stderr)
    return False


def build_report(cadence, do_snapshot=True, do_pdf=False):
    model = build_model(cadence, do_snapshot=do_snapshot)
    report = render_markdown(model)
    html_report = render_html(model)

    # Persist state
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    LATEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    dated = REPORTS_DIR / f"{model['date']}.md"
    dated.write_text(report, encoding="utf-8")
    LATEST_PATH.write_text(report, encoding="utf-8")
    dated_html = dated.with_suffix(".html")
    latest_html = LATEST_PATH.with_suffix(".html")
    dated_html.write_text(html_report, encoding="utf-8")
    latest_html.write_text(html_report, encoding="utf-8")
    if do_pdf:
        latest_pdf = LATEST_PATH.with_suffix(".pdf")
        for stale in (dated.with_suffix(".pdf"), latest_pdf):
            if stale.exists():
                stale.unlink()
        if export_pdf(dated_html, dated.with_suffix(".pdf")):
            shutil.copyfile(dated.with_suffix(".pdf"), latest_pdf)
        else:
            print("WARNING: PDF export failed; stale PDF removed and no new PDF written.",
                  file=sys.stderr)

    run_now = now_utc()
    with open(LAST_RUN_PATH, "w", encoding="utf-8") as f:
        json.dump({"ts": run_now.timestamp(), "date": model["date"],
                   "cadence": cadence, "phase": model["phase"],
                   "full_moon_date": last_full_moon(run_now).strftime("%Y-%m-%d")},
                  f, indent=2)
    with open(LAST_REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump({
            "date": model["date"],
            "uids": model["uids"],
            "baseline_date": model.get("baseline_date"),
            "baseline_uids": model.get("baseline_uids") or [],
        }, f, indent=2)
    return report, dated


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="Pursuit Maps periodic report")
    ap.add_argument("--cadence", choices=["weekly", "monthly", "full-moon"], default="weekly")
    ap.add_argument("--auto", action="store_true",
                    help="Only generate if enough time passed since last run")
    ap.add_argument("--force", action="store_true", help="Ignore due-check")
    ap.add_argument("--no-snapshot", action="store_true",
                    help="Don't append to vote_history.json")
    ap.add_argument("--pdf", action="store_true",
                    help="Also export the HTML report to PDF with a local headless browser")
    args = ap.parse_args()

    if args.auto and not args.force and not is_due(args.cadence):
        print("Periodic report not due yet (cadence=%s). Skipping." % args.cadence)
        return 0

    report, path = build_report(args.cadence, do_snapshot=not args.no_snapshot,
                                do_pdf=args.pdf)
    print(f"Report written: {path}")
    print(f"HTML written: {path.with_suffix('.html')}")
    pdf_path = path.with_suffix(".pdf")
    if args.pdf:
        if pdf_path.exists():
            print(f"PDF written: {pdf_path}")
        else:
            print("ERROR: PDF export failed; no PDF was written.", file=sys.stderr)
            return 1
    print(f"Length: {len(report)} chars, {report.count(chr(10))+1} lines")
    return 0


if __name__ == "__main__":
    sys.exit(main())
