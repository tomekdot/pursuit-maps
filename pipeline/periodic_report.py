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
    python3 periodic_report.py --cadence season  # spring/summer/autumn/winter
    python3 periodic_report.py --cadence year    # yearly recap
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
SEASONAL_DIR = BASE_DIR / "reports" / "seasonal"
YEARLY_DIR = BASE_DIR / "reports" / "yearly"
LATEST_PATH = BASE_DIR / "reports" / "latest_periodic.md"
LATEST_SEASONAL_PATH = BASE_DIR / "reports" / "latest_seasonal.md"
LATEST_YEARLY_PATH = BASE_DIR / "reports" / "latest_yearly.md"
PERIOD_HISTORY_PATH = DATA_DIR / "period_history.json"
LAST_RUN_PATH = DATA_DIR / "last_periodic_run.json"
LAST_REPORT_PATH = DATA_DIR / "last_periodic_report.json"
LEGACY_DAYS = 730  # 24 months: older 0-vote maps leave queue-rotation stats
MIN_TREND_VOTES = 10  # credibility floor for rating-mover highlights

# ── Sheet (gviz, public read) ─────────────────────────────────────────────────
SHEET_ID = "1PwcF1PXHnYhyE23-VPqHewkD_lcNMPIg7LXDN_NaVHQ"
SHEET_GID = 763170857
SHEET_API = (f"https://docs.google.com/spreadsheets/d/{SHEET_ID}"
             f"/gviz/tq?gid={SHEET_GID}&tqx=out:json&headers=1")

WEEK_SECONDS = 7 * 24 * 3600
MONTH_SECONDS = 28 * 24 * 3600
MIN_VOTES = 20  # ignore low-sample noise in "best map" rankings
NEW_MIN_VOTES = 5  # votes needed before judging a new map's reception

SEASON_META = {
    "spring": {"name": "Spring", "emoji": "🌱", "edition": "Spring Edition"},
    "summer": {"name": "Summer", "emoji": "☀️", "edition": "Summer Edition"},
    "autumn": {"name": "Autumn", "emoji": "🍂", "edition": "Autumn Edition"},
    "winter": {"name": "Winter", "emoji": "❄️", "edition": "Winter Edition"},
    "year": {"name": "Year", "emoji": "🏆", "edition": "Annual Edition"},
}

PERIOD_THEMES = {
    "spring": {
        "accent": "#059669", "bright": "#10b981", "ink": "#047857",
        "soft": "#d1fae5", "chip": "#a7f3d0",
        "glow": "rgba(16, 185, 129, .40)",
        "hero": "linear-gradient(135deg, #04231b 0%, #0b3b2e 52%, #115e4a 100%)",
    },
    "summer": {
        "accent": "#b45309", "bright": "#d97706", "ink": "#92400e",
        "soft": "#fef3c7", "chip": "#fde68a",
        "glow": "rgba(245, 158, 11, .42)",
        "hero": "linear-gradient(135deg, #2b1804 0%, #4a2a08 52%, #6b3d0b 100%)",
    },
    "autumn": {
        "accent": "#c2410c", "bright": "#ea580c", "ink": "#9a3412",
        "soft": "#ffedd5", "chip": "#fed7aa",
        "glow": "rgba(234, 88, 12, .40)",
        "hero": "linear-gradient(135deg, #2a1106 0%, #4a1e0a 52%, #6d2c0e 100%)",
    },
    "winter": {
        "accent": "#0284c7", "bright": "#38bdf8", "ink": "#0369a1",
        "soft": "#e0f2fe", "chip": "#bae6fd",
        "glow": "rgba(56, 189, 248, .36)",
        "hero": "linear-gradient(135deg, #071a2e 0%, #0d2d4d 52%, #16466f 100%)",
    },
    "year": {
        "accent": "#a16207", "bright": "#eab308", "ink": "#854d0e",
        "soft": "#fef9c3", "chip": "#fde68a",
        "glow": "rgba(234, 179, 8, .38)",
        "hero": "linear-gradient(135deg, #1c1503 0%, #3a2c08 52%, #5c450c 100%)",
    },
}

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


def next_full_moon(dt=None):
    """UTC instant of the next full moon strictly after dt."""
    dt = (dt or now_utc()).astimezone(timezone.utc)
    k = _full_moon_k(dt)
    fm = _full_moon_for_k(k)
    if fm <= dt:
        fm = _full_moon_for_k(k + 1)
    return fm


def is_full_moon_day(dt=None):
    """True when dt's UTC date contains the astronomical full moon instant."""
    dt = (dt or now_utc()).astimezone(timezone.utc)
    dates = set()
    for delta in (-1, 0, 1):
        day = dt + timedelta(days=delta)
        dates.add(full_moon_datetime(day.year, day.month, day.day).date())
    return dt.date() in dates


def period_info(cadence, dt=None):
    """Meteorological season or calendar year for a seasonal/yearly report.

    Winter spans December-February and is labelled by the year it starts in
    (December 2026 -> "2026-winter" through February 2027).
    """
    dt = (dt or now_utc()).astimezone(timezone.utc)
    if cadence == "year":
        year = dt.year - 1 if dt.month == 1 else dt.year
        start = datetime(year, 1, 1, tzinfo=timezone.utc)
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
        label = f"{year} Year in Review"
        return {
            "kind": "year", "key": str(year), "year": year,
            "name": "Year", "name_lower": "year", "noun": "year",
            "label": label, "short_label": f"Year {year}",
            "start": start, "end": end,
            "range": f"Jan 1 \u2013 Dec 31, {year}",
            "theme": "year", "emoji": "\U0001f3c6",
            "edition": f"Annual Edition \u00b7 {year}",
            "hero_title": f"{year} Year in Review",
            "highlights": "This Year's Highlights",
            "kicker": f"Annual edition \u00b7 {year} Year in Review",
        }
    month = dt.month
    if 3 <= month <= 5:
        season, year = "spring", dt.year
        start = datetime(year, 3, 1, tzinfo=timezone.utc)
        end = datetime(year, 6, 1, tzinfo=timezone.utc)
    elif 6 <= month <= 8:
        season, year = "summer", dt.year
        start = datetime(year, 6, 1, tzinfo=timezone.utc)
        end = datetime(year, 9, 1, tzinfo=timezone.utc)
    elif 9 <= month <= 11:
        season, year = "autumn", dt.year
        start = datetime(year, 9, 1, tzinfo=timezone.utc)
        end = datetime(year, 12, 1, tzinfo=timezone.utc)
    elif month == 12:
        season, year = "winter", dt.year
        start = datetime(year, 12, 1, tzinfo=timezone.utc)
        end = datetime(year + 1, 3, 1, tzinfo=timezone.utc)
    else:
        season, year = "winter", dt.year - 1
        start = datetime(year, 12, 1, tzinfo=timezone.utc)
        end = datetime(year + 1, 3, 1, tzinfo=timezone.utc)
    meta = SEASON_META[season]
    last_day = end - timedelta(days=1)
    label = f"{meta['name']} {year}"
    return {
        "kind": "season", "season": season, "key": f"{year}-{season}",
        "year": year, "name": meta["name"], "name_lower": meta["name"].lower(),
        "noun": "season", "label": label, "short_label": label,
        "start": start, "end": end,
        "range": (f"{start.strftime('%b')} {start.day}, {start.year} \u2013 "
                  f"{last_day.strftime('%b')} {last_day.day}, {last_day.year}"),
        "theme": season, "emoji": meta["emoji"],
        "edition": f"{meta['edition']} \u00b7 {year}",
        "hero_title": f"{label} Report",
        "highlights": "This Season's Highlights",
        "kicker": f"Seasonal edition \u00b7 {label} report",
    }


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


def clean_spaced_name(name):
    """Collapse names whose words are spelled out as single spaced letters.

    ``P l u s  b y  K i K i 1 1 3`` -> ``Plus by KiKi113``. Normal names are
    returned unchanged; existing entity decoding is preserved.
    """
    text = clean_text(str(name or ""))
    words = re.split(r"\s{2,}", text.strip())
    if not words or not all(words):
        return text
    token_lists = [word.split() for word in words]
    if (sum(len(tokens) for tokens in token_lists) >= 3
            and all(len(tokens) >= 2 and all(len(tok) == 1 for tok in tokens)
                    for tokens in token_lists)):
        return " ".join("".join(tokens) for tokens in token_lists)
    return text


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


def _invalid_vote(value, field, strict):
    message = f"Invalid {field}: {value!r}"
    if strict:
        raise ValueError(message)
    print(f"WARNING: {message}", file=sys.stderr)
    return 0


def _parse_rating(value, field="rating", strict=False):
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):
        return _invalid_vote(value, field, strict)
    text = str(value).strip().replace(",", ".")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(?:\s*/\s*5)?", text)
    if match:
        number = float(match.group(1))
        if math.isfinite(number) and 0 <= number <= 5:
            return number
    return _invalid_vote(value, field, strict)


def _parse_count(value, field="count", strict=False):
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return _invalid_vote(value, field, strict)
    text = str(value).strip()
    if re.fullmatch(r"\d+(?:\.0+)?", text):
        try:
            return int(text.split(".")[0])
        except ValueError:
            pass
    return _invalid_vote(value, field, strict)


def index_maps_by_uid(maps, context="snapshot", valid_only=False):
    """Exclude every occurrence of ambiguous UIDs from comparisons."""
    indexed, duplicates = {}, set()
    for m in maps:
        uid = m.get("uid")
        if not uid:
            continue
        if uid in indexed:
            duplicates.add(uid)
        else:
            indexed[uid] = m
    for uid in sorted(duplicates):
        indexed.pop(uid, None)
        print(f"WARNING: duplicate UID {uid!r} in {context}; excluded from comparisons",
              file=sys.stderr)
    if valid_only:
        indexed = {uid: m for uid, m in indexed.items()
                   if not m.get("_incomplete_votes") and not incomplete_star_state(m)}
    return indexed


def incomplete_star_state(m):
    """A positive rating without votes cannot support a vote comparison."""
    try:
        return float(m.get("stars_avg") or 0) > 0 and float(m.get("stars_total") or 0) <= 0
    except (TypeError, ValueError):
        return True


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
            label = f"row {row_number} (UID {str(uid).strip()})"
            yn_rating = _parse_rating(gc(cells, colmap["yn_rating"]), f"{label} YN Rating")
            yn_votes = _parse_count(gc(cells, colmap["yn_votes"]), f"{label} YN Votes")
            stars_avg = _parse_rating(gc(cells, colmap["stars_avg"]), f"{label} 5-Star Avg")
            stars_total = _parse_count(gc(cells, colmap["stars_total"]), f"{label} 5-Star Total")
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

        mx_status = ""
        if colmap is not None and "mx_status" in colmap:
            mx_status = str(gc(cells, colmap["mx_status"]) or "").strip()
        idx = colmap or {"name": 1, "author": 2, "env": 3, "maptype": 6}
        out.append({
            "uid": str(uid).strip(),
            "name": clean_text(gc(cells, idx["name"])),
            "author": clean_text(gc(cells, idx["author"])),
            "env": clean_text(gc(cells, idx["env"])),
            "uploaded": uploaded,
            "maptype": clean_text(gc(cells, idx["maptype"])),
            "notes": notes,
            "mx_status": mx_status,
            "yn_rating": yn_rating,
            "yn_votes": yn_votes,
            "stars_avg": stars_avg,
            "stars_total": stars_total,
            "_incomplete_votes": (
                colmap is not None and stars_avg > 0
                and gc(cells, colmap["stars_total"]) == ""
            ),
        })

    if weird:
        preview = ", ".join(f"row {rn} ({uid})" for rn, uid in weird[:5])
        print(f"WARNING: {len(weird)} row(s) have exactly one rating cell in a "
              f"headerless sheet; YN Rating may be misread: {preview}",
              file=sys.stderr)
    index_maps_by_uid(out, "live sheet")
    return out


def load_history():
    if not HISTORY_PATH.exists():
        return []
    with open(HISTORY_PATH, encoding="utf-8") as f:
        data = json.load(f)
    return data.get("snapshots", [])


def append_snapshot(maps):
    """Append current maps to vote_history.json (keeps last 180 snapshots)."""
    if len(index_maps_by_uid(maps, "new snapshot")) != len(maps):
        raise ValueError("Duplicate or missing UIDs; snapshot not written")
    history = {"snapshots": []}
    if HISTORY_PATH.exists():
        try:
            with open(HISTORY_PATH, encoding="utf-8") as f:
                history = json.load(f)
        except Exception:
            history = {"snapshots": []}
    snaps = history.get("snapshots", [])
    if snaps:
        last = index_maps_by_uid(snaps[-1]["maps"], "latest history snapshot")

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


def append_untruncated_snapshot(path, maps):
    """Append a snapshot to an untruncated history file (no [-180:] trim)."""
    path = Path(path)
    history = {"snapshots": []}
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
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
    with open(path, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)
    return len(snaps)


def append_full_moon_snapshot(maps):
    """Append a full-moon snapshot to an untruncated history file."""
    return append_untruncated_snapshot(FULL_MOON_HISTORY_PATH, maps)


def append_period_snapshot(maps):
    """Append a season/year snapshot to an untruncated history file."""
    return append_untruncated_snapshot(PERIOD_HISTORY_PATH, maps)


def load_period_history():
    """Merge regular, full-moon and season/year snapshots (untruncated on disk)."""
    merged = {}
    for path in (HISTORY_PATH, FULL_MOON_HISTORY_PATH, PERIOD_HISTORY_PATH):
        if not Path(path).exists():
            continue
        try:
            with open(path, encoding="utf-8") as f:
                snaps = json.load(f).get("snapshots", [])
        except Exception:
            continue
        for snap in snaps:
            ts = snap.get("timestamp")
            if ts and ts not in merged:
                merged[ts] = snap
    return sorted(merged.values(), key=lambda s: parse_snapshot_ts(s.get("timestamp")) or datetime.min.replace(tzinfo=timezone.utc))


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
    last = {}
    if LAST_RUN_PATH.exists():
        try:
            with open(LAST_RUN_PATH, encoding="utf-8") as f:
                last = json.load(f)
        except Exception:
            last = {}
    runs = last.get("runs") if isinstance(last.get("runs"), dict) else {}
    if cadence == "full-moon":
        fm = last_full_moon(now)
        # Allow a ~72 h window so a delayed CI run (1-2 days late) still publishes.
        if now - fm > timedelta(hours=72):
            return False
        full_moon_date = fm.strftime("%Y-%m-%d")
        record = runs.get("full-moon")
        if record is None and last.get("cadence") == "full-moon":
            record = last
        if record:
            last_fm = record.get("full_moon_date")
            if (last_fm == full_moon_date
                    or (not last_fm and record.get("date") == full_moon_date)):
                return False
        return True
    if cadence == "season":
        record = runs.get("season") or {}
        return record.get("period") != period_info("season", now)["key"]
    if cadence == "year":
        # Only publish in December (current year) or January (completed year).
        if now.month not in (12, 1):
            return False
        record = runs.get("year") or {}
        return record.get("period") != period_info("year", now)["key"]
    if not last:
        return True
    record = runs.get(cadence)
    if record is None:
        # Legacy single-run state (only the same cadence's timestamp is valid).
        record = last if last.get("cadence") in (None, cadence) else {}
    ts = record.get("ts", last.get("ts") if not runs else None)
    if ts is None:
        return True
    elapsed = now.timestamp() - ts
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


def is_archived_map(m, now=None, legacy_days=LEGACY_DAYS):
    """True for a legacy map with 0 votes that is no longer in the rotation.

    A map counts as archived when it has zero 5-Star votes and either was
    uploaded more than 24 months ago, or has no upload date and is not found
    on ManiaExchange (MX Status = "not found").
    """
    if star_votes(m) > 0:
        return False
    up = uploaded_date(m)
    if not up:
        return str(m.get("mx_status") or "").strip().lower() == "not found"
    try:
        up_dt = datetime.strptime(up, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    ref = (now or now_utc()).astimezone(timezone.utc)
    return (ref - up_dt) > timedelta(days=legacy_days)


def least_played(maps, n=10, warning_names=None, now=None):
    """Rarely played maps: fewest 5-Star votes, excluding archives/warnings.

    Anomaly rows (``warning_names``) and legacy 0-vote maps (older than 24
    months or missing from MX) are skipped so the table shows active or newer
    maps that deserve more plays. Ties prefer the better-rated map, then name.
    """
    warning_names = warning_names or set()
    ranked = [m for m in maps
              if (m.get("name") or "") not in warning_names
              and not is_archived_map(m, now=now)]
    ranked.sort(key=lambda m: (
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
    if not prev_by_uid or m.get("_incomplete_votes") or incomplete_star_state(m):
        return "—", "—"
    prev_m = prev_by_uid.get(m["uid"])
    if prev_m is None:
        return f"+{star_votes(m)}", "new"
    if incomplete_star_state(prev_m):
        return "—", "—"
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
            prev_votes = int(prev_m.get("stars_total", 0) or 0)
            dropped = votes - prev_votes
            if dropped < 0:
                issues.append(f"5★ votes dropped by {-dropped} vs baseline")
            prev_avg = float(prev_m.get("stars_avg", 0) or 0)
            if dropped > 0 and prev_votes > 0 and prev_avg > 0 and avg > 0:
                total_n = prev_votes + dropped
                lowest = (prev_votes * prev_avg + dropped * 1.0) / total_n
                highest = (prev_votes * prev_avg + dropped * 5.0) / total_n
                # Ratings are stored to one decimal, so allow a small rounding band.
                if avg < lowest - 0.061 or avg > highest + 0.061:
                    issues.append(
                        f"5★ avg changed {avg - prev_avg:+.2f} with only "
                        f"{dropped} new vote(s) — mathematically impossible")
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
            new_cell, delta_cell = f"{new_votes:+d}", "new"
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
    prev = index_maps_by_uid(prev_snap, "activity baseline", valid_only=True)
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
    first = index_maps_by_uid(snapshots[0]["maps"], "trend baseline", valid_only=True)
    last = index_maps_by_uid(snapshots[-1]["maps"], "trend latest", valid_only=True)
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


def spotlight_cards(maps, prev_by_uid, warning_names=None, period_noun="Moon"):
    """Pick the four editorial highlights shown on the cover page.

    Everything is derived dynamically from 5-Star data: best rated map,
    best hidden gem, fastest climber/active map, and the worst-rated map
    worth fixing. Anomaly-flagged rows are never highlighted.
    """
    warning_names = warning_names or set()
    safe_maps = [m for m in maps if (m.get("name") or "") not in warning_names]
    cards = []

    def meta(m):
        author = (m.get("author") or "").strip() or "Unknown author"
        env = (m.get("env") or "").strip() or "Unknown env"
        return f"{author} · {env}"

    best = top_by_stars(safe_maps, 1)
    if best:
        m = best[0]
        cards.append({
            "key": "leader", "eyebrow": "Podium Leader", "icon": "trophy",
            "name": clean_spaced_name(m.get("name")),
            "meta": meta(m),
            "metric": fmt_r(m.get("stars_avg")),
            "detail": f"{star_votes(m)} 5★ votes · highest rated",
            "env": m.get("env") or "",
        })

    gems = [m for m in safe_maps
            if NEW_MIN_VOTES <= star_votes(m) < MIN_VOTES
            and float(m.get("stars_avg", 0) or 0) >= 3.8]
    gems.sort(key=lambda m: (-(float(m.get("stars_avg", 0) or 0)),
                             star_votes(m),
                             clean_spaced_name(m.get("name")).casefold()))
    if not gems:
        gems = [m for m in safe_maps if 1 <= star_votes(m) < min(MIN_VOTES, 20)
                and float(m.get("stars_avg", 0) or 0) > 0]
        gems.sort(key=lambda m: (-(float(m.get("stars_avg", 0) or 0)),
                                 -star_votes(m)))
    if gems:
        m = gems[0]
        cards.append({
            "key": "gem", "eyebrow": f"Gem of the {period_noun}", "icon": "gem",
            "name": clean_spaced_name(m.get("name")),
            "meta": meta(m),
            "metric": fmt_r(m.get("stars_avg")),
            "detail": f"{star_votes(m)} 5★ votes · hidden gem",
            "env": m.get("env") or "",
        })

    climbers = []
    active = []
    if prev_by_uid:
        for m in safe_maps:
            pm = prev_by_uid.get(m["uid"])
            if not pm:
                continue
            votes = star_votes(m)
            prev_votes = int(pm.get("stars_total", 0) or 0)
            new_votes = votes - prev_votes
            cur_avg = float(m.get("stars_avg", 0) or 0)
            prev_avg = float(pm.get("stars_avg", 0) or 0)
            if new_votes > 0:
                active.append((m, new_votes))
            # Same credibility floor as the Most Improved chart (>= 10 5★ votes).
            if votes >= MIN_TREND_VOTES and cur_avg > 0 and prev_avg > 0:
                delta = cur_avg - prev_avg
                if delta >= 0.05:
                    climbers.append((m, delta, new_votes))
    climbers.sort(key=lambda item: (-item[1], -item[2],
                                    clean_spaced_name(item[0].get("name")).casefold()))
    active.sort(key=lambda item: (-item[1],
                                  clean_spaced_name(item[0].get("name")).casefold()))
    if climbers:
        m, delta, new_votes = climbers[0]
        cards.append({
            "key": "climber", "eyebrow": "Fastest Climber", "icon": "trending",
            "name": clean_spaced_name(m.get("name")),
            "meta": meta(m),
            "metric": f"{delta:+.2f}",
            "detail": f"Δ 5★ · {new_votes:+d} votes · avg {m.get('stars_avg', 0):.1f}/5",
            "env": m.get("env") or "",
        })
    elif active:
        m, new_votes = active[0]
        cards.append({
            "key": "climber", "eyebrow": "Most Active", "icon": "activity",
            "name": clean_spaced_name(m.get("name")),
            "meta": meta(m),
            "metric": f"{new_votes:+d}",
            "detail": f"new 5★ votes · avg {fmt_r(m.get('stars_avg'))}",
            "env": m.get("env") or "",
        })

    fixes = [m for m in safe_maps
             if star_votes(m) >= NEW_MIN_VOTES
             and 0 < float(m.get("stars_avg", 0) or 0) < 3.0]
    fixes.sort(key=lambda m: (float(m.get("stars_avg", 0) or 0),
                              -star_votes(m),
                              clean_spaced_name(m.get("name")).casefold()))
    if not fixes:
        fixes = [m for m in safe_maps if star_votes(m) >= NEW_MIN_VOTES
                 and float(m.get("stars_avg", 0) or 0) > 0]
        fixes.sort(key=lambda m: (float(m.get("stars_avg", 0) or 0),
                                  -star_votes(m)))
    if fixes:
        m = fixes[0]
        cards.append({
            "key": "fix", "eyebrow": "Top Priority Fix", "icon": "alert",
            "name": clean_spaced_name(m.get("name")),
            "meta": meta(m),
            "metric": fmt_r(m.get("stars_avg")),
            "detail": f"{star_votes(m)} 5★ votes · needs attention",
            "env": m.get("env") or "",
        })
    return cards


def maps_in_period(maps, start, end):
    """Maps uploaded inside the half-open [start, end) UTC window."""
    out = []
    for m in maps:
        up = uploaded_date(m)
        if not up:
            continue
        try:
            up_dt = datetime.strptime(up, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if start <= up_dt < end:
            out.append(m)
    return out


def period_creators(maps, new_maps, prev_by_uid, n=8):
    """Top creators of a season/year: new releases, vote growth, avg rating."""
    stats = {}

    def stat(author):
        return stats.setdefault(author, {
            "total": 0, "new": 0, "sum": 0.0, "rated": 0, "gained": 0,
        })

    for m in maps:
        s = stat((m.get("author") or "").strip() or "Unknown")
        s["total"] += 1
        votes = star_votes(m)
        avg = float(m.get("stars_avg", 0) or 0)
        if votes > 0 and avg > 0:
            s["sum"] += avg
            s["rated"] += 1
        pm = prev_by_uid.get(m["uid"]) if prev_by_uid else None
        if pm is not None:
            s["gained"] += max(0, votes - int(pm.get("stars_total", 0) or 0))
    for m in new_maps:
        s = stat((m.get("author") or "").strip() or "Unknown")
        s["new"] += 1
    ranked = []
    for author, s in stats.items():
        avg_text = fmt_r(s["sum"] / s["rated"]) if s["rated"] else "—"
        ranked.append({
            "author": author, "new": s["new"], "total": s["total"],
            "gained": s["gained"], "avg": avg_text,
        })
    ranked.sort(key=lambda r: (-r["new"], -r["gained"], -parse_avg(r["avg"]),
                               -r["total"], r["author"].casefold()))
    return ranked[:n]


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
    unique = index_maps_by_uid(maps, "report input")
    if len(unique) != len(maps) or any(
            m.get("_incomplete_votes") or incomplete_star_state(m) for m in maps):
        print("WARNING: ambiguous UIDs or incomplete 5-Star data; snapshots will not be written",
              file=sys.stderr)
        maps = list(unique.values())
        do_snapshot = False
    period = period_info(cadence, dt) if cadence in ("season", "year") else None
    period_new = (maps_in_period(maps, period["start"], period["end"])
                  if period else [])
    snaps = load_period_history() if period else load_history()
    if do_snapshot:
        append_snapshot(maps)
        if cadence == "full-moon":
            append_full_moon_snapshot(maps)
        elif period:
            append_period_snapshot(maps)
        # include the snapshot just written in this run's analysis
        snaps = load_period_history() if period else load_history()
    ns = len(snaps)

    total_yn_votes = sum(int(m.get("yn_votes", 0) or 0) for m in maps)
    total_star_votes = sum(int(m.get("stars_total", 0) or 0) for m in maps)
    rated = [m for m in maps if (m.get("stars_avg", 0) or 0) > 0]
    avg_star = (sum(m["stars_avg"] for m in rated) / len(rated)) if rated else 0
    rated_yn = [m for m in maps if (m.get("yn_rating", 0) or 0) > 0]
    avg_yn = (sum(m["yn_rating"] for m in rated_yn) / len(rated_yn)) if rated_yn else 0

    if period:
        cadence_word = period["short_label"] if cadence == "year" else period["label"]
        cadence_desc = period["range"]
    elif cadence == "full-moon":
        cadence_word, cadence_desc = "Full Moon", "every full moon"
    elif cadence == "monthly":
        cadence_word, cadence_desc = "Monthly", "~monthly"
    else:
        cadence_word, cadence_desc = "Weekly", "~weekly"
    date_str = dt.strftime("%Y-%m-%d")
    generated = dt.strftime("%Y-%m-%d %H:%M UTC")
    full_moon_date = last_full_moon(dt).strftime("%Y-%m-%d")
    next_full_moon_date = next_full_moon(dt).strftime("%Y-%m-%d")

    model = {
        "cadence": cadence,
        "cadence_word": cadence_word,
        "cadence_desc": cadence_desc,
        "date": date_str,
        "generated": generated,
        "full_moon_date": full_moon_date,
        "next_full_moon_date": next_full_moon_date,
        "phase": phase,
        "period_kind": period["kind"] if period else None,
        "period_key": period["key"] if period else None,
        "period_label": period["label"] if period else cadence_word,
        "period_range": period["range"] if period else "",
        "period_noun": period["noun"] if period else "Moon",
        "theme_key": period["theme"] if period else "default",
        "theme": PERIOD_THEMES[period["theme"]] if period else None,
        "report_emoji": period["emoji"] if period else "🌙",
        "hero_title": period["hero_title"] if period else "Pursuit Maps Report",
        "hero_kicker": (period["kicker"] if period
                        else f"Lunar motorsport editorial · {cadence_word} report"),
        "edition_chip": (period["edition"] if period
                         else f"Full Moon Edition · {date_str}"),
        "highlights_title": (period["highlights"] if period
                             else "This Moon's Highlights"),
        "new_panel_title": (f"New This {period['name']}" if period
                            else "New Since Last Report"),
        "new_section_title": (f"🆕 New This {period['name']}" if period
                              else "🆕 New Since Last Report"),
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
    if period:
        baseline_target = period["start"]
    else:
        target_days = 30 if cadence == "full-moon" else (7 if cadence == "weekly" else 28)
        baseline_target = dt - timedelta(days=target_days)
    baseline = find_baseline_snapshot(snaps, baseline_target)
    if baseline is not None and len(snaps) == 1:
        baseline = None  # only the current snapshot is on file
    baseline_fallback = False
    if period and baseline is not None:
        bts = parse_snapshot_ts(baseline.get("timestamp"))
        if bts is not None and bts > period["start"] + timedelta(hours=1):
            baseline_fallback = True
    prev_snap = baseline["maps"] if baseline else None
    prev_by_uid = index_maps_by_uid(prev_snap, "report baseline") if prev_snap else {}
    model["change_baseline"] = baseline.get("timestamp", "?") if baseline else None
    model["baseline_fallback"] = baseline_fallback
    model["baseline_note"] = ""
    if period and baseline is not None:
        if baseline_fallback:
            model["baseline_note"] = (
                f"Vote history does not reach the start of {period['label']} "
                f"({period['start'].strftime('%Y-%m-%d')}); the oldest available snapshot "
                f"({baseline.get('timestamp', '?')}) is used as the baseline.")
        else:
            model["baseline_note"] = (
                f"Vote movement compares the period baseline "
                f"({baseline.get('timestamp', '?')}) with the latest snapshot.")

    attention_rows, attention_total, attention_authors = map_attention(
        maps, prev_by_uid, dt, limit=12)
    model["attention"] = attention_rows
    model["attention_total"] = attention_total
    model["attention_authors"] = attention_authors[:10]
    rated_pct = share_pct(len(rated), len(maps))
    model["kpis"] = [
        ("Total maps tracked", f"{len(maps)}"),
        ("Maps with a 5-Star rating", f"{len(rated)}"),
        ("Total 5-Star votes cast", f"{total_star_votes:,}"),
        ("Average 5-Star rating", f"{avg_star:.2f}/5"),
        ("Maps needing attention", f"{attention_total}"),
        ("Vote-history snapshots", f"{ns}"),
    ]
    gained_votes = 0
    if prev_by_uid:
        for m in maps:
            pm = prev_by_uid.get(m["uid"])
            if pm is not None:
                gained_votes += max(0, star_votes(m) - int(pm.get("stars_total", 0) or 0))
    if period:
        top_best = model["best"][0] if model["best"] else None
        model["hero_kpis"] = [
            {"label": f"New maps this {period['noun']}", "value": f"{len(period_new)}",
             "sub": f"uploaded since {period['start'].strftime('%b')} {period['start'].day}"},
            {"label": "5★ votes gained",
             "value": f"+{gained_votes}" if baseline else "—",
             "sub": (f"vs baseline {str(baseline.get('timestamp', '?'))[:10]}"
                     if baseline else "no baseline yet")},
            {"label": "Average 5★ rating", "value": f"{avg_star:.2f}/5",
             "sub": f"mean of {len(rated)} rated maps"},
            {"label": "Top 5★ rating",
             "value": top_best[2] if top_best else "—",
             "sub": clip_text(top_best[1], 30) if top_best else "no rated maps"},
            {"label": "Maps needing attention", "value": f"{attention_total}",
             "sub": f"{len(attention_rows)} shown · {share_pct(attention_total, len(maps))} of maps"},
        ]
    else:
        model["hero_kpis"] = [
            {"label": "Total maps tracked", "value": f"{len(maps)}",
             "sub": "in the live sheet"},
            {"label": "5★ rated maps", "value": f"{len(rated)}",
             "sub": f"{rated_pct} of the pool"},
            {"label": "Total 5★ votes", "value": f"{total_star_votes:,}",
             "sub": "across the pool"},
            {"label": "Average 5★ rating", "value": f"{avg_star:.2f}/5",
             "sub": f"mean of {len(rated)} rated maps"},
            {"label": "Maps needing attention", "value": f"{attention_total}",
             "sub": f"{len(attention_rows)} shown · {share_pct(attention_total, len(maps))} of maps"},
        ]
    if period:
        model["kpis"].append((f"New maps this {period['noun']}", str(len(period_new))))
        model["kpis"].append(("5★ votes gained vs baseline",
                              f"+{gained_votes}" if baseline else "—"))
        model["kpis"].append(("Period", f"{period['label']} ({period['range']})"))
    model["avg_star"] = avg_star
    model["total_maps"] = len(maps)
    model["rated_count"] = len(rated)
    model["rated_pct"] = rated_pct
    model["snapshots"] = ns
    model["data_warnings"] = data_warnings(maps, prev_by_uid)
    model["warning_names"] = {w[0] for w in model["data_warnings"]}
    model["scatter_points"] = [
        {"votes": star_votes(m), "avg": float(m.get("stars_avg", 0) or 0),
         "env": m.get("env") or "Unknown",
         "name": clean_spaced_name(m.get("name") or "")}
        for m in maps
        if star_votes(m) > 0 and float(m.get("stars_avg", 0) or 0) > 0
    ]
    model["spotlight"] = spotlight_cards(
        maps, prev_by_uid, warning_names=model["warning_names"],
        period_noun=("Season" if period["kind"] == "season" else "Year")
        if period else "Moon")

    rare_maps = least_played(maps, 10, warning_names=model["warning_names"], now=dt)
    legacy_count = sum(
        1 for m in maps
        if is_archived_map(m, now=dt)
        and (m.get("name") or "") not in model["warning_names"]
    )
    model["rare_legacy_count"] = legacy_count
    model["rare_legacy_note"] = (
        f"Archived / legacy maps excluded (0 votes, older than 24 months or not on MX): "
        f"{legacy_count} {'map' if legacy_count == 1 else 'maps'}."
        if legacy_count else "")
    model["least_played"] = [
        [str(i), m["name"], m.get("author", "") or "—", m.get("env", "") or "—",
         uploaded_date(m) or "—", str(star_votes(m)),
         *change_columns(m, prev_by_uid),
         fmt_r(m.get("stars_avg")), map_vote_status(m), m.get("notes", "") or ""]
        for i, m in enumerate(rare_maps, 1)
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
        model["movers"] = {
            "has": True,
            "improved": improved[:6],
            "declined": declined[:6],
            "range": (f"Baseline {trend_base.get('timestamp', '?')} → "
                      f"latest {trend_latest.get('timestamp', '?')}"),
        }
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
        model["movers"] = {"has": False, "improved": [], "declined": [], "range": ""}
        model["trend"] = {
            "has": False,
            "note": (f"_Time-series not available yet — only **{ns}** snapshot(s) on file "
                     f"(this run just created one)._"),
            "extra": ("Each periodic run appends a snapshot, so this section populates "
                      "automatically as history builds up (a few weeks of runs)."),
        }

    # New maps since last periodic report (or uploaded inside the season/year).
    status_order = {
        "Needs improvement": 0, "No votes yet": 1, "Too few votes": 2,
        "Mixed": 3, "Good, needs plays": 4, "Well received": 5,
    }
    current_uids = {m["uid"] for m in maps}

    def build_new_rows(fresh):
        rows, items, counts = [], [], {}
        for i, m in enumerate(fresh, 1):
            status = map_vote_status(m)
            counts[status] = counts.get(status, 0) + 1
            uploaded = (m.get("uploaded") or "")[:10]
            new_cell, trend_cell = change_columns(m, prev_by_uid)
            rows.append([
                str(i), m["name"], m.get("author", "") or "—",
                m.get("env", "") or "—", uploaded or "—",
                str(star_votes(m)), new_cell, trend_cell,
                fmt_r(m.get("stars_avg")), status,
            ])
            items.append({
                "rank": i, "name": m["name"],
                "author": m.get("author", "") or "—",
                "env": m.get("env", "") or "—",
                "uploaded": uploaded or "—",
                "votes": star_votes(m), "new_cell": new_cell,
                "trend_cell": trend_cell,
                "avg": float(m.get("stars_avg", 0) or 0),
                "status": status,
            })
        summary = " · ".join(
            f"{counts[k]} {k.lower()}"
            for k in sorted(counts, key=lambda k: status_order.get(k, 9))
        )
        return rows, items, counts, summary

    new_section = {"mode": "empty"}
    if period:
        fresh = sorted(period_new, key=lambda m: (
            -(float(m.get("stars_avg", 0) or 0)),
            -star_votes(m),
            (m.get("name") or "").casefold()))
        rows, items, counts, summary = build_new_rows(fresh)
        if fresh:
            period_end_txt = period["range"].split("–")[-1].strip()
            new_section = {
                "mode": "rows",
                "intro": (f"**{len(fresh)}** map(s) added this {period['noun']} "
                          f"({period['start'].strftime('%Y-%m-%d')} – {period_end_txt}): "
                          f"{summary}."),
                "rows": rows,
                "items": items,
                "counts": counts,
                "total": len(fresh),
            }
        else:
            new_section = {
                "mode": "empty",
                "text": f"_No new maps were uploaded this {period['noun']}._",
            }
        baseline_date = period["start"].strftime("%Y-%m-%d")
        prev_uids = set()
    else:
        # Keep the baseline stable across same-day reruns.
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
        if prev_uids and new_uids:
            fresh = [m for m in maps if m["uid"] in new_uids]
            fresh.sort(key=lambda m: (status_order.get(map_vote_status(m), 9),
                                      (m.get("name") or "").casefold()))
            rows, items, counts, summary = build_new_rows(fresh)
            new_section = {
                "mode": "rows",
                "intro": (f"**{len(new_uids)}** map(s) added since the last periodic report "
                          f"({baseline_date or '?'}): {summary}."),
                "rows": rows,
                "items": items,
                "counts": counts,
                "total": len(fresh),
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
    model["period_creators"] = (period_creators(maps, period_new, prev_by_uid)
                                if period else [])
    return model


def render_markdown(m):
    L = []
    if m.get("period_kind"):
        L.append(f"# {m.get('report_emoji', '🌙')} {m.get('hero_title', m['cadence_word'])} — {m['date']}")
        L.append("")
        L.append(f"_Generated {m['generated']} · Period: **{m['period_label']}** "
                 f"({m['period_range']}) · Baseline: {m.get('change_baseline') or '—'} · "
                 f"Moon phase: {m['phase']}_")
        if m.get("baseline_note"):
            L.append("")
            L.append(f"_{m['baseline_note']}_")
    else:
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
    if m.get("rare_legacy_note"):
        L.append(f"_{m['rare_legacy_note']}_")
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

    L.append("## " + m.get("new_section_title", "🆕 New Since Last Report"))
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


ENV_COLORS = {
    "Stadium": "#059669",
    "Canyon": "#ea580c",
    "Lagoon": "#0284c7",
    "Valley": "#ca8a04",
    "Unknown": "#94a3b8",
}

STATUS_PILL_CLASS = {
    "No votes yet": "slate",
    "Too few votes": "cyan",
    "Needs improvement": "rose",
    "Mixed": "amber",
    "Good, needs plays": "cyan",
    "Well received": "emerald",
}

REASON_PILL_CLASS = {
    "Low rating": "rose",
    "Rating falling": "amber",
    "Old and ignored": "slate",
    "Fresh - collecting votes": "cyan",
    "Low votes": "slate",
    "Hidden gem": "emerald",
}

SHORT_REASON = {
    "Low rating": "Low rating",
    "Rating falling": "Falling",
    "Old and ignored": "Old &amp; ignored",
    "Fresh - collecting votes": "Fresh",
    "Low votes": "Low votes",
    "Hidden gem": "Hidden gem",
}

NEW_STATUS_GROUPS = [
    ("Needs fix", ["Needs improvement"], "#e11d48"),
    ("No votes", ["No votes yet"], "#94a3b8"),
    ("Collecting", ["Too few votes", "Mixed", "Good, needs plays"], "#0284c7"),
    ("Good", ["Well received"], "#059669"),
]


def env_color(env):
    return ENV_COLORS.get(str(env or "").strip().title(), ENV_COLORS["Unknown"])


def clip_text(text, limit):
    text = clean_spaced_name(text)
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def parse_avg(value):
    try:
        return float(str(value).split("/")[0])
    except (TypeError, ValueError):
        return 0.0


def svg_star_bar(avg, width=36, height=5):
    """Compact inline 5-Star rating bar with a semantic colour."""
    avg = max(0.0, min(5.0, float(avg or 0)))
    if avg <= 0:
        color = "#94a3b8"
    elif avg < 3.0:
        color = "#e11d48"
    elif avg < 3.8:
        color = "#d97706"
    else:
        color = "#059669"
    fill_w = max(0.0, (avg / 5.0) * width)
    label = f"5★ average {avg:.2f} out of 5"
    return (
        f'<svg class="star-bar" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{label}">'
        f'<title>{label}</title>'
        f'<rect x="0" y="0" width="{width}" height="{height}" rx="{height/2:.1f}" '
        f'fill="var(--line)"/>'
        + (f'<rect x="0" y="0" width="{fill_w:.1f}" height="{height}" '
           f'rx="{height/2:.1f}" fill="{color}"/>' if fill_w > 0 else "")
        + "</svg>"
    )


def svg_moon_phase(size=64):
    """Vector full-moon illustration for the cover hero."""
    return (
        f'<svg width="{size}" height="{size}" viewBox="0 0 80 80" aria-hidden="true">'
        '<defs>'
        '<radialGradient id="moonHalo" cx="50%" cy="50%" r="50%">'
        '<stop offset="0%" stop-color="#c7d2fe" stop-opacity=".62"/>'
        '<stop offset="58%" stop-color="#818cf8" stop-opacity=".22"/>'
        '<stop offset="100%" stop-color="#3730a3" stop-opacity="0"/>'
        '</radialGradient>'
        '<radialGradient id="moonBody" cx="38%" cy="32%" r="78%">'
        '<stop offset="0%" stop-color="#ffffff"/>'
        '<stop offset="65%" stop-color="#e0e7ff"/>'
        '<stop offset="100%" stop-color="#a5b4fc"/>'
        '</radialGradient>'
        '</defs>'
        '<circle cx="40" cy="40" r="38" fill="url(#moonHalo)"/>'
        '<circle cx="40" cy="40" r="23" fill="url(#moonBody)" stroke="#eef2ff" stroke-width=".8"/>'
        '<circle cx="32" cy="31" r="3.4" fill="#c7d2fe" opacity=".7"/>'
        '<circle cx="47" cy="27" r="2.2" fill="#c7d2fe" opacity=".65"/>'
        '<circle cx="49" cy="42" r="3.0" fill="#c7d2fe" opacity=".55"/>'
        '<circle cx="37" cy="45" r="2.0" fill="#c7d2fe" opacity=".6"/>'
        '<circle cx="28" cy="40" r="1.3" fill="#c7d2fe" opacity=".55"/>'
        '<circle cx="15" cy="20" r="1.1" fill="#e0e7ff" opacity=".8"/>'
        '<circle cx="67" cy="24" r="1.3" fill="#e0e7ff" opacity=".75"/>'
        '<circle cx="68" cy="57" r="1.0" fill="#e0e7ff" opacity=".6"/>'
        '<circle cx="12" cy="55" r=".9" fill="#e0e7ff" opacity=".55"/>'
        '</svg>'
    )


def svg_scatter_quadrant(points, width=640, height=340):
    """5-Star votes (log X) vs 5-Star average (Y), coloured by environment."""
    W, H = width, height
    pad_l, pad_r, pad_t, pad_b = 44, 14, 16, 34
    plot_w = W - pad_l - pad_r
    plot_h = H - pad_t - pad_b
    right = pad_l + plot_w
    bottom = pad_t + plot_h

    votes_list = [max(1, int(p.get("votes", 0) or 0)) for p in points]
    max_votes = max(votes_list, default=10)
    log_max = max(2.0, math.log10(max(10, max_votes)))

    def x_of(v):
        return pad_l + (math.log10(max(1.0, float(v))) / log_max) * plot_w

    def y_of(a):
        a = max(1.0, min(5.0, float(a)))
        return pad_t + ((5.0 - a) / 4.0) * plot_h

    x5, x20 = x_of(5), x_of(20)
    y30, y38 = y_of(3.0), y_of(3.8)

    out = [
        f'<svg class="chart scatter-chart" viewBox="0 0 {W} {H}" role="img" '
        f'aria-label="Scatter plot of 5-star votes versus 5-star average rating">'
    ]
    # Quiet zone fills: top-left gems, top-right hall of fame, mid-left
    # unexplored, bottom needs-fix, rest core pool.
    out.append(f'<rect class="zone zone-gem" x="{pad_l}" y="{pad_t}" '
               f'width="{x20-pad_l:.1f}" height="{y38-pad_t:.1f}"/>')
    out.append(f'<rect class="zone zone-hall" x="{x20:.1f}" y="{pad_t}" '
               f'width="{right-x20:.1f}" height="{y38-pad_t:.1f}"/>')
    out.append(f'<rect class="zone zone-rose" x="{pad_l}" y="{y30:.1f}" '
               f'width="{plot_w}" height="{bottom-y30:.1f}"/>')
    out.append(f'<rect class="zone zone-core" x="{pad_l}" y="{y38:.1f}" '
               f'width="{plot_w}" height="{y30-y38:.1f}"/>')
    out.append(f'<rect class="zone zone-cyan" x="{pad_l}" y="{y38:.1f}" '
               f'width="{max(1, x5-pad_l):.1f}" height="{y30-y38:.1f}"/>')

    # Grid + thresholds
    for tick in range(1, 6):
        ty = y_of(tick)
        out.append(f'<line class="grid-line" x1="{pad_l}" y1="{ty:.1f}" '
                   f'x2="{right}" y2="{ty:.1f}"/>')
    out.append(f'<line class="threshold threshold-x5" x1="{x5:.1f}" y1="{pad_t}" '
               f'x2="{x5:.1f}" y2="{bottom}"/>')
    out.append(f'<line class="threshold threshold-x20" x1="{x20:.1f}" y1="{pad_t}" '
               f'x2="{x20:.1f}" y2="{bottom}"/>')
    out.append(f'<line class="threshold threshold-y30" x1="{pad_l}" y1="{y30:.1f}" '
               f'x2="{right}" y2="{y30:.1f}"/>')
    out.append(f'<line class="threshold threshold-y38" x1="{pad_l}" y1="{y38:.1f}" '
               f'x2="{right}" y2="{y38:.1f}"/>')

    # Dots (low vote counts first so established maps sit on top)
    for p in sorted(points, key=lambda item: (item.get("votes", 0), item.get("avg", 0))):
        votes = max(1, int(p.get("votes", 1) or 1))
        avg = float(p.get("avg", 0) or 0)
        if avg <= 0:
            continue
        env = p.get("env") or "Unknown"
        color = env_color(env)
        radius = 2.5 if votes < 20 else 3.1
        out.append(
            f'<circle cx="{x_of(votes):.1f}" cy="{y_of(avg):.1f}" r="{radius}" '
            f'fill="{color}" fill-opacity=".66" stroke="#ffffff" stroke-opacity=".55" '
            f'stroke-width=".55"><title>{esc(p.get("name", ""))} · {votes} votes · '
            f'{avg:.2f}/5 · {esc(env)}</title></circle>'
        )

    # Axes
    out.append(f'<line class="axis-line" x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{bottom}"/>')
    out.append(f'<line class="axis-line" x1="{pad_l}" y1="{bottom}" x2="{right}" y2="{bottom}"/>')
    for tick in range(1, 6):
        out.append(f'<text class="tick-label" x="{pad_l-6}" y="{y_of(tick)+3:.1f}" '
                   f'text-anchor="end">{tick}</text>')
    x_ticks = [1, 5, 20, 100, 500]
    if max_votes > 650:
        x_ticks.append(max_votes)
    for tick in x_ticks:
        tx = x_of(tick)
        anchor = "end" if tick == x_ticks[-1] and tick >= max_votes else "middle"
        out.append(f'<text class="tick-label" x="{tx:.1f}" y="{bottom+13}" '
                   f'text-anchor="{anchor}">{tick}</text>')
    out.append(f'<text class="axis-title" x="{pad_l + plot_w/2:.1f}" y="{H-3}" '
               f'text-anchor="middle">5★ votes (log scale)</text>')
    out.append(f'<text class="axis-title" x="12" y="{pad_t + plot_h/2:.1f}" '
               f'text-anchor="middle" transform="rotate(-90 12 {pad_t + plot_h/2:.1f})">'
               f'5★ average rating</text>')

    # Zone labels drawn last on a quiet backdrop so dots do not swallow them.
    # A rect backdrop (not a text stroke) keeps PDF text extraction single-pass.
    def zone_label(x, y, text, cls, anchor="start", size=8.7):
        width = len(text) * size * 0.56 + 5
        rx = x - 2.5 if anchor == "start" else x - width + 2.5
        out.append(f'<rect class="zone-bg" x="{rx:.1f}" y="{y - size + 0.5:.1f}" '
                   f'width="{width:.1f}" height="{size + 3.2:.1f}" rx="2.2"/>')
        out.append(f'<text class="zone-label {cls}" x="{x:.1f}" y="{y:.1f}" '
                   f'text-anchor="{anchor}" font-size="{size}">{text}</text>')

    zone_label(pad_l + 7, pad_t + 15, "Hidden Gems", "lbl-gem")
    zone_label(pad_l + 7, pad_t + 25, "few votes · high rating", "lbl-sub")
    zone_label(right - 7, pad_t + 15, "Hall of Fame", "lbl-hall", anchor="end")
    zone_label(right - 7, pad_t + 25, "established & loved", "lbl-sub", anchor="end")
    zone_label(pad_l + 7, (y38 + y30) / 2 + 1, "Unexplored", "lbl-cyan")
    zone_label(pad_l + 7, (y38 + y30) / 2 + 11, "under-sampled", "lbl-sub")
    zone_label(pad_l + 7, y30 + 16, "Needs Fix", "lbl-rose")
    zone_label(pad_l + 7, y30 + 26, "below 3.0 average", "lbl-sub")
    zone_label(right - 7, y30 - 4, "Core Pool", "lbl-core", anchor="end")
    out.append("</svg>")
    return "".join(out)


def svg_vertical_hist(items, avg, width=360, height=176):
    """Vertical histogram of 5-Star rating buckets with an average line."""
    if not items:
        return ""
    W, H = width, height
    pad_l, pad_r, pad_t, pad_b = 18, 10, 24, 24
    plot_w = W - pad_l - pad_r
    plot_h = H - pad_t - pad_b
    parsed = []
    for label, count in items:
        try:
            val = float(label)
        except (TypeError, ValueError):
            continue
        if 1.0 <= val <= 5.0:
            parsed.append((val, int(count or 0)))
    if not parsed:
        return ""
    max_count = max((c for _, c in parsed), default=1) or 1
    x_min, x_max = 0.75, 5.25

    def x_of(val):
        return pad_l + ((val - x_min) / (x_max - x_min)) * plot_w

    def y_of(cnt):
        return pad_t + plot_h - (cnt / max_count) * plot_h

    step = plot_w / max(1, len(parsed))
    bar_w = min(21.0, step * 0.62)
    out = [
        f'<svg class="chart hist-chart" viewBox="0 0 {W} {H}" role="img" '
        f'aria-label="Histogram of 5-star rating distribution">'
        '<defs><linearGradient id="histBar" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#6366f1"/><stop offset="100%" stop-color="#4338ca"/>'
        '</linearGradient></defs>'
    ]
    for tick in (0, max_count):
        gy = y_of(tick)
        out.append(f'<line class="grid-line" x1="{pad_l}" y1="{gy:.1f}" '
                   f'x2="{W-pad_r}" y2="{gy:.1f}"/>')
    for val, count in parsed:
        cx = x_of(val)
        if count > 0:
            bar_h = (count / max_count) * plot_h
            by = pad_t + plot_h - bar_h
            out.append(
                f'<rect x="{cx - bar_w/2:.1f}" y="{by:.1f}" width="{bar_w:.1f}" '
                f'height="{bar_h:.1f}" rx="2.2" fill="url(#histBar)">'
                f'<title>{val:.1f}/5 · {count} map(s)</title></rect>'
            )
            out.append(f'<text class="bar-count" x="{cx:.1f}" y="{by-3:.1f}" '
                       f'text-anchor="middle">{count}</text>')
        out.append(f'<text class="tick-label" x="{cx:.1f}" y="{pad_t+plot_h+13}" '
                   f'text-anchor="middle">{val:.1f}</text>')
    if avg and 1.0 <= avg <= 5.0:
        ax = x_of(avg)
        out.append(f'<line class="hist-avg-line" x1="{ax:.1f}" y1="{pad_t-4}" '
                   f'x2="{ax:.1f}" y2="{pad_t+plot_h}"/>')
        anchor = "end" if avg >= 3.55 else "start"
        dx = -4 if anchor == "end" else 4
        out.append(f'<text class="hist-avg-label" x="{ax+dx:.1f}" y="12" '
                   f'text-anchor="{anchor}">avg {avg:.2f}</text>')
    out.append(f'<line class="axis-line" x1="{pad_l}" y1="{pad_t+plot_h}" '
               f'x2="{W-pad_r}" y2="{pad_t+plot_h}"/>')
    out.append("</svg>")
    return "".join(out)


def svg_donut(items, colors=None, size=128, center_label="maps"):
    """Compact donut chart with accessible segment titles."""
    if not items:
        return ""
    palette = colors or ["#059669", "#ea580c", "#0284c7", "#ca8a04", "#94a3b8"]
    total = sum(v for _, v in items) or 1
    cx = cy = size / 2.0
    r = size * 0.36
    sw = size * 0.125
    circ = 2 * math.pi * r
    out = [
        f'<svg class="chart donut-chart" viewBox="0 0 {size} {size}" '
        f'width="{size}" height="{size}" role="img" aria-label="Donut chart">'
    ]
    offset = 0.0
    for i, (label, count) in enumerate(items):
        color = palette[i % len(palette)]
        frac = count / total
        seg = frac * circ
        gap = min(1.7, seg * 0.15) if len(items) > 1 else 0
        dash = max(0.1, seg - gap)
        if len(items) == 1:
            out.append(f'<circle cx="{cx}" cy="{cy}" r="{r:.1f}" fill="none" '
                       f'stroke="{color}" stroke-width="{sw:.1f}"><title>{esc(label)} · '
                       f'{count} ({share_pct(count, total)})</title></circle>')
        else:
            out.append(
                f'<circle cx="{cx}" cy="{cy}" r="{r:.1f}" fill="none" stroke="{color}" '
                f'stroke-width="{sw:.1f}" stroke-dasharray="{dash:.2f} {circ-dash:.2f}" '
                f'stroke-dashoffset="{-offset:.2f}" transform="rotate(-90 {cx} {cy})">'
                f'<title>{esc(label)} · {count} ({share_pct(count, total)})</title></circle>'
            )
        offset += seg
    out.append(f'<text class="donut-value" x="{cx}" y="{cy+1:.1f}" text-anchor="middle">'
               f'{total}</text>')
    out.append(f'<text class="donut-unit" x="{cx}" y="{cy+14:.1f}" text-anchor="middle">'
               f'{esc(center_label)}</text>')
    out.append("</svg>")
    return "".join(out)


def svg_diverging_bar(movers, warning_names=None, width=960):
    """Green improved bars to the right, rose declined bars to the left."""
    warning_names = warning_names or set()
    improved = (movers or {}).get("improved") or []
    declined = (movers or {}).get("declined") or []
    rows = [(e, 1) for e in improved[:5]] + [(e, -1) for e in declined[:5]]
    if not rows:
        return ""
    W = width
    row_h = 19.0
    top = 14.0
    H = int(top + len(rows) * row_h + 22)
    chart_l, chart_r = 268, 800
    mid = (chart_l + chart_r) / 2.0
    half = (chart_r - chart_l) / 2.0
    max_abs = max(abs(float(e.get("delta", 0) or 0)) for e, _ in rows) or 1.0
    out = [
        f'<svg class="chart diverging-chart" viewBox="0 0 {W} {H}" role="img" '
        f'aria-label="Diverging bar chart of most improved and declined maps">'
    ]
    axis_top, axis_bottom = 4, H - 20
    out.append(f'<line class="zero-axis" x1="{mid:.1f}" y1="{axis_top}" '
               f'x2="{mid:.1f}" y2="{axis_bottom}"/>')
    out.append(f'<text class="axis-title" x="{mid:.1f}" y="{H-6}" '
               f'text-anchor="middle">0.00 Δ 5★</text>')
    prev_dir = None
    for i, (entry, direction) in enumerate(rows):
        if prev_dir is not None and direction != prev_dir:
            sep_y = top + i * row_h - 3.0
            out.append(f'<line class="group-sep" x1="0" y1="{sep_y:.1f}" '
                       f'x2="{W}" y2="{sep_y:.1f}"/>')
        prev_dir = direction
        name = entry.get("name") or ""
        pretty = clip_text(name, 40)
        delta = float(entry.get("delta", 0) or 0)
        new_votes = int(entry.get("new_votes", 0) or 0)
        y = top + i * row_h
        bar_w = max(3.0, abs(delta) / max_abs * half)
        if delta >= 0:
            bx, color = mid, "#059669"
        else:
            bx, color = mid - bar_w, "#e11d48"
        flagged = name in warning_names
        title = (f"{clean_spaced_name(name)} · Δ 5★ {delta:+.2f} · "
                 f"{int(entry.get('stars_total', 0) or 0)} votes ({new_votes:+d} new)")
        if flagged:
            title += " · ⚠ check sheet data (see Action Desk)"
        out.append(f'<g class="mover-row"><title>{esc(title)}</title>')
        out.append(f'<text class="mover-name" x="0" y="{y+12:.1f}">{esc(pretty)}</text>')
        out.append(f'<rect x="{bx:.1f}" y="{y+3:.1f}" width="{bar_w:.1f}" '
                   f'height="10" rx="2.2" fill="{color}"/>')
        val_color = "#be123c" if delta < 0 else "#047857"
        prefix = "⚠ " if flagged else ""
        out.append(f'<text class="mover-value" x="815" y="{y+12:.1f}" '
                   f'fill="{val_color}">{prefix}{delta:+.2f} ({new_votes:+d})</text>')
        out.append('</g>')
    # midpoint scale hints
    out.append(f'<line class="grid-line" x1="{mid + half:.1f}" y1="{axis_top}" '
               f'x2="{mid + half:.1f}" y2="{axis_bottom}"/>')
    out.append(f'<line class="grid-line" x1="{mid - half:.1f}" y1="{axis_top}" '
               f'x2="{mid - half:.1f}" y2="{axis_bottom}"/>')
    out.append("</svg>")
    return "".join(out)


REPORT_CSS = """
:root {
  --bg-canvas: #e8eef6;
  --bg-sheet: #f8fafc;
  --bg-card: #ffffff;
  --bg-subtle: #f1f5f9;
  --ink: #0f172a;
  --ink-soft: #334155;
  --muted: #64748b;
  --line: #e2e8f0;
  --line-strong: #cbd5e1;
  --indigo: #3730a3;
  --indigo-bright: #4f46e5;
  --indigo-soft: #eef2ff;
  --emerald: #059669;
  --emerald-ink: #047857;
  --emerald-soft: #d1fae5;
  --rose: #e11d48;
  --rose-ink: #be123c;
  --rose-soft: #ffe4e6;
  --amber: #d97706;
  --amber-ink: #b45309;
  --amber-soft: #fef3c7;
  --cyan: #0284c7;
  --cyan-ink: #0369a1;
  --cyan-soft: #e0f2fe;
  --slate-soft: #f1f5f9;
  --slate-ink: #475569;
  --gold: #ca8a04;
  --silver: #64748b;
  --bronze: #b45309;
  --shadow-card: 0 1px 2px rgba(15, 23, 42, .04);
  --font: "Segoe UI", system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif;
  --mono: "Cascadia Mono", "SFMono-Regular", Consolas, monospace;
}
html[data-theme="dark"] {
  color-scheme: dark;
  --bg-canvas: #060c16;
  --bg-sheet: #0b1422;
  --bg-card: #101c2e;
  --bg-subtle: #162337;
  --ink: #eef4fc;
  --ink-soft: #cbd5e1;
  --muted: #93a4b8;
  --line: #1e2e44;
  --line-strong: #2d415c;
  --indigo: #a5b4fc;
  --indigo-bright: #818cf8;
  --indigo-soft: #1e2548;
  --emerald-ink: #6ee7b7;
  --emerald-soft: #0d2e28;
  --rose-ink: #fda4af;
  --rose-soft: #371622;
  --amber-ink: #fcd34d;
  --amber-soft: #33270f;
  --cyan-ink: #7dd3fc;
  --cyan-soft: #0c2a3f;
  --slate-soft: #1a2839;
  --slate-ink: #cbd5e1;
  --shadow-card: 0 1px 2px rgba(0, 0, 0, .28);
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0;
  font-family: var(--font);
  color: var(--ink);
  background:
    radial-gradient(1100px 520px at 15% -8%, rgba(79, 70, 229, .10), transparent 62%),
    var(--bg-canvas);
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
  font-variant-numeric: tabular-nums;
}
.icon { flex: 0 0 auto; display: block; }
[hidden] { display: none !important; }
.sheets {
  max-width: 1240px;
  margin: 0 auto;
  padding: 28px 20px 48px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 26px;
}
.sheet {
  width: 1122px;
  max-width: 100%;
  min-height: 794px;
  background: var(--bg-sheet);
  color: var(--ink);
  border-radius: 18px;
  box-shadow: 0 20px 55px rgba(15, 23, 42, .14), 0 0 0 1px rgba(15, 23, 42, .05);
  padding: 34px 38px 26px;
  display: flex;
  flex-direction: column;
  gap: 9px;
  position: relative;
  overflow: hidden;
}
.sheet-footer {
  margin-top: auto;
  padding-top: 5px;
  border-top: 1px solid var(--line);
  display: flex;
  justify-content: space-between;
  gap: 12px;
  color: var(--muted);
  font-size: 7.5px;
  letter-spacing: .03em;
  line-height: 1.25;
  flex: 0 0 auto;
}
h1, h2, h3, p { margin: 0; }

/* ── Hero ───────────────────────────────────────────── */
.hero {
  position: relative;
  display: flex;
  align-items: center;
  gap: 13px;
  padding: 11px 16px 11px 14px;
  border-radius: 13px;
  color: #f8fafc;
  background:
    radial-gradient(520px 180px at 88% 6%, rgba(99, 102, 241, .48), transparent 68%),
    radial-gradient(420px 180px at 6% 110%, rgba(56, 189, 248, .18), transparent 70%),
    linear-gradient(135deg, #0b1224 0%, #141f3d 52%, #1e2952 100%);
  box-shadow: 0 6px 18px rgba(15, 23, 42, .16);
  overflow: hidden;
  flex: 0 0 auto;
}
.hero::after {
  content: "";
  position: absolute;
  inset: 0;
  background-image: radial-gradient(rgba(255,255,255,.10) .7px, transparent .8px);
  background-size: 12px 12px;
  opacity: .35;
  pointer-events: none;
}
.hero > * { position: relative; z-index: 1; }
.hero-moon { width: 60px; height: 60px; display: flex; align-items: center; justify-content: center; flex: 0 0 auto; }
.hero-copy { flex: 1; min-width: 0; }
.eyebrow {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: #a5b4fc;
  font-size: 8px;
  font-weight: 750;
  letter-spacing: .13em;
  text-transform: uppercase;
}
.hero h1 {
  margin: 2px 0 3px;
  font-size: 25px;
  line-height: 1.05;
  letter-spacing: -.03em;
  font-weight: 820;
  color: #ffffff;
}
.hero-meta { color: #cbd5e1; font-size: 9px; line-height: 1.35; }
.hero-meta strong { color: #e0e7ff; font-weight: 650; }
.hero-side { display: flex; flex-direction: column; align-items: flex-end; gap: 7px; flex: 0 0 auto; }
.edition-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 8px;
  border-radius: 999px;
  border: 1px solid rgba(165, 180, 252, .35);
  background: rgba(15, 23, 42, .28);
  color: #e0e7ff;
  font-size: 7.5px;
  font-weight: 750;
  letter-spacing: .10em;
  text-transform: uppercase;
  white-space: nowrap;
}
.hero-actions { display: flex; gap: 6px; }
.btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border: 0;
  border-radius: 999px;
  padding: 5px 10px;
  font: inherit;
  font-size: 8px;
  font-weight: 750;
  cursor: pointer;
  white-space: nowrap;
  transition: background .16s ease, transform .16s ease;
}
.btn:hover { transform: translateY(-1px); }
.btn:focus-visible { outline: 2px solid #c7d2fe; outline-offset: 2px; }
.btn-primary { background: #e0e7ff; color: #1e1b4b; }
.btn-primary:hover { background: #ffffff; }
.btn-ghost { background: rgba(255,255,255,.10); color: #e0e7ff; border: 1px solid rgba(255,255,255,.18); }
.btn-ghost:hover { background: rgba(255,255,255,.18); }

/* ── KPI tiles ──────────────────────────────────────── */
.kpi-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 8px; flex: 0 0 auto; }
.kpi {
  background: var(--bg-card);
  border: 1px solid var(--line);
  border-top: 2.5px solid var(--kpi-color, var(--indigo-bright));
  border-radius: 9px;
  padding: 8px 11px 7px;
  box-shadow: var(--shadow-card);
  min-width: 0;
}
.kpi:nth-child(1) { --kpi-color: #94a3b8; }
.kpi:nth-child(2) { --kpi-color: var(--emerald); }
.kpi:nth-child(3) { --kpi-color: var(--indigo-bright); }
.kpi:nth-child(4) { --kpi-color: var(--indigo); }
.kpi:nth-child(5) { --kpi-color: var(--rose); }
.kpi-label {
  color: var(--muted);
  font-size: 7px;
  font-weight: 750;
  letter-spacing: .075em;
  text-transform: uppercase;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.kpi-value {
  margin-top: 4px;
  color: var(--ink);
  font-size: 22px;
  font-weight: 820;
  letter-spacing: -.035em;
  line-height: 1.02;
  font-variant-numeric: tabular-nums;
}
.kpi-sub { margin-top: 3px; color: var(--muted); font-size: 8px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

/* ── Section bars + highlight cards ─────────────────── */
.highlights { display: flex; flex-direction: column; gap: 5px; flex: 0 0 auto; }
.section-bar { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; }
.section-bar h2 {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--ink);
  font-size: 9.5px;
  font-weight: 780;
  letter-spacing: .09em;
  text-transform: uppercase;
}
.section-bar h2 .icon { color: var(--indigo-bright); }
.section-bar .hint { color: var(--muted); font-size: 8px; }
.spot-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }
.spot {
  --accent: var(--indigo-bright);
  --accent-soft: var(--indigo-soft);
  background: var(--bg-card);
  border: 1px solid var(--line);
  border-left: 3px solid var(--accent);
  border-radius: 9px;
  padding: 7px 10px 7px 9px;
  box-shadow: var(--shadow-card);
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.spot-leader { --accent: var(--amber-ink); --accent-soft: var(--amber-soft); }
.spot-gem { --accent: var(--indigo-bright); --accent-soft: var(--indigo-soft); }
.spot-climber { --accent: var(--emerald-ink); --accent-soft: var(--emerald-soft); }
.spot-fix { --accent: var(--rose-ink); --accent-soft: var(--rose-soft); }
.spot-head {
  display: flex;
  align-items: center;
  gap: 5px;
  color: var(--accent);
  font-size: 6.8px;
  font-weight: 800;
  letter-spacing: .085em;
  text-transform: uppercase;
  white-space: nowrap;
}
.spot-icon {
  width: 17px;
  height: 17px;
  border-radius: 5px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--accent-soft);
  color: var(--accent);
  flex: 0 0 auto;
}
.spot-name {
  color: var(--ink);
  font-size: 11px;
  font-weight: 760;
  line-height: 1.18;
  letter-spacing: -.012em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  margin-top: 1px;
}
.spot-meta { color: var(--muted); font-size: 7.6px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.spot-foot { display: flex; align-items: baseline; gap: 6px; margin-top: 3px; min-width: 0; }
.spot-metric {
  color: var(--accent);
  font-size: 15px;
  font-weight: 830;
  letter-spacing: -.025em;
  line-height: 1;
  white-space: nowrap;
}
.spot-detail { color: var(--muted); font-size: 7.4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

/* ── Panels + charts ────────────────────────────────── */
.panel {
  background: var(--bg-card);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 9px 11px 9px;
  box-shadow: var(--shadow-card);
  min-width: 0;
}
.panel-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 5px;
  min-width: 0;
}
.panel-head h3 {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--ink);
  font-size: 10px;
  font-weight: 760;
  letter-spacing: -.005em;
  white-space: nowrap;
}
.panel-head h3 .icon { color: var(--indigo-bright); width: 13px; height: 13px; }
.panel-head .hint { color: var(--muted); font-size: 7.6px; text-align: right; line-height: 1.25; }
.charts-grid {
  display: grid;
  grid-template-columns: 1.43fr 1fr;
  gap: 9px;
  flex: 1;
  min-height: 0;
}
.chart-panel { display: flex; flex-direction: column; min-height: 0; }
.chart-wrap { flex: 1; min-height: 0; display: flex; align-items: center; }
.chart-wrap svg.chart { width: 100%; height: auto; display: block; overflow: visible; }
.right-charts { display: flex; flex-direction: column; gap: 9px; min-height: 0; }
.right-charts .panel { min-height: 0; }
.legend { display: flex; flex-wrap: wrap; align-items: center; gap: 3px 9px; color: var(--muted); font-size: 7.5px; }
.legend .key { display: inline-flex; align-items: center; gap: 3px; white-space: nowrap; }
.legend .swatch { width: 7px; height: 7px; border-radius: 2px; display: inline-block; flex: 0 0 auto; }
.dot { width: 6px; height: 6px; border-radius: 50%; display: inline-block; flex: 0 0 auto; }
.env-tag { display: inline-flex; align-items: center; gap: 3px; white-space: nowrap; }
.env-tag .dot { width: 5px; height: 5px; }

/* SVG chart primitives */
.chart text { font-family: var(--font); }
.chart .zone-gem { fill: var(--amber-soft); opacity: .78; }
.chart .zone-hall { fill: var(--emerald-soft); opacity: .78; }
.chart .zone-rose { fill: var(--rose-soft); opacity: .68; }
.chart .zone-cyan { fill: var(--cyan-soft); opacity: .78; }
.chart .zone-core { fill: var(--slate-soft); opacity: .72; }
.chart .grid-line { stroke: var(--line); stroke-width: .8; }
.chart .threshold { stroke-dasharray: 3 3; stroke-width: 1; }
.chart .threshold-x5 { stroke: var(--cyan); opacity: .55; }
.chart .threshold-x20 { stroke: var(--emerald); opacity: .65; }
.chart .threshold-y30 { stroke: var(--rose); opacity: .5; }
.chart .threshold-y38 { stroke: var(--emerald); opacity: .55; }
.chart .axis-line { stroke: var(--line-strong); stroke-width: 1; }
.chart .zero-axis { stroke: var(--slate-ink); stroke-width: 1; opacity: .75; }
.chart .group-sep { stroke: var(--line); stroke-width: .8; }
.chart .tick-label { fill: var(--muted); font-size: 8px; }
.chart .axis-title { fill: var(--muted); font-size: 8px; font-weight: 600; }
.chart .zone-bg { fill: var(--bg-card); opacity: .55; }
.chart .zone-label { font-weight: 750; }
.chart .lbl-sub { fill: var(--muted); font-size: 7px; font-weight: 550; }
.chart .lbl-gem { fill: var(--amber-ink); }
.chart .lbl-hall { fill: var(--emerald-ink); }
.chart .lbl-cyan { fill: var(--cyan-ink); }
.chart .lbl-rose { fill: var(--rose-ink); }
.chart .lbl-core { fill: var(--muted); font-weight: 650; }
.chart .bar-count { fill: var(--ink-soft); font-size: 7.4px; font-weight: 700; }
.chart .hist-avg-line { stroke: var(--indigo-bright); stroke-width: 1.4; stroke-dasharray: 3.5 2.5; }
.chart .hist-avg-label { fill: var(--indigo-bright); font-size: 7.4px; font-weight: 750; }
.chart .donut-value { fill: var(--ink); font-size: 21px; font-weight: 820; letter-spacing: -.03em; }
.chart .donut-unit { fill: var(--muted); font-size: 7.2px; font-weight: 600; letter-spacing: .05em; text-transform: uppercase; }
.chart .mover-name { fill: var(--ink-soft); font-size: 8.6px; font-weight: 580; }
.chart .mover-value { font-size: 8.5px; font-weight: 750; }
.legend-bars { display: flex; align-items: center; gap: 10px; }
.hist-env-row { display: flex; align-items: center; gap: 10px; }
.donut-legend { display: flex; flex-direction: column; gap: 4px; min-width: 0; flex: 1; }
.donut-legend .leg-row { display: flex; align-items: center; gap: 5px; font-size: 7.7px; color: var(--muted); min-width: 0; }
.donut-legend .leg-row strong { color: var(--ink-soft); font-weight: 650; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.donut-legend .leg-row .leg-val { margin-left: auto; white-space: nowrap; color: var(--ink-soft); font-weight: 650; }

/* ── Generic page header ────────────────────────────── */
.page-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 12px;
  border-bottom: 1px solid var(--line-strong);
  padding-bottom: 6px;
  flex: 0 0 auto;
}
.page-head .kicker {
  margin: 0 0 2px;
  color: var(--indigo-bright);
  font-size: 7.2px;
  font-weight: 800;
  letter-spacing: .14em;
  text-transform: uppercase;
}
.page-head h2 {
  display: flex;
  align-items: center;
  gap: 7px;
  color: var(--ink);
  font-size: 20px;
  font-weight: 820;
  letter-spacing: -.028em;
  line-height: 1.08;
}
.page-head h2 .icon { color: var(--indigo-bright); width: 18px; height: 18px; }
.page-head .sub { margin-top: 3px; color: var(--muted); font-size: 8.6px; line-height: 1.35; }
.head-meta { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; gap: 5px 8px; color: var(--muted); font-size: 8px; text-align: right; }
.head-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border-radius: 999px;
  background: var(--bg-card);
  border: 1px solid var(--line);
  color: var(--ink-soft);
  font-size: 7.6px;
  font-weight: 650;
  white-space: nowrap;
}

/* ── Pills / chips ──────────────────────────────────── */
.pill {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1.5px 6px;
  border-radius: 999px;
  font-size: 7px;
  font-weight: 750;
  line-height: 1.25;
  letter-spacing: .005em;
  white-space: nowrap;
}
.pill.tiny { padding: 1px 5px; font-size: 6.9px; }
.pill.rose { background: var(--rose-soft); color: var(--rose-ink); }
.pill.amber { background: var(--amber-soft); color: var(--amber-ink); }
.pill.emerald { background: var(--emerald-soft); color: var(--emerald-ink); }
.pill.cyan { background: var(--cyan-soft); color: var(--cyan-ink); }
.pill.slate { background: var(--slate-soft); color: var(--slate-ink); }
.delta-chip {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 1.5px 5px;
  border-radius: 5px;
  font-size: 7.4px;
  font-weight: 750;
  line-height: 1.2;
  white-space: nowrap;
}
.delta-chip.neg { background: var(--rose-soft); color: var(--rose-ink); }
.delta-chip.pos { background: var(--emerald-soft); color: var(--emerald-ink); }
.delta-chip.new { background: var(--cyan-soft); color: var(--cyan-ink); }
.delta-chip.flat { background: transparent; color: var(--muted); }

/* ── Tables ─────────────────────────────────────────── */
.data-table { width: 100%; border-collapse: collapse; table-layout: fixed; font-variant-numeric: tabular-nums; }
.data-table th {
  padding: 2.5px 3px;
  text-align: left;
  color: var(--muted);
  font-size: 6.2pt;
  font-weight: 750;
  letter-spacing: .035em;
  text-transform: uppercase;
  line-height: 1.15;
  border-bottom: 1px solid var(--line-strong);
  white-space: normal;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: bottom;
}
.data-table td {
  padding: 2.4px 3px;
  border-bottom: 1px solid var(--line);
  color: var(--ink-soft);
  font-size: 6.9pt;
  line-height: 1.22;
  vertical-align: middle;
  overflow: hidden;
}
.data-table tbody tr:last-child td { border-bottom: 0; }
.data-table tbody tr:hover td { background: color-mix(in srgb, var(--indigo-bright) 6%, transparent); }
.data-table .num { text-align: right; white-space: nowrap; }
.data-table .center { text-align: center; }
.data-table th.num { text-align: right; }
.map-name-cell { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--ink); font-weight: 620; }
.muted-cell { color: var(--muted); }
.author-cell { color: var(--muted); font-size: 6.6pt; }
.avg-inline { display: inline-flex; align-items: center; gap: 3px; white-space: nowrap; font-weight: 650; color: var(--ink-soft); }
.avg-inline .star-bar { flex: 0 0 auto; display: block; }
.rank-num { color: var(--muted); font-size: 6.6pt; text-align: right; }

/* ── Page 2: Action desk ────────────────────────────── */
.warning-bar {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 6px 9px;
  border: 1px solid color-mix(in srgb, var(--rose) 28%, var(--line));
  background: color-mix(in srgb, var(--rose-soft) 72%, var(--bg-card));
  border-radius: 8px;
  flex: 0 0 auto;
}
.warning-icon { color: var(--rose-ink); margin-top: 1px; flex: 0 0 auto; }
.warning-body { flex: 1; min-width: 0; }
.warning-title { display: flex; align-items: baseline; gap: 6px; color: var(--rose-ink); font-size: 8.2px; font-weight: 780; letter-spacing: .02em; margin-bottom: 3px; }
.warning-title span { color: var(--muted); font-weight: 550; font-size: 7.4px; letter-spacing: 0; }
.warning-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 2px 14px; }
.warning-item { display: flex; gap: 4px; font-size: 7.4px; line-height: 1.3; color: var(--ink-soft); min-width: 0; }
.warning-item strong { color: var(--ink); font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 42%; flex: 0 0 auto; }
.warning-item span { color: var(--ink-soft); overflow: hidden; text-overflow: ellipsis; display: -webkit-box; -webkit-line-clamp: 1; -webkit-box-orient: vertical; }
.att-toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; flex: 0 0 auto; }
.filter-pills { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.filter-pill {
  border: 1px solid var(--line);
  background: var(--bg-card);
  color: var(--ink-soft);
  border-radius: 999px;
  padding: 3px 7px;
  font: inherit;
  font-size: 7.4px;
  font-weight: 650;
  cursor: pointer;
  white-space: nowrap;
  line-height: 1.2;
}
.filter-pill span { color: var(--muted); margin-left: 2px; font-weight: 550; }
.filter-pill:hover { border-color: var(--line-strong); }
.filter-pill.active { background: var(--indigo-bright); border-color: var(--indigo-bright); color: #ffffff; }
.filter-pill.active span { color: #e0e7ff; }
.att-search {
  border: 1px solid var(--line);
  background: var(--bg-card);
  color: var(--ink);
  border-radius: 999px;
  padding: 4px 10px;
  font: inherit;
  font-size: 7.8px;
  width: 190px;
  min-width: 120px;
  outline: none;
}
.att-search:focus { border-color: var(--indigo-bright); box-shadow: 0 0 0 2px var(--indigo-soft); }
.filter-status { color: var(--muted); font-size: 7.6px; margin-left: auto; white-space: nowrap; }
.attention-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; align-items: start; }
.attention-col { min-width: 0; overflow: hidden; }
.attention-table td { padding-top: 1.25px; padding-bottom: 1.25px; }
.attention-table th { padding-top: 2px; padding-bottom: 2px; }
.attention-table .reason-cell { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.attention-table .notes-cell { overflow: hidden; }
.attention-table .notes-cell .map-name-cell { color: var(--muted); font-weight: 500; }
.attention-table .delta-cell { text-align: right; white-space: nowrap; }
.attention-table .vote-cell { white-space: nowrap; }
.vote-new { margin-left: 2.5px; font-size: 6.2pt; font-weight: 750; letter-spacing: -.01em; }
.vote-new.pos { color: var(--emerald-ink); }
.vote-new.neg { color: var(--rose-ink); }
.vote-new.flat { color: var(--muted); }
.authors-panel { flex: 0 0 auto; }
.authors-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 2px 16px; }
.author-row {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  padding: 1.2px 0;
  border-bottom: 1px dashed var(--line);
  font-size: 7.5px;
}
.author-name { color: var(--ink); font-weight: 700; min-width: 70px; max-width: 95px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.author-total { color: var(--muted); font-size: 7px; margin-right: auto; white-space: nowrap; }
.author-avg { color: var(--muted); font-size: 7.2px; white-space: nowrap; margin-left: auto; }
.empty-note {
  display: flex; align-items: center; justify-content: center; gap: 7px;
  padding: 14px 10px; color: var(--muted); font-size: 8.2px; text-align: center;
  border: 1px dashed var(--line-strong); border-radius: 8px; background: var(--bg-subtle);
}
.empty-note .icon { color: var(--indigo-bright); }

/* ── Page 3: Movers / new / active ──────────────────── */
.movers-panel { flex: 0 0 auto; }
.movers-panel .chart-wrap { align-items: stretch; }
.diverging-chart { width: 100%; height: auto; }
.legend-bars .swatch { width: 9px; height: 7px; border-radius: 2px; }
.stack-bar { display: flex; width: 100%; height: 11px; border-radius: 999px; overflow: hidden; background: var(--bg-subtle); border: 1px solid var(--line); }
.stack-seg { height: 100%; min-width: 2px; }
.stack-legend { display: flex; flex-wrap: wrap; align-items: center; gap: 3px 12px; margin: 4px 0 5px; color: var(--muted); font-size: 7.6px; }
.stack-legend .key { display: inline-flex; align-items: center; gap: 4px; }
.stack-legend .swatch { width: 7px; height: 7px; border-radius: 2px; display: inline-block; }
.stack-legend strong { color: var(--ink-soft); font-weight: 700; }
.new-table td { padding-top: 2px; padding-bottom: 2px; }
.new-table th { padding-top: 2px; padding-bottom: 2px; }
.new-empty { display: flex; align-items: center; gap: 9px; padding: 9px 11px; border: 1px dashed var(--line-strong); border-radius: 8px; background: var(--bg-subtle); }
.new-empty-icon { width: 28px; height: 28px; border-radius: 8px; display: flex; align-items: center; justify-content: center; background: var(--indigo-soft); color: var(--indigo-bright); flex: 0 0 auto; }
.new-empty-text { color: var(--ink-soft); font-size: 8.4px; line-height: 1.35; }
.new-empty-text small { display: block; color: var(--muted); font-size: 7.4px; margin-top: 1px; }
.active-panel { flex: 1; min-height: 0; }
.active-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 4px 16px; }
.active-item { padding: 2px 0; border-bottom: 1px dashed var(--line); min-width: 0; }
.active-top { display: flex; align-items: center; gap: 5px; min-width: 0; }
.active-rank {
  width: 14px; height: 14px; border-radius: 50%;
  display: inline-flex; align-items: center; justify-content: center;
  background: var(--indigo-soft); color: var(--indigo);
  font-size: 6.4px; font-weight: 800; flex: 0 0 auto;
}
.active-name { color: var(--ink); font-size: 8px; font-weight: 650; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; min-width: 0; }
.active-growth { color: var(--emerald-ink); background: var(--emerald-soft); border-radius: 5px; padding: 1px 4px; font-size: 7.2px; font-weight: 780; white-space: nowrap; }
.active-bottom { display: flex; align-items: center; gap: 6px; margin-top: 1px; padding-left: 19px; }
.active-meta { color: var(--muted); font-size: 7px; white-space: nowrap; }
.active-bar { flex: 1; height: 4px; border-radius: 999px; background: var(--line); overflow: hidden; }
.active-bar span { display: block; height: 100%; border-radius: 999px; background: var(--emerald); }

/* ── Page 4: Hall of fame & architecture ────────────── */
.hof-grid { display: grid; grid-template-columns: 1.18fr 1fr; gap: 9px; flex: 0 0 auto; }
.podium-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 7px; margin-bottom: 6px; }
.podium-card {
  border: 1px solid var(--line);
  border-top: 3px solid var(--medal-color, var(--gold));
  border-radius: 9px;
  padding: 6px 8px 7px;
  background: var(--bg-card);
  box-shadow: var(--shadow-card);
  min-width: 0;
}
.podium-1 { --medal-color: #ca8a04; --medal-soft: var(--amber-soft); --medal-ink: var(--amber-ink); }
.podium-2 { --medal-color: #64748b; --medal-soft: var(--slate-soft); --medal-ink: var(--slate-ink); }
.podium-3 { --medal-color: #b45309; --medal-soft: #ffedd5; --medal-ink: #9a3412; }
html[data-theme="dark"] .podium-3 { --medal-soft: #33200f; --medal-ink: #fdba74; }
.podium-top { display: flex; align-items: center; justify-content: space-between; gap: 5px; margin-bottom: 3px; }
.medal {
  display: inline-flex; align-items: center; justify-content: center;
  width: 20px; height: 20px; border-radius: 50%;
  background: var(--medal-soft); color: var(--medal-ink);
  font-size: 8.5px; font-weight: 820;
}
.podium-label { color: var(--medal-ink); font-size: 6.4px; font-weight: 800; letter-spacing: .10em; text-transform: uppercase; }
.podium-name { color: var(--ink); font-size: 9px; font-weight: 700; line-height: 1.18; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-bottom: 3px; }
.podium-foot { display: flex; align-items: baseline; gap: 5px; margin-bottom: 4px; }
.podium-avg { color: var(--ink); font-size: 15px; font-weight: 830; letter-spacing: -.025em; line-height: 1; }
.podium-votes { color: var(--muted); font-size: 7px; white-space: nowrap; }
.compact-table td { padding-top: 2.1px; padding-bottom: 2.1px; }
.compact-table th { padding-top: 2px; padding-bottom: 2px; }
.pop-list { display: flex; flex-direction: column; }
.pop-row { display: flex; align-items: center; gap: 6px; padding: 2.4px 0; border-bottom: 1px solid var(--line); min-width: 0; }
.pop-row:last-child { border-bottom: 0; }
.pop-rank { width: 15px; color: var(--muted); font-size: 6.8px; font-weight: 700; text-align: right; flex: 0 0 auto; }
.pop-main { flex: 1; min-width: 0; }
.pop-name { color: var(--ink-soft); font-size: 8px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pop-bar { height: 3px; border-radius: 999px; background: var(--line); overflow: hidden; margin-top: 2px; }
.pop-bar span { display: block; height: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--indigo-bright), #818cf8); }
.pop-votes { width: 30px; text-align: right; color: var(--ink); font-size: 7.6px; font-weight: 700; white-space: nowrap; flex: 0 0 auto; }
.pop-avg { width: 36px; text-align: right; color: var(--muted); font-size: 7.2px; white-space: nowrap; flex: 0 0 auto; }
.arch-grid { display: grid; grid-template-columns: 1.15fr 1fr; gap: 9px; flex: 1; min-height: 0; }
.mode-box { display: flex; align-items: center; gap: 8px; min-width: 0; }
.mode-box .donut-chart { flex: 0 0 auto; }
.arch-panel { display: flex; flex-direction: column; min-height: 0; }
.arch-subhead { color: var(--muted); font-size: 7px; font-weight: 750; letter-spacing: .075em; text-transform: uppercase; margin-bottom: 4px; }
.author-bars { display: flex; flex-direction: column; gap: 2.5px; min-width: 0; }
.author-bar-row { display: flex; align-items: center; gap: 5px; min-width: 0; }
.author-bar-name { width: 74px; flex: 0 0 auto; color: var(--ink-soft); font-size: 7.2px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; text-align: right; }
.author-bar-track { flex: 1; height: 6px; border-radius: 999px; background: var(--bg-subtle); overflow: hidden; min-width: 20px; }
.author-bar-fill { display: block; height: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--indigo-bright), #818cf8); }
.author-bar-val { width: 22px; color: var(--muted); font-size: 7px; text-align: right; white-space: nowrap; flex: 0 0 auto; }
.author-bar-val.creator-val { width: 44px; }
.rare-panel { display: flex; flex-direction: column; min-height: 0; }
.warn-flag { color: var(--rose-ink); font-weight: 800; margin-right: 2px; }
.yn-strip {
  display: flex;
  align-items: center;
  gap: 10px 16px;
  flex-wrap: wrap;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px dashed var(--line-strong);
  background: color-mix(in srgb, var(--bg-subtle) 75%, transparent);
  color: var(--muted);
  font-size: 7.6px;
  flex: 0 0 auto;
}
.yn-title { display: inline-flex; align-items: center; gap: 5px; color: var(--ink-soft); font-weight: 750; white-space: nowrap; }
.yn-title .icon { color: var(--emerald); width: 12px; height: 12px; }
.yn-title small { color: var(--muted); font-weight: 500; font-size: 7.2px; }
.yn-metrics { display: flex; flex-wrap: wrap; gap: 4px 12px; }
.yn-metrics strong { color: var(--ink-soft); font-weight: 700; }
.yn-favs { display: flex; flex-wrap: wrap; gap: 4px 9px; margin-left: auto; }
.yn-favs span { white-space: nowrap; }
.yn-favs b { color: var(--ink-soft); font-weight: 650; }

/* ── Screen-only helper ─────────────────────────────── */
.no-print { }
@media screen and (max-width: 900px) {
  .sheets { padding: 14px 10px 30px; gap: 18px; }
  .sheet { padding: 20px 18px 18px; }
  .kpi-grid, .spot-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .charts-grid, .hof-grid, .arch-grid, .attention-grid, .authors-grid, .active-grid { grid-template-columns: 1fr; }
  .warning-grid { grid-template-columns: 1fr; }
  .hero { flex-wrap: wrap; }
  .hero-side { align-items: flex-start; width: 100%; flex-direction: row; justify-content: space-between; }
}

@media print {
  @page { size: A4 landscape; margin: 9mm 10mm 12mm; }
  html, html[data-theme="dark"], html[data-theme="light"] {
    color-scheme: light;
    --bg-canvas: #ffffff;
    --bg-sheet: #f8fafc;
    --bg-card: #ffffff;
    --bg-subtle: #f1f5f9;
    --ink: #0f172a;
    --ink-soft: #334155;
    --muted: #64748b;
    --line: #e2e8f0;
    --line-strong: #cbd5e1;
    --indigo: #3730a3;
    --indigo-bright: #4f46e5;
    --indigo-soft: #eef2ff;
    --emerald: #059669;
    --emerald-ink: #047857;
    --emerald-soft: #d1fae5;
    --rose: #e11d48;
    --rose-ink: #be123c;
    --rose-soft: #ffe4e6;
    --amber: #d97706;
    --amber-ink: #b45309;
    --amber-soft: #fef3c7;
    --cyan: #0284c7;
    --cyan-ink: #0369a1;
    --cyan-soft: #e0f2fe;
    --slate-soft: #f1f5f9;
    --slate-ink: #475569;
    --shadow-card: none;
  }
  html, body {
    width: auto;
    height: auto;
    overflow: visible;
    background: #ffffff !important;
    -webkit-print-color-adjust: exact !important;
    print-color-adjust: exact !important;
  }
  .sheets { display: block; max-width: none; margin: 0; padding: 0; }
  .sheet {
    width: 277mm;
    height: 189mm;
    min-height: 0;
    max-width: none;
    margin: 0;
    padding: 0;
    border-radius: 0;
    box-shadow: none;
    overflow: hidden;
    background: var(--bg-sheet);
    break-after: page;
    page-break-after: always;
  }
  .sheet:last-child { break-after: auto; page-break-after: auto; }
  .no-print, .att-toolbar, .hero-actions { display: none !important; }
  .sheet * { -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; }
  .data-table tbody tr:hover td { background: transparent; }
  .panel, .kpi, .spot, .podium-card { box-shadow: none; }
}
"""


def render_html(m):
    """Render the interactive HTML edition and print-ready 4-sheet magazine."""
    parts = []
    parts.append("<!doctype html>")
    parts.append(f'<html lang="en" data-theme="light" data-period="{esc(m.get("theme_key", "default"))}"><head><meta charset="utf-8">')
    parts.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    title = (f"{m['hero_title']} — {m['date']}" if m.get("period_kind")
             else f"{m['cadence_word']} Pursuit Maps Report — {m['date']}")
    parts.append(f"<title>{esc(title)}</title>")
    parts.append(f"<style>{REPORT_CSS}</style>")
    theme = m.get("theme")
    if theme:
        theme_css = (
            ":root, html[data-theme=\"dark\"] {"
            f"--indigo: {theme['accent']}; --indigo-bright: {theme['bright']}; "
            f"--indigo-soft: {theme['soft']}; --period-chip: {theme['chip']}; }}"
            ".hero { background:"
            f"radial-gradient(520px 180px at 88% 6%, {theme['glow']}, transparent 68%), "
            "radial-gradient(420px 180px at 6% 110%, rgba(255,255,255,.10), transparent 70%), "
            f"{theme['hero']}; }}"
            ".eyebrow { color: var(--period-chip); }"
            ".edition-chip { border-color: color-mix(in srgb, var(--period-chip) 45%, transparent); "
            "color: var(--period-chip); }"
        )
        parts.append(f"<style>{theme_css}</style>")
    parts.append('</head><body><div class="sheets">')

    cadence_word = m.get("cadence_word", "Weekly")
    full_moon_date = m.get("full_moon_date", "")
    next_full_moon_date = m.get("next_full_moon_date", "")
    date_str = m.get("date", "")
    generated = m.get("generated", "")
    sheet_count = 4
    is_period = bool(m.get("period_kind"))
    footer_label = (f"Pursuit Maps · {m.get('period_label', cadence_word)} Report "
                    f"({m.get('period_range', '')}) · generated {generated}"
                    if is_period else
                    f"Pursuit Maps · {cadence_word} Report ({full_moon_date}) · generated {generated}")

    def sheet_start(index, extra_class=""):
        cls = f"sheet {extra_class}".strip()
        return f'<section class="{cls}" aria-label="Report page {index} of {sheet_count}">'

    def sheet_footer(index):
        return (
            '<footer class="sheet-footer">'
            f'<span>{esc(footer_label)}</span>'
            f'<span>Page {index} of {sheet_count}</span>'
            '</footer>'
        )

    def page_head(kicker, title, subtitle, icon_name, meta_html=""):
        return (
            '<header class="page-head"><div>'
            f'<p class="kicker">{esc(kicker)}</p>'
            f'<h2>{svg_icon(icon_name, 18)}<span>{esc(title)}</span></h2>'
            f'<p class="sub">{subtitle}</p>'
            '</div>'
            f'<div class="head-meta">{meta_html}</div>'
            '</header>'
        )

    # ── Sheet 1: Cover + hero + KPI + spotlight + main charts ───────────────
    parts.append(sheet_start(1, "cover-sheet"))
    if is_period:
        hero_meta_html = (f"<strong>Period {esc(m.get('period_range', ''))}</strong> <span>·</span> "
                          f"Baseline <strong>{esc(str(m.get('change_baseline') or '—'))}</strong> "
                          f"<span>·</span> Generated {esc(generated)} <span>·</span> "
                          f"Moon phase: {esc(m.get('phase', ''))}")
    else:
        hero_meta_html = (f"<strong>Full moon {esc(full_moon_date)}</strong> <span>→</span> next full moon "
                          f"<strong>{esc(next_full_moon_date)}</strong> <span>·</span> Generated {esc(generated)} "
                          f"<span>·</span> Moon phase: {esc(m.get('phase', ''))}")
    parts.append(f"""
<header class="hero">
  <div class="hero-moon">{svg_moon_phase(60)}</div>
  <div class="hero-copy">
    <p class="eyebrow">{svg_icon('moon', 12)}<span>{esc(m.get('hero_kicker', f'Lunar motorsport editorial · {cadence_word} report'))}</span></p>
    <h1>{esc(m.get('hero_title', 'Pursuit Maps Report'))}</h1>
    <p class="hero-meta">{hero_meta_html}</p>
  </div>
  <div class="hero-side">
    <span class="edition-chip">{svg_icon('sparkles', 11)}<span>{esc(m.get('edition_chip', f'Full Moon Edition · {date_str}'))}</span></span>
    <div class="hero-actions">
      <button class="btn btn-ghost no-print" id="theme-toggle" type="button" aria-label="Toggle light and dark mode">{svg_icon('moon', 12)}<span>Light / Dark</span></button>
      <button class="btn btn-primary no-print" type="button" onclick="window.print()">{svg_icon('printer', 12)}<span>Save as PDF</span></button>
    </div>
  </div>
</header>""")

    parts.append('<section class="kpi-grid" aria-label="5-Star snapshot">')
    for tile in m.get("hero_kpis", []):
        parts.append(
            '<div class="kpi">'
            f'<div class="kpi-label">{esc(tile["label"])}</div>'
            f'<div class="kpi-value">{esc(tile["value"])}</div>'
            f'<div class="kpi-sub">{esc(tile["sub"])}</div>'
            '</div>'
        )
    parts.append("</section>")

    spot_cards = []
    for card in m.get("spotlight", []):
        env = card.get("env") or ""
        env_dot = (f'<span class="dot" style="background:{env_color(env)}"></span>'
                   if env else "")
        spot_cards.append(
            f'<article class="spot spot-{esc(card.get("key", "leader"))}">'
            '<div class="spot-head">'
            f'<span class="spot-icon">{svg_icon(card.get("icon", "star"), 11)}</span>'
            f'<span>{esc(card.get("eyebrow", ""))}</span>'
            '</div>'
            f'<div class="spot-name" title="{esc(card.get("name", ""))}">{esc(card.get("name", ""))}</div>'
            f'<div class="spot-meta">{env_dot}{esc(card.get("meta", ""))}</div>'
            '<div class="spot-foot">'
            f'<span class="spot-metric">{esc(card.get("metric", ""))}</span>'
            f'<span class="spot-detail" title="{esc(card.get("detail", ""))}">{esc(card.get("detail", ""))}</span>'
            '</div></article>'
        )
    highlights_title = m.get("highlights_title") or "This Moon's Highlights"
    parts.append('<section class="highlights">'
                 '<div class="section-bar"><h2>' + svg_icon('sparkles', 12) +
                 f'<span>{esc(highlights_title)}</span></h2>'
                 '<span class="hint">Four editorial picks computed live from 5★ data</span></div>'
                 f'<div class="spot-grid">{"".join(spot_cards)}</div></section>')

    # Main charts
    env_items = m.get("env_items", [])
    env_legend = "".join(
        f'<span class="key"><span class="dot" style="background:{env_color(label)}"></span>'
        f'{esc(label or "Unknown")} <b>{count}</b></span>'
        for label, count in env_items
    )
    scatter = svg_scatter_quadrant(m.get("scatter_points", []), width=640, height=340)
    hist = svg_vertical_hist(m.get("hist_items", []), float(m.get("avg_star", 0) or 0), width=360, height=176)
    env_donut = svg_donut(env_items, colors=[env_color(label) for label, _ in env_items],
                          size=122, center_label="maps")
    env_total = sum(c for _, c in env_items) or 1
    env_donut_legend = "".join(
        f'<div class="leg-row"><span class="dot" style="background:{env_color(label)}"></span>'
        f'<strong>{esc(label or "Unknown")}</strong>'
        f'<span class="leg-val">{count} · {share_pct(count, env_total)}</span></div>'
        for label, count in env_items
    )
    avg_star = float(m.get("avg_star", 0) or 0)
    parts.append(f"""
<div class="charts-grid">
  <section class="panel chart-panel">
    <div class="panel-head">
      <h3>{svg_icon('target', 13)}<span>The Pool at a Glance</span></h3>
      <span class="hint">Every rated map · 5★ votes vs 5★ average</span>
    </div>
    <div class="chart-wrap">{scatter}</div>
    <div class="legend">{env_legend}</div>
  </section>
  <div class="right-charts">
    <section class="panel chart-panel">
      <div class="panel-head">
        <h3>{svg_icon('chart', 13)}<span>5★ Rating Distribution</span></h3>
        <span class="hint">Mean <b>{avg_star:.2f}/5</b> · dashed line</span>
      </div>
      <div class="chart-wrap">{hist}</div>
    </section>
    <section class="panel chart-panel">
      <div class="panel-head">
        <h3>{svg_icon('globe', 13)}<span>Environments</span></h3>
        <span class="hint">{env_total} maps</span>
      </div>
      <div class="hist-env-row">
        {env_donut}
        <div class="donut-legend">{env_donut_legend}</div>
      </div>
    </section>
  </div>
</div>""")
    parts.append(sheet_footer(1))
    parts.append("</section>")

    # ── Sheet 2: Action Desk ────────────────────────────────────────────────
    all_attention_rows = m.get("attention", [])
    attention_rows = all_attention_rows
    if is_period and len(attention_rows) > 40:
        # Keep the seasonal/yearly Action Desk on one printed page; the full
        # list stays in the Markdown edition.
        attention_rows = attention_rows[:40]
    attention_total = m.get("attention_total", len(attention_rows))
    parts.append(sheet_start(2, "action-sheet"))
    sub = ("Only 5★ ratings count · low rating, falling rating, few votes, old &amp; ignored, "
           "fresh maps and hidden gems")
    if attention_total > len(attention_rows):
        if len(all_attention_rows) > len(attention_rows):
            sub += (f" · showing top {len(attention_rows)} of {attention_total} "
                    "(full list in Markdown)")
        else:
            sub += f" · showing {len(attention_rows)} of {attention_total} (up to 12 per reason)"
    meta_html = (f'<span class="head-chip">{svg_icon("alert", 11)} {attention_total} maps flagged</span>'
                 f'<span class="head-chip">{len(attention_rows)} in this edition</span>')
    parts.append(page_head("02 · Action Desk", "Maps That Need Attention", sub, "sparkles", meta_html))

    warnings = m.get("data_warnings") or []
    if warnings:
        warn_items = "".join(
            f'<div class="warning-item" title="{esc(name)} — {esc(issue)}">'
            f'<strong>{esc(clean_spaced_name(name))}</strong><span>{esc(issue)}</span></div>'
            for name, issue in warnings
        )
        parts.append(
            '<div class="warning-bar">'
            f'<span class="warning-icon">{svg_icon("alert", 15)}</span>'
            '<div class="warning-body">'
            '<div class="warning-title">Data Integrity Warnings <span>Stored sheet values look inconsistent — verify before acting on them.</span></div>'
            f'<div class="warning-grid">{warn_items}</div>'
            '</div></div>'
        )

    if attention_rows:
        reason_counts = {}
        for row in attention_rows:
            for r in [x.strip() for x in str(row[9] or "").split(";") if x.strip()]:
                reason_counts[r] = reason_counts.get(r, 0) + 1
        pill_buttons = [f'<button class="filter-pill active" type="button" data-filter="all">All <span>{len(attention_rows)}</span></button>']
        for reason in REASON_PILL_CLASS:
            if reason in reason_counts:
                short = SHORT_REASON.get(reason, reason)
                pill_buttons.append(
                    f'<button class="filter-pill" type="button" data-filter="{esc(reason)}">'
                    f'{short} <span>{reason_counts[reason]}</span></button>'
                )
        parts.append(
            '<div class="att-toolbar no-print">'
            f'<div class="filter-pills">{"".join(pill_buttons)}</div>'
            '<input class="att-search" id="att-search" type="search" '
            'placeholder="Search map, author, environment…" aria-label="Search maps needing attention">'
            f'<span class="filter-status" id="att-filter-status">{len(attention_rows)} of {len(attention_rows)} shown</span>'
            '</div>'
        )

        show_attention_notes = any((row[10] or "").strip() for row in attention_rows)

        def attention_table(rows_subset):
            out = ['<div class="table-wrap attention-col"><table class="data-table attention-table">']
            if show_attention_notes:
                out.append('<colgroup><col style="width:4%"><col style="width:28.5%"><col style="width:9.5%">'
                           '<col style="width:8.5%"><col style="width:9%"><col style="width:12.5%">'
                           '<col style="width:7%"><col style="width:10%"><col style="width:11%"></colgroup>')
                out.append('<thead><tr><th class="num">#</th><th>Map</th><th>Author</th><th>Env</th>'
                           '<th class="num">5★ Votes</th><th class="num">5★ Avg</th>'
                           '<th class="num">Δ 5★</th><th>Reason</th><th>Notes</th></tr></thead><tbody>')
            else:
                out.append('<colgroup><col style="width:4%"><col style="width:34.5%"><col style="width:10.5%">'
                           '<col style="width:9%"><col style="width:9.5%">'
                           '<col style="width:13.5%"><col style="width:7.5%"><col style="width:11.5%"></colgroup>')
                out.append('<thead><tr><th class="num">#</th><th>Map</th><th>Author</th><th>Env</th>'
                           '<th class="num">5★ Votes</th><th class="num">5★ Avg</th>'
                           '<th class="num">Δ 5★</th><th>Reason</th></tr></thead><tbody>')
            for row in rows_subset:
                rank, name, author, env, votes, new_v, avg, delta, uploaded, reason, notes = row
                pretty = clean_spaced_name(name)
                reasons = [r.strip() for r in str(reason or "").split(";") if r.strip()]
                pills = "".join(
                    f'<span class="pill tiny {REASON_PILL_CLASS.get(r, "slate")}" title="{esc(r)}">'
                    f'{SHORT_REASON.get(r, esc(r))}</span>'
                    for r in reasons
                )
                reason_attr = "; ".join(reasons)
                search_attr = f"{pretty} {author} {env} {reason_attr} {notes or ''}".lower()
                avg_val = parse_avg(avg)
                delta_text = str(delta or "—")
                delta_title = "5★ rating change vs baseline"
                delta_display = delta_text
                if delta_text.startswith("-") and delta_text not in ("-", "—"):
                    delta_cls = "neg"
                elif delta_text.startswith("+") and delta_text not in ("+0.00",):
                    delta_cls = "pos"
                elif delta_text.startswith("new"):
                    delta_cls = "new"
                    if delta_text == "new rating":
                        delta_display = "new"
                        delta_title = "First 5★ rating since baseline"
                else:
                    delta_cls = "flat"
                new_cls = "flat"
                new_text = str(new_v)
                if new_text.startswith("-") and new_text not in ("-", "—"):
                    new_cls = "neg"
                elif new_text.startswith("+") and new_text not in ("+0", "+0.0"):
                    new_cls = "pos"
                row_title = f"{pretty} · {author} · {env} · uploaded {uploaded}"
                if notes:
                    row_title += f" · notes: {notes}"
                out.append(
                    f'<tr class="att-row" data-reasons="{esc(reason_attr)}" data-search="{esc(search_attr)}" title="{esc(row_title)}">'
                    f'<td class="num rank-num rank">{esc(rank)}</td>'
                    f'<td><span class="map-name-cell" title="{esc(pretty)}">{esc(pretty)}</span></td>'
                    f'<td class="author-cell" title="{esc(author)}">{esc(author)}</td>'
                    f'<td><span class="env-tag"><span class="dot" style="background:{env_color(env)}"></span>{esc(env)}</span></td>'
                    f'<td class="num vote-cell" title="{esc(new_text)} new 5★ votes vs baseline">{esc(votes)}'
                    f'<span class="vote-new {new_cls}">{esc(new_text)}</span></td>'
                    f'<td><span class="avg-inline">{svg_star_bar(avg_val, 29, 4.5)}<span>{esc(avg)}</span></span></td>'
                    f'<td class="num delta-cell"><span class="delta-chip {delta_cls}" title="{esc(delta_title)}">{esc(delta_display)}</span></td>'
                    f'<td class="reason-cell" title="{esc(reason_attr)}">{pills}</td>'
                    + (f'<td class="notes-cell"><span class="map-name-cell" title="{esc(notes)}">{esc(notes)}</span></td>'
                       if show_attention_notes else '')
                    + '</tr>'
                )
            out.append('</tbody></table></div>')
            return "".join(out)

        if len(attention_rows) > 1:
            split = (len(attention_rows) + 1) // 2
            left_rows = attention_rows[:split]
            right_rows = attention_rows[split:]
        else:
            left_rows, right_rows = attention_rows, []
        att_html = [attention_table(left_rows)]
        if right_rows:
            att_html.append(attention_table(right_rows))
        parts.append(f'<div class="attention-grid">{"".join(att_html)}</div>')
    else:
        parts.append('<div class="empty-note">' + svg_icon("check", 15) + '<span>No maps need attention right now.</span></div>')

    authors = m.get("attention_authors") or []
    if authors:
        author_rows = []
        for author, count, low, other, avg in authors:
            try:
                count_n = int(str(count))
            except (TypeError, ValueError):
                count_n = 0
            map_word = "map" if count_n == 1 else "maps"
            author_rows.append(
                '<div class="author-row">'
                f'<span class="author-name" title="{esc(author)}">{esc(author)}</span>'
                f'<span class="author-total" title="{esc(count)} {map_word} in section">{esc(count)} {map_word}</span>'
                f'<span class="pill tiny rose" title="Low rating or falling rating">{esc(low)} low / falling</span>'
                f'<span class="pill tiny emerald" title="Fresh, low votes, old &amp; ignored or hidden gems">{esc(other)} fresh / gems</span>'
                f'<span class="author-avg">avg {esc(avg)}</span>'
                '</div>'
            )
        parts.append(
            '<section class="panel authors-panel">'
            '<div class="panel-head"><h3>' + svg_icon("users", 13) + '<span>Creators in the Action Desk</span></h3>'
            '<span class="hint">Low / falling = rating problems · fresh / gems = new, low-vote or hidden-gem maps</span></div>'
            f'<div class="authors-grid">{"".join(author_rows)}</div></section>'
        )
    parts.append(sheet_footer(2))
    parts.append("</section>")

    # ── Sheet 3: Movers, new releases, activity ─────────────────────────────
    movers = m.get("movers") or {"has": False, "improved": [], "declined": []}
    has_movers = bool(movers.get("improved") or movers.get("declined"))
    parts.append(sheet_start(3, "movers-sheet"))
    movers_sub = ("Biggest 5★ rating changes vs the baseline snapshot · "
                  "only maps with a 5★ rating in both snapshots and at least 10 5★ votes")
    if movers.get("range"):
        movers_sub = f"{movers['range']} · only maps rated in both snapshots with ≥ 10 5★ votes"
    if m.get("baseline_fallback"):
        movers_sub = ("Oldest available baseline (history does not reach period start) · "
                      + movers_sub)
    meta3 = (f'<span class="head-chip">{svg_icon("activity", 11)} Active right now</span>'
             f'<span class="head-chip">{svg_icon("sparkles", 11)} New arrivals</span>')
    parts.append(page_head("03 · Movement & New Releases", "Movers, New Arrivals & Activity", esc(movers_sub), "trending", meta3))

    if has_movers:
        mover_svg = svg_diverging_bar(movers, m.get("warning_names"), width=960)
        movers_body = (
            '<div class="chart-wrap">' + mover_svg + '</div>'
        )
    else:
        movers_body = ('<div class="empty-note">' + svg_icon("trending", 15) +
                       '<span>No significant rating changes between snapshots yet — history is still building.</span></div>')
    mover_legend = ('<div class="legend legend-bars">'
                    '<span class="key"><span class="swatch" style="background:#059669"></span>Improved (green, right)</span>'
                    '<span class="key"><span class="swatch" style="background:#e11d48"></span>Declined (rose, left)</span>'
                    '<span class="key">⚠ flagged data point</span></div>')
    parts.append(
        '<section class="panel movers-panel">'
        '<div class="panel-head"><h3>' + svg_icon("trending", 13) + '<span>Most Improved vs Most Declined</span></h3>'
        f'{mover_legend}</div>'
        f'{movers_body}</section>'
    )

    # New since last report
    nm = m.get("new_maps") or {"mode": "empty", "text": "_No new maps._"}
    if nm.get("mode") == "rows":
        items = nm.get("items") or []
        if not items and nm.get("rows"):
            # Defensive fallback for hand-built models/tests with only string rows.
            for row in nm.get("rows", []):
                rank, name, author, env, uploaded, votes, new_cell, trend_cell, avg, status = row
                items.append({
                    "rank": rank, "name": name, "author": author, "env": env,
                    "uploaded": uploaded, "votes": votes, "avg": parse_avg(avg),
                    "status": status, "avg_text": avg, "new_cell": new_cell,
                })
        total_new = int(nm.get("total") or len(items) or 0)
        counts = nm.get("counts") or {}
        status_to_group = {}
        for gname, statuses, color in NEW_STATUS_GROUPS:
            for s in statuses:
                status_to_group[s] = (gname, color)
        segments = []
        legend_keys = []
        for gname, statuses, color in NEW_STATUS_GROUPS:
            gcount = sum(int(counts.get(s, 0) or 0) for s in statuses)
            if gcount:
                pct = 100.0 * gcount / max(1, total_new)
                segments.append(
                    f'<span class="stack-seg" style="width:{pct:.2f}%;background:{color}" '
                    f'title="{esc(gname)}: {gcount} map(s) ({share_pct(gcount, total_new)})"></span>'
                )
                legend_keys.append(
                    f'<span class="key"><span class="swatch" style="background:{color}"></span>'
                    f'{esc(gname)} <strong>{gcount}</strong></span>'
                )
        stack_html = (f'<div class="stack-bar" role="img" aria-label="Reception of new maps">{"" .join(segments)}</div>'
                      f'<div class="stack-legend">{"" .join(legend_keys)}</div>') if segments else ""
        rows_html = []
        shown_items = items[:5 if is_period else 8]
        for item in shown_items:
            name = item.get("name", "")
            pretty = clean_spaced_name(name)
            status = item.get("status", "")
            st_cls = STATUS_PILL_CLASS.get(status, "slate")
            env = item.get("env", "—")
            avg_val = item.get("avg", 0)
            try:
                avg_val = float(avg_val or 0)
            except (TypeError, ValueError):
                avg_val = parse_avg(avg_val)
            avg_text = f"{avg_val:.1f}/5" if avg_val > 0 else "—"
            votes_txt = str(item.get("votes", ""))
            new_cell = str(item.get("new_cell", ""))
            votes_display = votes_txt
            if new_cell and new_cell not in ("—", "+0", "0"):
                votes_display = f"{votes_txt} <span class=\"muted-cell\">({esc(new_cell)})</span>"
            rows_html.append(
                '<tr>'
                f'<td class="num rank-num">{esc(item.get("rank", ""))}</td>'
                f'<td><span class="map-name-cell" title="{esc(pretty)}">{esc(pretty)}</span></td>'
                f'<td class="author-cell" title="{esc(item.get("author", ""))}">{esc(item.get("author", ""))}</td>'
                f'<td><span class="env-tag"><span class="dot" style="background:{env_color(env)}"></span>{esc(env)}</span></td>'
                f'<td class="muted-cell">{esc(item.get("uploaded", "—"))}</td>'
                f'<td class="num">{votes_display}</td>'
                f'<td><span class="avg-inline">{svg_star_bar(avg_val, 26, 4)}<span>{esc(avg_text)}</span></span></td>'
                f'<td><span class="pill tiny {st_cls}">{esc(status)}</span></td>'
                '</tr>'
            )
        more_note = ""
        if len(items) > len(shown_items):
            more_note = (f'<div class="hint" style="margin-top:3px">+ {len(items) - len(shown_items)} more new map(s) '
                         'in the full Markdown report.</div>')
        intro_html = (f'<p class="hint" style="margin:0 0 4px;color:var(--ink-soft);font-size:7.8px">'
                      f'{esc(plain_md(nm.get("intro", "")))}</p>') if nm.get("intro") else ""
        new_body = intro_html + stack_html + (
            '<table class="data-table new-table">'
            '<colgroup><col style="width:4%"><col style="width:33%"><col style="width:12%">'
            '<col style="width:9%"><col style="width:11%"><col style="width:8%"><col style="width:10%">'
            '<col style="width:13%"></colgroup>'
            '<thead><tr><th class="num">#</th><th>Map</th><th>Author</th><th>Env</th><th>Uploaded</th>'
            '<th class="num">5★ Votes</th><th>5★ Avg</th><th>Status</th></tr></thead>'
            f'<tbody>{"".join(rows_html)}</tbody></table>{more_note}'
        )
    else:
        text = plain_md(nm.get("text", ""))
        hint = ""
        if m.get("baseline_date"):
            hint = f"Tracking baseline is {m['baseline_date']}; new additions appear here automatically."
        new_body = (
            '<div class="new-empty">'
            f'<span class="new-empty-icon">{svg_icon("sparkles", 15)}</span>'
            f'<div class="new-empty-text">{esc(text)}<small>{esc(hint)}</small></div>'
            '</div>'
        )
    parts.append(
        '<section class="panel new-panel">'
        '<div class="panel-head"><h3>' + svg_icon("sparkles", 13) +
        f'<span>{esc(m.get("new_panel_title", "New Since Last Report"))}</span></h3>'
        '<span class="hint">Reception is judged from 5★ only</span></div>'
        f'{new_body}</section>'
    )

    # Active right now
    active_rows = m.get("active") or []
    if active_rows:
        growth_values = []
        for r in active_rows:
            try:
                growth_values.append(abs(int(str(r[4]).replace("+", ""))))
            except (TypeError, ValueError, IndexError):
                growth_values.append(0)
        max_growth = max(growth_values, default=1) or 1
        active_items = []
        for idx, row in enumerate(active_rows[:6 if is_period else 10]):
            rank, name, votes, avg, growth = row[:5]
            try:
                gval = int(str(growth).replace("+", ""))
            except ValueError:
                gval = 0
            pct = max(6, round(100.0 * gval / max_growth))
            pretty = clean_spaced_name(name)
            active_items.append(
                '<div class="active-item">'
                '<div class="active-top">'
                f'<span class="active-rank">{esc(rank)}</span>'
                f'<span class="active-name" title="{esc(pretty)}">{esc(pretty)}</span>'
                f'<span class="active-growth">{esc(growth)}</span>'
                '</div>'
                '<div class="active-bottom">'
                f'<span class="active-meta">{esc(votes)} votes · {esc(avg)}</span>'
                f'<span class="active-bar"><span style="width:{pct}%"></span></span>'
                '</div></div>'
            )
        baseline_txt = ""
        if m.get("change_baseline"):
            baseline_txt = f" vs baseline {m['change_baseline']}"
        active_note = f"Fastest-growing 5★ vote counts{baseline_txt} — proxy for maps being played and rated right now."
        active_body = f'<div class="active-grid">{"".join(active_items)}</div>'
    else:
        active_note = ""
        active_body = ('<div class="empty-note">' + svg_icon("activity", 15) +
                       '<span>No 5★ vote growth detected between snapshots yet — this fills in as history accumulates.</span></div>')
    parts.append(
        '<section class="panel active-panel">'
        '<div class="panel-head"><h3>' + svg_icon("activity", 13) + '<span>Active Right Now</span></h3>'
        f'<span class="hint">{esc(active_note)}</span></div>'
        f'{active_body}</section>'
    )
    parts.append(sheet_footer(3))
    parts.append("</section>")

    # ── Sheet 4: Hall of Fame & pool architecture ───────────────────────────
    parts.append(sheet_start(4, "hall-sheet"))
    meta4 = (f'<span class="head-chip">{svg_icon("trophy", 11)} Min. {MIN_VOTES} 5★ votes</span>'
             f'<span class="head-chip">{m.get("total_maps", 0)} maps in pool</span>')
    parts.append(page_head("04 · Hall of Fame & Pool Architecture", "The Best of Pursuit Maps",
                           "Podium finishers, all-time favourites, rare plays, modes and top creators", "trophy", meta4))

    best_rows = m.get("best") or []
    podium_cards = []
    labels = {"1": "Gold", "2": "Silver", "3": "Bronze"}
    for row in best_rows[:3]:
        rank, name, avg, votes, _yn = row[:5]
        pretty = clean_spaced_name(name)
        podium_cards.append(
            f'<article class="podium-card podium-{esc(rank)}">'
            '<div class="podium-top">'
            f'<span class="medal">#{esc(rank)}</span>'
            f'<span class="podium-label">{labels.get(str(rank), "Finalist")}</span>'
            '</div>'
            f'<div class="podium-name" title="{esc(pretty)}">{esc(pretty)}</div>'
            '<div class="podium-foot">'
            f'<span class="podium-avg">{esc(avg)}</span>'
            f'<span class="podium-votes">{esc(votes)} 5★ votes</span>'
            '</div>'
            f'{svg_star_bar(parse_avg(avg), 86, 5)}'
            '</article>'
        )
    rest_best = []
    for row in best_rows[3:10]:
        rank, name, avg, votes, _yn = row[:5]
        pretty = clean_spaced_name(name)
        rest_best.append(
            '<tr>'
            f'<td class="num rank-num">{esc(rank)}</td>'
            f'<td><span class="map-name-cell" title="{esc(pretty)}">{esc(pretty)}</span></td>'
            f'<td><span class="avg-inline">{svg_star_bar(parse_avg(avg), 26, 4)}<span>{esc(avg)}</span></span></td>'
            f'<td class="num">{esc(votes)}</td>'
            '</tr>'
        )
    best_table = ""
    if rest_best:
        best_table = (
            '<table class="data-table compact-table">'
            '<colgroup><col style="width:7%"><col style="width:53%"><col style="width:24%"><col style="width:16%"></colgroup>'
            '<thead><tr><th class="num">#</th><th>Map</th><th>5★ Avg</th><th class="num">5★ Votes</th></tr></thead>'
            f'<tbody>{"".join(rest_best)}</tbody></table>'
        )
    best_body = f'<div class="podium-grid">{"".join(podium_cards)}</div>{best_table}'
    if not podium_cards:
        best_body = '<div class="empty-note">No maps have enough 5★ votes yet.</div>'
    parts.append(
        '<div class="hof-grid">'
        '<section class="panel">'
        '<div class="panel-head"><h3>' + svg_icon("trophy", 13) + '<span>Best Maps — Podium</span></h3>'
        '<span class="hint">Highest 5★ average with ≥ 20 votes</span></div>'
        f'{best_body}</section>'
    )

    popular_rows = m.get("popular") or []
    pop_html = []
    max_pop_votes = 1
    for row in popular_rows[:10]:
        try:
            max_pop_votes = max(max_pop_votes, int(row[2]))
        except (ValueError, IndexError, TypeError):
            pass
    for row in popular_rows[:10]:
        rank, name, votes, avg = row[:4]
        pretty = clean_spaced_name(name)
        try:
            votes_n = int(votes)
        except (TypeError, ValueError):
            votes_n = 0
        pct = max(3, round(100.0 * votes_n / max_pop_votes))
        pop_html.append(
            '<div class="pop-row">'
            f'<span class="pop-rank">{esc(rank)}</span>'
            f'<div class="pop-main"><div class="pop-name" title="{esc(pretty)}">{esc(pretty)}</div>'
            f'<div class="pop-bar"><span style="width:{pct}%"></span></div></div>'
            f'<span class="pop-votes">{esc(votes)}</span>'
            f'<span class="pop-avg">{esc(avg)}</span>'
            '</div>'
        )
    parts.append(
        '<section class="panel">'
        '<div class="panel-head"><h3>' + svg_icon("flame", 13) + '<span>Most Popular</span></h3>'
        '<span class="hint">Ranked by 5★ vote count</span></div>'
        f'<div class="pop-list">{"".join(pop_html)}</div></section>'
        '</div>'
    )

    # Row 2: Rarely Played + Architecture
    warning_names = m.get("warning_names") or set()
    warning_map = {name: issue for name, issue in (m.get("data_warnings") or [])}
    least_rows = m.get("least_played") or []
    rare_html = []
    for row in least_rows[:10]:
        rank, name, author, env, uploaded, votes, new_v, trend, avg, status, notes = row[:11]
        pretty = clean_spaced_name(name)
        flagged = name in warning_names
        flag_icon = ""
        row_title = f"{pretty} · {author} · {env} · uploaded {uploaded}"
        if flagged:
            flag_icon = f'<span class="warn-flag" title="{esc(warning_map.get(name, "Data warning — see Action Desk"))}">⚠</span>'
            row_title += f" · ⚠ {warning_map.get(name, '')}"
        st_cls = STATUS_PILL_CLASS.get(status, "slate")
        rare_html.append(
            f'<tr title="{esc(row_title)}">'
            f'<td class="num rank-num">{esc(rank)}</td>'
            f'<td><span class="map-name-cell">{flag_icon}{esc(pretty)}</span></td>'
            f'<td class="author-cell">{esc(author)}</td>'
            f'<td class="num">{esc(votes)}</td>'
            f'<td class="num">{esc(avg)}</td>'
            f'<td><span class="pill tiny {st_cls}">{esc(status)}</span></td>'
            '</tr>'
        )
    rare_bits = ["No raw play logs: few 5★ votes is the proxy for rarely played."]
    if m.get("rare_legacy_note"):
        rare_bits.append(m["rare_legacy_note"])
    rare_note = ('<p class="hint" style="margin-top:4px;color:var(--muted);font-size:7.2px">'
                 + esc(" ".join(rare_bits)) + '</p>') if least_rows else ""
    rare_body = (
        '<table class="data-table compact-table">'
        '<colgroup><col style="width:5%"><col style="width:36%"><col style="width:17%">'
        '<col style="width:8%"><col style="width:12%"><col style="width:22%"></colgroup>'
        '<thead><tr><th class="num">#</th><th>Map</th><th>Author</th><th class="num">5★</th>'
        '<th class="num">Avg</th><th>Status</th></tr></thead>'
        f'<tbody>{"".join(rare_html)}</tbody></table>{rare_note}'
    ) if least_rows else '<div class="empty-note">No maps to show.</div>'
    rare_panel = (
        '<section class="panel rare-panel">'
        '<div class="panel-head"><h3>' + svg_icon("gem", 13) + '<span>Rarely Played</span></h3>'
        '<span class="hint">Fewest 5★ votes · active / newer maps</span></div>'
        f'{rare_body}</section>'
    )

    mode_items = m.get("mode_items", [])
    mode_total = sum(c for _, c in mode_items) or 1
    mode_colors = ["#4f46e5", "#0284c7", "#94a3b8", "#d97706", "#059669", "#e11d48"]
    mode_donut = svg_donut(mode_items, colors=mode_colors, size=118, center_label="maps")
    mode_legend = "".join(
        f'<div class="leg-row"><span class="dot" style="background:{mode_colors[i % len(mode_colors)]}"></span>'
        f'<strong>{esc(label or "Unknown")}</strong>'
        f'<span class="leg-val">{count} · {share_pct(count, mode_total)}</span></div>'
        for i, (label, count) in enumerate(mode_items)
    )
    creators = m.get("period_creators") or []
    if creators:
        has_new = any(c.get("new", 0) for c in creators)
        point = (lambda c: c.get("new", 0)) if has_new else (lambda c: c.get("gained", 0))
        max_point = max((point(c) for c in creators), default=1) or 1
        creator_bars = []
        for c in creators:
            author = c.get("author") or "Unknown"
            val = point(c)
            val_txt = f"{c.get('new', 0)} new" if has_new else f"+{c.get('gained', 0)}"
            total_maps = c.get("total", 0)
            tip = (f"{author} · {c.get('new', 0)} new · +{c.get('gained', 0)} 5★ votes · "
                   f"avg {c.get('avg', '—')} · {total_maps} "
                   f"{'map' if total_maps == 1 else 'maps'}")
            creator_bars.append(
                '<div class="author-bar-row" title="' + esc(tip) + '">'
                f'<span class="author-bar-name">{esc(author)}</span>'
                f'<span class="author-bar-track"><span class="author-bar-fill" style="width:{max(4, round(100.0*val/max_point))}%"></span></span>'
                f'<span class="author-bar-val creator-val">{esc(val_txt)}</span>'
                '</div>'
            )
        author_bars = "".join(creator_bars)
        author_subhead = f"Top creators this {m.get('period_noun', 'season')}"
    else:
        author_items = m.get("author_items", [])
        max_author = max((c for _, c in author_items), default=1) or 1
        author_bars = "".join(
            '<div class="author-bar-row" title="' + esc(f"{label}: {count} maps") + '">'
            f'<span class="author-bar-name">{esc(label or "Unknown")}</span>'
            f'<span class="author-bar-track"><span class="author-bar-fill" style="width:{max(4, round(100.0*count/max_author))}%"></span></span>'
            f'<span class="author-bar-val">{count}</span>'
            '</div>'
            for label, count in author_items[:12]
        )
        author_subhead = "Top authors by map count"
    arch_grid = (
        '<div class="arch-grid">'
        '<div><div class="arch-subhead">Modes (MapType)</div>'
        f'<div class="mode-box">{mode_donut}<div class="donut-legend">{mode_legend}</div></div></div>'
        f'<div><div class="arch-subhead">{esc(author_subhead)}</div>'
        f'<div class="author-bars">{author_bars}</div></div>'
        '</div>'
    )
    arch_panel = (
        '<section class="panel arch-panel">'
        '<div class="panel-head"><h3>' + svg_icon("users", 13) + '<span>Pool Architecture</span></h3>'
        '<span class="hint">Modes, authors &amp; shape of the pool</span></div>'
        f'{arch_grid}</section>'
    )
    parts.append(f'<div class="arch-grid" style="grid-template-columns:0.92fr 1.08fr">{rare_panel}{arch_panel}</div>')

    # YES/NO informational strip
    yn_metrics = "".join(
        f'<span>{esc(label)}: <strong>{esc(value)}</strong></span>'
        for label, value in m.get("yn_info", [])
    )
    favs = m.get("favourites", [])[:3]
    fav_html = ""
    if favs:
        fav_bits = []
        for row in favs:
            rank, name, rating, votes = row[:4]
            fav_bits.append(
                f'<span title="{esc(clean_spaced_name(name))} · {esc(rating)} · {esc(votes)} YES/NO votes">'
                f'<b>{esc(clip_text(name, 28))}</b> {esc(rating)} ({esc(votes)})</span>'
            )
        fav_html = f'<div class="yn-favs">Top YES/NO: {" · ".join(fav_bits)}</div>'
    parts.append(
        '<section class="yn-strip">'
        '<span class="yn-title">' + svg_icon("check", 12) +
        '<span>YES/NO ratings</span><small>informational · never mixed into 5★ analysis</small></span>'
        f'<div class="yn-metrics">{yn_metrics}</div>{fav_html}</section>'
    )
    parts.append(sheet_footer(4))
    parts.append("</section>")
    parts.append("</div>")

    # Progressive enhancement: theme toggle + attention filtering (no external JS)
    parts.append("""
<script>
(function () {
  var root = document.documentElement;
  try {
    var saved = localStorage.getItem('pm-report-theme');
    if (saved === 'dark') root.setAttribute('data-theme', 'dark');
  } catch (e) {}
  var toggle = document.getElementById('theme-toggle');
  if (toggle) {
    toggle.addEventListener('click', function () {
      var next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      root.setAttribute('data-theme', next);
      try { localStorage.setItem('pm-report-theme', next); } catch (e) {}
    });
  }
  var rows = Array.prototype.slice.call(document.querySelectorAll('tr.att-row'));
  var pills = Array.prototype.slice.call(document.querySelectorAll('.filter-pill'));
  var search = document.getElementById('att-search');
  var status = document.getElementById('att-filter-status');
  var active = 'all';
  function applyFilter() {
    var q = search ? search.value.trim().toLowerCase() : '';
    var shown = 0;
    rows.forEach(function (tr) {
      var reasons = (tr.getAttribute('data-reasons') || '').split(';').map(function (s) { return s.trim(); });
      var hay = tr.getAttribute('data-search') || '';
      var okReason = active === 'all' || reasons.indexOf(active) !== -1;
      var okText = !q || hay.indexOf(q) !== -1;
      var show = okReason && okText;
      tr.hidden = !show;
      if (show) {
        shown += 1;
        var rank = tr.querySelector('.rank');
        if (rank) rank.textContent = String(shown);
      }
    });
    if (status) status.textContent = shown + ' of ' + rows.length + ' shown';
  }
  pills.forEach(function (pill) {
    pill.addEventListener('click', function () {
      active = pill.getAttribute('data-filter') || 'all';
      pills.forEach(function (p) { p.classList.toggle('active', p === pill); });
      applyFilter();
    });
  });
  if (search) search.addEventListener('input', applyFilter);
  window.addEventListener('beforeprint', function () {
    active = 'all';
    if (search) search.value = '';
    pills.forEach(function (p) { p.classList.toggle('active', p.getAttribute('data-filter') === 'all'); });
    applyFilter();
  });
})();
</script>
</body></html>
""")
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

    # Persist state in the destination for this cadence.
    if cadence == "season":
        out_dir, latest_path = SEASONAL_DIR, LATEST_SEASONAL_PATH
        stem = model.get("period_key") or model["date"]
    elif cadence == "year":
        out_dir, latest_path = YEARLY_DIR, LATEST_YEARLY_PATH
        stem = model.get("period_key") or model["date"]
    else:
        out_dir, latest_path = REPORTS_DIR, LATEST_PATH
        stem = model["date"]
    out_dir.mkdir(parents=True, exist_ok=True)
    latest_path.parent.mkdir(parents=True, exist_ok=True)
    dated = out_dir / f"{stem}.md"
    dated.write_text(report, encoding="utf-8")
    latest_path.write_text(report, encoding="utf-8")
    dated_html = dated.with_suffix(".html")
    latest_html = latest_path.with_suffix(".html")
    dated_html.write_text(html_report, encoding="utf-8")
    latest_html.write_text(html_report, encoding="utf-8")
    if do_pdf:
        latest_pdf = latest_path.with_suffix(".pdf")
        for stale in (dated.with_suffix(".pdf"), latest_pdf):
            if stale.exists():
                stale.unlink()
        if export_pdf(dated_html, dated.with_suffix(".pdf")):
            shutil.copyfile(dated.with_suffix(".pdf"), latest_pdf)
        else:
            print("WARNING: PDF export failed; stale PDF removed and no new PDF written.",
                  file=sys.stderr)

    run_now = now_utc()
    last = {}
    if LAST_RUN_PATH.exists():
        try:
            with open(LAST_RUN_PATH, encoding="utf-8") as f:
                last = json.load(f)
        except Exception:
            last = {}
    runs = last.get("runs") if isinstance(last.get("runs"), dict) else {}
    record = {"ts": run_now.timestamp(), "date": model["date"],
              "cadence": cadence, "phase": model["phase"]}
    if cadence == "full-moon":
        record["full_moon_date"] = last_full_moon(run_now).strftime("%Y-%m-%d")
    if model.get("period_key"):
        record["period"] = model["period_key"]
    runs[cadence] = record
    payload = dict(record)
    payload["runs"] = runs
    with open(LAST_RUN_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    # Seasonal/yearly reports must not disturb the periodic new-map baseline.
    if cadence not in ("season", "year"):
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
    ap.add_argument("--cadence", choices=["weekly", "monthly", "full-moon", "season", "year"],
                    default="weekly")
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
