"""Start the journal collector and scheduled file backups in the web worker."""
import os
from pathlib import Path
from threading import Thread

from web.settings import state_directory


def post_worker_init(worker):
    # Keep host collectors out of the master so replacement workers load current code.
    from core.soc_monitor import monitor
    from core import file_tools, link

    path = Path(os.environ.get("LAC_AUDIT_DB", state_directory() / "audit.sqlite3"))
    Thread(target=monitor, args=(path,), name="soc-journal", daemon=True).start()
    Thread(target=file_tools.monitor, args=(path,), name="file-backups", daemon=True).start()
    Thread(target=link.monitor, args=(path,), name="pioc-link", daemon=True).start()
    Thread(target=link.monitor_servers, args=(path,), name="pioc-link-servers", daemon=True).start()
