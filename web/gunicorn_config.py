"""Start one read-only journal collector for the console's web worker."""
import os
from pathlib import Path
from threading import Thread

from web.settings import state_directory


def post_worker_init(worker):
    # Keep host collectors out of the master so replacement workers load current code.
    from core.soc_monitor import monitor

    path = Path(os.environ.get("LAC_AUDIT_DB", state_directory() / "audit.sqlite3"))
    Thread(target=monitor, args=(path,), name="soc-journal", daemon=True).start()
