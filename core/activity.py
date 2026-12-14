"""Collect data source and command events for the current web request."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

events = ContextVar("linux_center_activity", default=None)


@contextmanager
def observe(kind, label):
    trail = events.get()
    if trail is None or len(trail) >= 24:
        yield None
        return
    start = monotonic()
    event = {"kind": kind, "label": label, "state": "ok"}
    trail.append(event)
    try:
        yield event
    except Exception as exc:
        event["state"] = getattr(exc, "state", "denied" if isinstance(exc, PermissionError) else "error")
        raise
    finally:
        event["ms"] = round((monotonic() - start) * 1000)
