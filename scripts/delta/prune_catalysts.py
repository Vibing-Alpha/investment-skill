"""Drop past catalysts from a calendar list."""

from __future__ import annotations

import calendar
import datetime
import re
from typing import List, Optional

# The window formats prompts/score-forward.md offers for an approximate date,
# spelled as loosely as scripts/monitor.py's _FUZZY_DATE accepts them.
# Only a plain YYYY-MM-DD prefix is a day: 3.11+ fromisoformat also reads
# `2026-W52` (as its Monday) and `20261212`, which 3.10 refuses.
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}")
_WINDOW = re.compile(
    r"^(\d{4})(?:-(?:(0?[1-9]|1[0-2])|Q([1-4])|H([12])|(\d{4})))?$", re.IGNORECASE)


def _last_day(raw: str) -> Optional[datetime.date]:
    """Last day a date or window covers; None when it is neither."""
    if not isinstance(raw, str):
        return None
    try:
        if not _DAY.match(raw):
            raise ValueError("not a plain ISO day")
        # Probe 4I: truncate to the date prefix — the same [:10]
        # normalization diff_catalysts_in_window uses. Pre-fix a
        # `2026-04-18T12:00:00Z` datetime raised here, classified the
        # entry "undated", and the PAST catalyst survived pruning.
        return datetime.date.fromisoformat(raw[:10])
    except (ValueError, TypeError):
        pass
    m = _WINDOW.match(raw)
    if not m:
        return None
    year, month, quarter, half, end_year = m.groups()
    year = int(end_year or year)
    if month:
        month = int(month)
    else:
        month = int(quarter) * 3 if quarter else (int(half) * 6 if half else 12)
    try:
        return datetime.date(year, month, calendar.monthrange(year, month)[1])
    except ValueError:  # year 0000: keep it as undated, as before windows parsed
        return None


def prune_past(
    catalyst_calendar: List[dict], today: datetime.date
) -> List[dict]:
    """Return a new list: entries with date >= today, sorted ascending by date.
    Entries missing a parseable date are preserved (can't classify as past).
    """
    future: List[dict] = []
    undated: List[dict] = []
    for entry in catalyst_calendar:
        # Fail-open: skip non-dict entries (str/None leaked through
        # malformed events.json) rather than crash the thesis reuse path.
        if not isinstance(entry, dict):
            continue
        raw_date = entry.get("date")
        if not raw_date:
            undated.append(entry)
            continue
        d = _last_day(raw_date)
        if d is None:
            undated.append(entry)
            continue
        if d >= today:
            future.append(entry)

    # By the last day covered, so a window sorts among dated entries by its end.
    future.sort(key=lambda e: _last_day(e["date"]))
    # Preserve undated entries at the top (they sort by insertion order)
    return undated + future
