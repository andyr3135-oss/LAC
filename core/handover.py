"""Aggregate local shift checks without exporting commands or incident identifiers."""
from datetime import datetime, timezone
import sqlite3

from core import audit, soc, soc_monitor, system


def snapshot(path):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    result = {"observed_at": now.astimezone().isoformat(),
              "collector": soc_monitor.health(path)["label"],
              "failed_services": None, "open_incidents": None,
              "urgent_incidents": None, "unconfirmed_24h": None}
    units, = system.services()
    if units.state in ("ok", "empty"):
        result["failed_services"] = sum(row[2] == "failed" for row in units.rows)
    try:
        totals = soc.workbench(path)["totals"]
        result.update(open_incidents=totals["opened"], urgent_incidents=totals["urgent"])
    except (sqlite3.Error, OSError):
        pass
    try:
        result["unconfirmed_24h"] = audit.shift_review(path, now, count_only=True)
    except (sqlite3.Error, OSError):
        pass
    return result
