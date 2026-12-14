"""Background journal polling for the single Gunicorn web worker."""
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from time import sleep, time

from core import audit, soc, system


def status_db(path):
    db = audit.connect(path)
    db.execute("""CREATE TABLE IF NOT EXISTS soc_monitor (
        id INTEGER PRIMARY KEY, checked INTEGER, message TEXT)""")
    return db


def latest(path):
    path = Path(path)
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='soc_monitor'").fetchone():
            return None
        return db.execute("SELECT checked,message FROM soc_monitor WHERE id=1").fetchone()


def health(path):
    try:
        row = latest(path)
    except (sqlite3.Error, OSError):
        return {"active": False, "label": "상태 확인 불가"}
    if not row:
        return {"active": False, "label": "수집 대기"}
    checked, message = row
    if not 0 <= time() - checked <= 90:
        return {"active": False, "label": "수집 응답 없음"}
    if not message.startswith("SSH 저널 "):
        return {"active": False, "label": "수집 오류"}
    return {"active": True, "label": "작동 중"}


def poll(path):
    state = "ok"
    try:
        cases, rows = soc.scan(path)
        message = f"SSH 저널 {rows}건 · 탐지 조건 일치 {cases}건"
        if rows >= 1000:
            state = "limit"
            message += " · 최근 1,000건 제한 도달"
    except (system.ReadError, ValueError) as exc:
        state = "error"
        message = f"수집 오류 · {exc}"
    with closing(status_db(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS soc_poll_history (minute INTEGER PRIMARY KEY,state TEXT NOT NULL)")
        minute = int(time()) // 60
        db.execute("INSERT OR REPLACE INTO soc_poll_history VALUES(?,?)", (minute, state))
        db.execute("DELETE FROM soc_poll_history WHERE minute<?", (minute - 1439,))
        db.execute("INSERT OR REPLACE INTO soc_monitor VALUES(1, strftime('%s','now'), ?)", (message,))


def coverage(path):
    minute = int(time()) // 60
    states = {}
    with closing(status_db(path)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='soc_poll_history' AND type='table'").fetchone():
            states = dict(db.execute("SELECT minute,state FROM soc_poll_history WHERE minute BETWEEN ? AND ?",
                                     (minute - 29, minute)))
    return [(m * 60, states.get(m, "unknown")) for m in range(minute - 29, minute + 1)]


def monitor(path):
    while True:
        try:
            poll(path)
        except (sqlite3.Error, OSError):
            logging.exception("SOC monitor storage unavailable")
        sleep(60)
