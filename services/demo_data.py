"""Keep the fictional demonstration data up to date with the real calendar.

The demo data always ends on the latest working day, so "today" in the app is the real current
date. When the app starts on a new day, the data is regenerated (same seed, so the same fictional
employees). Only files marked as fictional demonstration data are ever replaced.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

DEMO_MARKER = "Fictional demonstration data"
_lock = threading.Lock()


def latest_working_day(day: dt.date) -> dt.date:
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    return day


def _meta(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("meta") or {}
    except (OSError, ValueError, AttributeError):
        return None


def refresh_if_stale(data_dir: Path, today: dt.date | None = None) -> bool:
    """Regenerate the demo data when it ends before the latest working day. Returns True if refreshed."""
    target = latest_working_day(today or dt.date.today())
    marker_file = Path(data_dir) / "attendance.json"
    with _lock:
        meta = _meta(marker_file)
        if meta is None:
            return False  # missing or unreadable: the normal loader reports a friendly error
        if DEMO_MARKER not in str(meta.get("note", "")):
            return False  # not our demo data: never overwrite
        try:
            current = dt.date.fromisoformat(str(meta.get("reference_date")))
        except ValueError:
            current = None
        if current is not None and current >= target:
            return False
        from scripts.generate_sample_data import generate  # local import: only needed on refresh

        counts = generate(Path(data_dir), as_of=target)
        logger.info("Demo data refreshed to %s: %s", target.isoformat(), counts)
        return True
