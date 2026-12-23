"""On-demand triage of local sshd journal events."""
import http.client
import ipaddress
import json
import re
from collections import defaultdict
from contextlib import closing
from sqlite3 import Row
from time import time

from core import audit, system

# The client chooses the login name, and sshd writes it unquoted: it may contain spaces or even
# " from 192.0.2.1 port 22 ssh2". sshd cuts the name at ":", so the last address before the first
# colon after the name is the real one, and only ": details" or the end may follow "ssh2".
_ORIGIN = r"[^:]* from (\S+) port \d+ ssh2(?:: .*)?"
_METHOD = r"(?:password|publickey|keyboard-interactive/pam)"
FAILED = re.compile(rf"Failed {_METHOD} for (?:invalid user )?{_ORIGIN}")
ACCEPTED = re.compile(rf"Accepted {_METHOD} for {_ORIGIN}")
STAGES = ("신규", "조사 중", "정상 활동 확인", "대응 검증 완료")


def incidents(path):
    db = audit.connect(path)
    db.row_factory = Row
    db.execute("""CREATE TABLE IF NOT EXISTS soc_cases (
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, bucket INTEGER NOT NULL,
        failures INTEGER NOT NULL, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
        success_seen INTEGER NOT NULL DEFAULT 0, stage TEXT NOT NULL DEFAULT '신규', UNIQUE(source, bucket))""")
    db.execute("""CREATE TABLE IF NOT EXISTS soc_evidence (
        case_id INTEGER NOT NULL, stamp INTEGER NOT NULL, kind TEXT NOT NULL,
        PRIMARY KEY(case_id,stamp,kind))""")
    return db


def scan(path):
    output = system.run("journalctl", "--no-pager", "--since=-1h", "--lines=1000",
                        "--output=json", "_SYSTEMD_UNIT=ssh.service", "+", "_SYSTEMD_UNIT=sshd.service")
    return ingest(path, output)


def ingest(path, output):
    groups = defaultdict(list)
    successes = defaultdict(list)
    rows = output.splitlines()
    for line in rows:
        if line == "-- No entries --":
            continue
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("Invalid journal entry")
        message = event.get("MESSAGE")
        if event.get("_COMM") not in ("sshd", "sshd-session") or not isinstance(message, str):
            continue
        failure = FAILED.fullmatch(message)
        match = failure or ACCEPTED.fullmatch(message)
        if match:
            try:
                address = str(ipaddress.ip_address(match[1]))
                timestamp = int(event["__REALTIME_TIMESTAMP"])
            except (ValueError, TypeError, KeyError):
                continue
            target = groups if failure else successes
            target[address, timestamp // 600_000_000].append(timestamp)
    matched = 0
    with closing(incidents(path)) as db, db:
        for (address, bucket), times in groups.items():
            if len(times) >= 5:
                matched += 1
                db.execute("""INSERT INTO soc_cases(source,bucket,failures,first_seen,last_seen,success_seen)
                    VALUES(?,?,?,?,?,?) ON CONFLICT(source,bucket) DO UPDATE SET
                    success_seen=max(success_seen,excluded.success_seen),
                    failures=max(failures,excluded.failures), first_seen=min(first_seen,excluded.first_seen),
                    last_seen=max(last_seen,excluded.last_seen)""",
                           (address, bucket, len(times), min(times) // 1_000_000, max(times) // 1_000_000, 0))
                case_id = db.execute("SELECT id FROM soc_cases WHERE source=? AND bucket=?",
                                     (address, bucket)).fetchone()[0]
                db.executemany("INSERT OR IGNORE INTO soc_evidence VALUES(?,?,?)",
                               ((case_id, stamp, "인증 실패") for stamp in times))
        # A success can arrive in a later poll or on the far side of a clock boundary.
        # Associate it only with the nearest preceding failure in a detected incident.
        for (address, bucket), stamps in successes.items():
            for stamp in stamps:
                case = db.execute("""SELECT c.id FROM soc_cases c JOIN soc_evidence e ON e.case_id=c.id
                    WHERE c.source=? AND c.bucket BETWEEN ? AND ? AND e.kind='인증 실패'
                    AND e.stamp>=? AND e.stamp<? ORDER BY e.stamp DESC LIMIT 1""",
                                  (address, bucket - 1, bucket, stamp - 600_000_000, stamp)).fetchone()
                if case:
                    db.execute("UPDATE soc_cases SET success_seen=1 WHERE id=?", (case[0],))
                    db.execute("INSERT OR IGNORE INTO soc_evidence VALUES(?,?,?)", (case[0], stamp, "로그인 성공"))
    return matched, sum(line != "-- No entries --" for line in rows)


def recent(path):
    with closing(incidents(path)) as db:
        return db.execute("SELECT * FROM soc_cases ORDER BY last_seen DESC LIMIT 100").fetchall()


def priority(case):
    if case["success_seen"]:
        return "우선 조사", "같은 출발지에서 인증 실패 이후 로그인 성공"
    return "검토", "같은 출발지에서 10분 구간에 인증 실패 5회 이상"


def workbench(path, query="", scope="all", page=1):
    """Search before pagination so old unresolved incidents remain discoverable."""
    hour = int(time()) // 3600
    filters = {"all": "1", "urgent": "success_seen=1 AND stage IN ('신규','조사 중')",
               "open": "stage IN ('신규','조사 중')", "closed": "stage NOT IN ('신규','조사 중')"}
    where = filters.get(scope, "1") + """ AND instr(lower('#' || id || ' ' || source || ' ' || stage ||
        CASE WHEN success_seen THEN ' 후속 로그인 관측 우선 조사' ELSE ' 검토' END),lower(?))>0"""
    with closing(incidents(path)) as db:
        db.execute("BEGIN")
        totals = db.execute("""SELECT count(*) AS total,
            count(CASE WHEN stage IN ('신규','조사 중') THEN 1 END) AS opened,
            count(CASE WHEN success_seen AND stage IN ('신규','조사 중') THEN 1 END) AS urgent,
            count(DISTINCT CASE WHEN stage IN ('신규','조사 중') THEN source END) AS sources FROM soc_cases""").fetchone()
        count = db.execute("SELECT count(*) FROM soc_cases WHERE " + where, (query,)).fetchone()[0]
        pages = max(1, (count + 24) // 25)
        page = min(max(1, page), pages)
        cases = db.execute("SELECT * FROM soc_cases WHERE " + where + """
            ORDER BY (stage IN ('신규','조사 중')) DESC, success_seen DESC, last_seen DESC, id DESC
            LIMIT 25 OFFSET ?""", (query, (page - 1) * 25)).fetchall()
        counts = dict(db.execute("""SELECT first_seen / 3600, count(*) FROM soc_cases
            WHERE first_seen >= ? AND first_seen < ? GROUP BY first_seen / 3600""",
                                 ((hour - 23) * 3600, (hour + 1) * 3600)))
    trend = [(h * 3600, counts.get(h, 0)) for h in range(hour - 23, hour + 1)]
    return dict(totals=totals, cases=cases, count=count, page_no=page, pages=pages,
                trend=trend, peak=max(counts.values(), default=1), scope=scope, query=query)


def advance(path, case_id, stage):
    if case_id is None or not 0 < case_id < 2**63:
        return False
    previous = {"조사 중": "신규", "정상 활동 확인": "조사 중"}.get(stage)
    with closing(incidents(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='soc_response'").fetchone():
            if db.execute("SELECT 1 FROM soc_response WHERE case_id=? AND status!=?", (case_id, "반려")).fetchone():
                return False
        changed = db.execute("UPDATE soc_cases SET stage=? WHERE id=? AND stage=?",
                             (stage, case_id, previous)).rowcount
        if changed:
            audit.ensure_audit(db)
            audit.insert(db, f"SOC 사건 #{case_id}", stage)
        return bool(changed)

def explain(case, model):
    """Request analyst guidance using only aggregate evidence."""
    prompt = (f"10분 구간의 동일 출발지 SSH 인증 실패 {case['failures']}회. "
              f"실패 뒤 같은 IP의 로그인 성공 관측: {bool(case['success_seen'])}. "
              "한국어로 가능한 정상 원인과 조사자가 확인할 증거를 세 문장으로 설명하세요. "
              "침해를 단정하거나 명령을 제시하지 마세요.")
    payload = json.dumps({"model": model, "prompt": prompt, "stream": False,
                          "options": {"num_predict": 256}})
    with closing(http.client.HTTPConnection("127.0.0.1", 11434, timeout=20)) as connection:
        connection.request("POST", "/api/generate", payload, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Model unavailable")
        result = json.loads(response.read(65537))
        if not isinstance(result, dict) or not isinstance(result.get("response"), str) or not result["response"].strip():
            raise ValueError("Empty model response")
        return result["response"].strip()[:2000]
