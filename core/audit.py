"""Persist management previews, outcomes and browser-owned exercise results."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import time

from core.firewall import rule_args

VERIFY = "ufw status numbered"
OUTCOME = "SIMULATION · 시스템 변경 없음"
PENDING = "실제 적용 요청 · 처리 중 또는 결과 미확인"


def preview(protocol, port, action, source=None):
    return "ufw " + " ".join(rule_args(protocol, port, action, source))


def connect(path):
    Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return sqlite3.connect(path, timeout=3)


def ensure_audit(db):
    db.execute("""CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY, time TEXT NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL
    )""")


def record(path, rule):
    with closing(connect(path)) as db, db:
        ensure_audit(db)
        return insert(db, rule, OUTCOME)


def record_outcome(path, action, outcome):
    with closing(connect(path)) as db, db:
        ensure_audit(db)
        return insert(db, action, outcome)


def insert(db, rule, outcome):
    cursor = db.execute(
        "INSERT INTO audit(time, action, outcome) VALUES (?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"), rule, outcome),
    )
    return cursor.lastrowid


def begin_apply(path, preview_id):
    with closing(connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS firewall_requests (
            preview_id INTEGER PRIMARY KEY
        )""")
        request = db.execute(
            "INSERT OR IGNORE INTO firewall_requests(preview_id) VALUES (?)", (preview_id,)
        )
        if not request.rowcount:
            return None
        rule = db.execute(
            "SELECT action FROM audit WHERE id = ? AND outcome = ?", (preview_id, OUTCOME)
        ).fetchone()
        if rule is None:
            raise ValueError("유효한 미리보기가 없습니다.")
        entry = insert(db, rule[0], PENDING)
        return rule[0], entry


def finish_apply(path, entry, outcome, details=None):
    with closing(connect(path)) as db, db:
        db.execute("UPDATE audit SET outcome = ? WHERE id = ?", (outcome, entry))
        if details is not None:
            db.execute("""CREATE TABLE IF NOT EXISTS audit_details (
                entry INTEGER PRIMARY KEY, data TEXT NOT NULL
            )""")
            db.execute("INSERT INTO audit_details VALUES (?, ?)", (entry, json.dumps(details, ensure_ascii=False)))


def details(path, ids):
    if not ids or not Path(path).exists():
        return {}
    with closing(connect(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'audit_details'").fetchone():
            return {}
        placeholders = ", ".join("?" for _ in ids)
        rows = db.execute(f"SELECT entry, data FROM audit_details WHERE entry IN ({placeholders})", ids)
        return {entry: json.loads(data) for entry, data in rows}


def shift_review(path, now, *, count_only=False):
    """Apply the same UTC window to the shift summary and its drill-down."""
    with closing(connect(path)) as db:
        ensure_audit(db)
        selection = "count(*)" if count_only else "id, time, action, outcome"
        order = "" if count_only else "ORDER BY id DESC LIMIT 50"
        cursor = db.execute(
            f"""SELECT {selection} FROM audit WHERE time BETWEEN ? AND ?
                AND (outcome = ? OR outcome LIKE '결과 미확인%' OR outcome LIKE '실패%') {order}""",
            ((now - timedelta(days=1)).isoformat(timespec="seconds"), now.isoformat(timespec="seconds"), PENDING)
        )
        return cursor.fetchone()[0] if count_only else cursor.fetchall()


def history(path, *, firewall_only=False):
    if not Path(path).exists():
        return []
    with closing(connect(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit'").fetchone():
            return []
        scope = "WHERE action LIKE 'ufw %'" if firewall_only else ""
        return db.execute(
            f"SELECT id, time, action, outcome FROM audit {scope} ORDER BY id DESC LIMIT 50"
        ).fetchall()


def lookup(path, entry):
    if not Path(path).exists():
        return None
    with closing(connect(path)) as db:
        return db.execute("SELECT id, time, action, outcome FROM audit WHERE id = ?", (entry,)).fetchone()


def save_practice(path, owner, module, label, result):
    created = int(time())
    name, data = result.artifact or (None, None)
    with closing(connect(path)) as db, db:
        ensure_audit(db)
        db.execute("""CREATE TABLE IF NOT EXISTS practices (
            id INTEGER PRIMARY KEY, owner TEXT NOT NULL, module TEXT NOT NULL, label TEXT NOT NULL,
            created INTEGER NOT NULL, failed INTEGER NOT NULL, message TEXT NOT NULL, steps TEXT NOT NULL,
            artifact_name TEXT, artifact BLOB
        )""")
        entry = insert(db, label, "실습 실패" if result.failed else "실습 실행 완료")
        db.execute("""INSERT INTO practices VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (entry, owner, module, label, created, result.failed, result.message,
                    json.dumps(result.steps, ensure_ascii=False), name, data))
        db.execute("DELETE FROM practices WHERE created < ?", (created - 86400,))
        db.execute("""DELETE FROM practices WHERE id IN (
            SELECT id FROM practices WHERE owner = ? AND module = ? ORDER BY id DESC LIMIT -1 OFFSET 5
        )""", (owner, module))
        return entry


def read_practice(path, owner, module, entry=None, *, download=False):
    if not owner or not Path(path).exists():
        return None
    with closing(connect(path)) as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'practices'").fetchone()
        if not exists:
            return None
        filters = "owner = ? AND module = ? AND created >= ?"
        params = (owner, module, int(time()) - 86400)
        if entry is not None:
            filters += " AND id = ?"
            params += (entry,)
        columns = "artifact_name, artifact" if download else "id, label, failed, message, steps, artifact_name"
        row = db.execute(f"SELECT {columns} FROM practices WHERE {filters} ORDER BY id DESC LIMIT 1", params).fetchone()
        if row is None:
            return None
        if download:
            return row if row[0] is not None else None
        entry, label, failed, message, steps, name = row
        return dict(id=entry, label=label, failed=failed, message=message, steps=json.loads(steps), artifact_name=name)
