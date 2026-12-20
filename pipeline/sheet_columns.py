#!/usr/bin/env python3
"""Header-driven column resolution and vote-column validation for the sheet.

Why this module exists
----------------------
The sheet originally kept the manual Notes column in H and the vote block in
I..L.  The header row was later reordered to

    H = YN Rating | I = YN Votes | J = 5-Star Avg | K = 5-Star Total | L = Notes

but every writer kept using the hard-coded indices I..L, so each rating landed
one column to the right of its own header and 5-Star Total overwrote Notes.

The rule this module enforces:

    * every reader/writer resolves its column from the header row (row 1) by
      label, never from a hard-coded letter;
    * every value is checked against the shape its header implies:

          YN Rating / 5-Star Avg   ->  "N.N/5"
          YN Votes  / 5-Star Total ->  integer vote count
          Notes                    ->  free text (never a count, never a rating)

`pipeline/gas-webapp/PursuitMaps.gs` implements the same rules in JavaScript
(tested by `pipeline/gas-webapp/test_pursuit_maps.js`); keep both in sync.
"""

import re

# ── Header vocabulary ────────────────────────────────────────────────────────

# Canonical order of the sheet (0-based positions == list order).
CANONICAL_HEADERS = [
    ("num", "#"),
    ("name", "Map name"),
    ("author", "Author login"),
    ("env", "Environment"),
    ("uploaded", "Uploaded at"),
    ("uid", "UID"),
    ("maptype", "MapType"),
    ("yn_rating", "YN Rating"),
    ("yn_votes", "YN Votes"),
    ("stars_avg", "5-Star Avg"),
    ("stars_total", "5-Star Total"),
    ("notes", "Notes"),
]
CANONICAL_ORDER = [field for field, _ in CANONICAL_HEADERS]
CANONICAL_LABEL = dict(CANONICAL_HEADERS)

# Logical fields of the vote block, in sheet order.
VOTE_FIELDS = ("yn_rating", "yn_votes", "stars_avg", "stars_total")
REPAIR_FIELDS = VOTE_FIELDS + ("notes",)

# Value shape each header promises.
EXPECTED_KIND = {
    "yn_rating": "rating",
    "yn_votes": "count",
    "stars_avg": "rating",
    "stars_total": "count",
    "notes": "text",
}

_ALIASES = {
    "num": ("#", "num", "no", "nr", "row", "index", "number"),
    "name": ("Map name", "Name", "Map", "Title"),
    "author": ("Author login", "Author", "Creator", "Mapper"),
    "env": ("Environment", "Env"),
    "uploaded": ("Uploaded at", "Uploaded", "Upload date"),
    "uid": ("UID", "Map UID"),
    "maptype": ("MapType", "Map type", "Type"),
    "yn_rating": ("YN Rating", "Yes/No Rating", "YN"),
    "yn_votes": ("YN Votes", "Yes/No Votes", "YN Vote Count"),
    "stars_avg": ("5-Star Avg", "5 Star Avg", "5-Star Average",
                  "5 Star Average", "5\u2605 Avg"),
    "stars_total": ("5-Star Total", "5 Star Total", "5-Star Votes",
                    "5 Star Votes", "5\u2605 Total"),
    "notes": ("Notes", "Note", "Comments", "Comment"),
    "mx_url": ("MX URL", "MX Link", "ManiaExchange Link", "MX"),
    "mx_status": ("MX Status", "MX Visibility", "MX State"),
}

# Optional columns: resolved when present, never required by strict validation.
OPTIONAL_FIELDS = ("mx_url", "mx_status")

RATING_RE = re.compile(r"^\d{1,2}(?:[.,]\d+)?\s*/\s*5$")
_COUNT_RE = re.compile(r"^\d+(?:\.0+)?$")


class ColumnLayoutError(Exception):
    """Raised when a required header is missing from row 1."""


def _normalise_header(label):
    """Normalise a header label to a comparable key ('5-Star Avg' -> '5staravg')."""
    text = "" if label is None else str(label).strip().lower()
    if text.startswith("#"):
        return "num"
    return re.sub(r"[^a-z0-9]+", "", text)


_ALIAS_MAP = {
    _normalise_header(alias): field
    for field, aliases in _ALIASES.items()
    for alias in aliases
}


def col_letter(index):
    """0-based column index -> spreadsheet letter (7 -> 'H')."""
    letters = ""
    index += 1
    while index > 0:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def resolve_columns(header_labels, strict=False):
    """Map logical field name -> 0-based column index using the header row.

    With ``strict=True`` a missing header raises ``ColumnLayoutError`` instead
    of silently falling back to the canonical position.
    """
    columns = {}
    for index, label in enumerate(header_labels or []):
        field = _ALIAS_MAP.get(_normalise_header(label))
        if field and field not in columns:
            columns[field] = index

    missing = [field for field in CANONICAL_ORDER if field not in columns]
    if missing and strict:
        raise ColumnLayoutError(
            "missing sheet headers: "
            + ", ".join(f"{CANONICAL_LABEL[f]!r} ({f})" for f in missing)
        )
    for field in missing:
        columns[field] = CANONICAL_ORDER.index(field)
    return columns


def header_problems(header_labels):
    """Human-readable list of header-row problems (missing / duplicated)."""
    problems = []
    seen = {}
    for index, label in enumerate(header_labels or []):
        field = _ALIAS_MAP.get(_normalise_header(label))
        if not field:
            continue
        if field in seen:
            problems.append(
                "duplicate header {} in {} and {}".format(
                    CANONICAL_LABEL[field], col_letter(seen[field]), col_letter(index)
                )
            )
        else:
            seen[field] = index
    for field in CANONICAL_ORDER:
        if field not in seen:
            problems.append(
                "missing header {} (expected in {})".format(
                    CANONICAL_LABEL[field], col_letter(CANONICAL_ORDER.index(field))
                )
            )
    return problems


# ── Value shapes ─────────────────────────────────────────────────────────────

def classify(value):
    """Classify a cell value: 'empty' | 'rating' | 'count' | 'text'."""
    if value is None:
        return "empty"
    if isinstance(value, bool):
        return "text"
    if isinstance(value, (int, float)):
        return "count" if float(value).is_integer() else "text"
    text = str(value).strip()
    if not text:
        return "empty"
    if RATING_RE.match(text):
        return "rating"
    if _COUNT_RE.match(text):
        return "count"
    return "text"


def validate_row(row):
    """Return a list of shape problems for one row's vote block.

    ``row`` maps field name -> value for the fields in ``REPAIR_FIELDS``.
    An empty string / None is always acceptable.
    """
    problems = []
    for field, expected in EXPECTED_KIND.items():
        if field not in row:
            continue
        kind = classify(row[field])
        if kind == "empty" or kind == expected:
            continue
        problems.append(
            "{}={!r} looks like {}, expected {}".format(field, row[field], kind, expected)
        )
    return problems


def format_cell(value):
    """Render a cell value the way it should appear in the sheet."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def vote_values(row_values, columns):
    """Extract the vote block of a raw row (list of cells) by resolved columns."""
    return {
        field: format_cell(row_values[columns[field]])
        if columns[field] < len(row_values)
        else ""
        for field in REPAIR_FIELDS
    }


def notes_problems(rows):
    """Validate the Notes column on its own.

    ``rows`` is ``[(sheet_row_number, notes_value), ...]``.  Returns
    ``[(row_number, value, kind), ...]`` for every non-empty cell that is not
    free text, i.e. a vote count or a rating left over from a shifted write.
    """
    problems = []
    for row_number, value in rows:
        kind = classify(value)
        if kind in ("empty", "text"):
            continue
        problems.append((row_number, value, kind))
    return problems


def summarise_notes(rows):
    """Count the Notes column content: {'text': n, 'numeric': n, 'rating': n}."""
    summary = {"text": 0, "numeric": 0, "rating": 0}
    for _, value in rows:
        kind = classify(value)
        if kind == "text":
            summary["text"] += 1
        elif kind == "count":
            summary["numeric"] += 1
        elif kind == "rating":
            summary["rating"] += 1
    return summary


def plan_notes_repair(rows):
    """Notes-only repair plan for ``[(sheet_row_number, notes_value), ...]``.

    A vote count in Notes is always a leftover from the shifted write, so it is
    cleared. A rating-looking value is flagged for review but never deleted:
    it is ambiguous and needs a human decision.
    """
    plan = []
    for row_number, value in rows:
        kind = classify(value)
        if kind == "count":
            plan.append({"row": row_number, "action": "clear_notes", "value": value})
        elif kind == "rating":
            plan.append({"row": row_number, "action": "review", "value": value})
    return plan


# ── Repair planning ──────────────────────────────────────────────────────────

def plan_repair_row(values):
    """Decide how to fix one row's vote block.

    Returns ``None`` when the row is already correct, otherwise a dict:

        {"action": "shift_left" | "clear_notes" | "unrecognised",
         "changes": {field: new_value, ...},
         "notes_preserved": bool}
    """
    current = {field: values.get(field, "") for field in REPAIR_FIELDS}
    kinds = {field: classify(current[field]) for field in REPAIR_FIELDS}

    # Already valid: rating columns hold ratings, count columns hold counts and
    # Notes holds text (or is empty).
    if not validate_row(current):
        return None

    # Legacy layout: the vote block sits one column to the right, i.e. the
    # block [I, J, K, L] holds [rating, count, rating, count]. Column H can be
    # empty, hold a stray count (junk "0" left next to the shifted block) or a
    # real text note from the very first layout (Notes in H).
    if (
        kinds["yn_votes"] == "rating"
        and kinds["stars_avg"] in ("empty", "count")
        and kinds["stars_total"] in ("empty", "rating")
        and kinds["yn_rating"] in ("empty", "count", "text")
        and kinds["notes"] in ("empty", "count", "text")
    ):
        note_from_h = current["yn_rating"] if kinds["yn_rating"] == "text" else ""
        note_from_l = current["notes"] if kinds["notes"] == "text" else ""
        if note_from_h and note_from_l:
            merged_note = note_from_h + " | " + note_from_l
        else:
            merged_note = note_from_h or note_from_l
        note_is_text = bool(merged_note)
        shifted = {
            "yn_rating": current["yn_votes"],
            "yn_votes": current["stars_avg"],
            "stars_avg": current["stars_total"],
            # A real note must never be consumed as a vote count.
            "stars_total": current["notes"] if kinds["notes"] == "count" else "",
            "notes": merged_note,
        }
        if not validate_row(shifted):
            changes = {
                field: shifted[field]
                for field in REPAIR_FIELDS
                if shifted[field] != current[field]
            }
            return {
                "action": "shift_left",
                "changes": changes,
                "notes_preserved": note_is_text,
                "notes_cleared": kinds["notes"] == "count",
            }

    # Partially repaired row: H already holds a rating (someone copied the
    # first cell) while I..L still hold the old shifted block
    # [duplicate rating, count, rating, count]. Finish the move: I <- J
    # (YN Votes), J <- K (5-Star Avg), K <- L (5-Star Total when it is a
    # count) and keep/clear Notes. Without this branch the row is misread as
    # "only Notes is wrong" and the 5-Star Total count in L is lost.
    if (
        kinds["yn_rating"] == "rating"
        and kinds["yn_votes"] == "rating"
        and kinds["stars_avg"] == "count"
        and kinds["stars_total"] == "rating"
        and kinds["notes"] in ("empty", "count", "text")
    ):
        note_is_text = kinds["notes"] == "text"
        shifted = {
            "yn_rating": current["yn_rating"],
            "yn_votes": current["stars_avg"],
            "stars_avg": current["stars_total"],
            "stars_total": current["notes"] if kinds["notes"] == "count" else "",
            "notes": current["notes"] if note_is_text else "",
        }
        if not validate_row(shifted):
            changes = {
                field: shifted[field]
                for field in REPAIR_FIELDS
                if shifted[field] != current[field]
            }
            return {
                "action": "shift_left",
                "changes": changes,
                "notes_preserved": note_is_text,
                "notes_cleared": kinds["notes"] == "count",
            }

    # A vote count can never be a legitimate note; it is a mis-shifted value.
    if kinds["notes"] == "count":
        return {"action": "clear_notes", "changes": {"notes": ""},
                "notes_preserved": False, "notes_cleared": True}

    # Anything else is left untouched (the next votes refresh rewrites it).
    return {"action": "unrecognised", "changes": {},
            "notes_preserved": False, "notes_cleared": False}


def plan_repair(rows):
    """Build a repair plan for ``[(sheet_row_number, vote_values), ...]``."""
    plan = []
    for row_number, values in rows:
        decision = plan_repair_row(values)
        if decision is None:
            continue
        decision["row"] = row_number
        plan.append(decision)
    return plan


def summarise_plan(plan):
    """Count planned actions: {'shift_left': n, 'clear_notes': n, ...}."""
    summary = {
        "shift_left": 0, "clear_notes": 0, "unrecognised": 0,
        "notes_preserved": 0, "notes_cleared": 0,
    }
    for item in plan:
        summary[item["action"]] = summary.get(item["action"], 0) + 1
        if item.get("notes_preserved"):
            summary["notes_preserved"] += 1
        if item.get("notes_cleared"):
            summary["notes_cleared"] += 1
    return summary
