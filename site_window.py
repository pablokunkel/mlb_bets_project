"""
site_window.py - where a "last N days" window on the site starts.

Every rolling window used to count back from today. In the offseason that
walks past the last game: 60 days after the World Series, History, HR Recap,
Market Edge and the diagnostics all exported empty.

Now the window counts back from today while games are being played, and from
the last day with outcomes once there have been none for more than
IDLE_DAYS. The All-Star break (4 days) never triggers it.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

IDLE_DAYS = 7


def window_start(conn: sqlite3.Connection, days: int, today: datetime | None = None) -> str:
    """First date (YYYY-MM-DD) of the last `days` days of baseball."""
    end = today or datetime.now()
    row = conn.execute("SELECT MAX(date) FROM outcomes").fetchone()
    if row and row[0]:
        last = datetime.strptime(row[0][:10], "%Y-%m-%d")
        if (end - last).days > IDLE_DAYS:
            # Outcomes land the morning after, so the export that first saw
            # the last game ran one day later. Freeze the window there.
            end = last + timedelta(days=1)
    return (end - timedelta(days=days)).strftime("%Y-%m-%d")
