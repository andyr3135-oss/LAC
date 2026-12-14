"""Incident-bound, approved SSH containment and independent UFW readback."""
import ipaddress
import re
from contextlib import closing

from core import audit, firewall, privilege, soc, system


class Conflict(ValueError):
    pass


def target(source):
    address = ipaddress.ip_address(source)
    if address.is_loopback or address.is_multicast or address.is_unspecified or address.is_link_local or "%" in source:
        raise Conflict("이 주소는 차단 대상으로 사용할 수 없습니다.")
    return str(address)


def rule(source):
    return firewall.rule_args("tcp", "22", "deny", target(source))


def ufw(*args):
    if not firewall.available():
        raise Conflict("UFW 또는 PolicyKit 관리자 인증을 사용할 수 없습니다.")
    command = (firewall.UFW, *args) if args == ("status", "numbered") else (firewall.basic_controls.HELPER, "firewall", *args)
    return system.run(privilege.PKEXEC, "--disable-internal-agent", *command,
                      timeout=privilege.AUTH_TIMEOUT)


def connection(path):
    db = soc.incidents(path)
    db.execute("""CREATE TABLE IF NOT EXISTS soc_response (
        case_id INTEGER PRIMARY KEY, status TEXT NOT NULL, detail TEXT NOT NULL, owner TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS soc_history (
        id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL, at TEXT DEFAULT CURRENT_TIMESTAMP,
        status TEXT NOT NULL, detail TEXT NOT NULL)""")
    return db


def read(path, case_id):
    with closing(connection(path)) as db:
        case = db.execute("SELECT * FROM soc_cases WHERE id=?", (case_id,)).fetchone()
        plan = db.execute("SELECT * FROM soc_response WHERE case_id=?", (case_id,)).fetchone()
        history = db.execute("SELECT * FROM soc_history WHERE case_id=? ORDER BY id", (case_id,)).fetchall()
        evidence = db.execute("SELECT * FROM soc_evidence WHERE case_id=? ORDER BY stamp,kind", (case_id,)).fetchall()
        return case, plan, history, evidence


def record(db, case_id, state, detail):
    db.execute("INSERT INTO soc_history(case_id,status,detail) VALUES(?,?,?)", (case_id, state, detail))
    audit.ensure_audit(db)
    audit.insert(db, f"SOC #{case_id} · {state}", detail)


def policy_line(output, address):
    if "Status: active" not in output.splitlines():
        return None
    for line in output.splitlines():
        fields = re.fullmatch(r"\s*\[\s*\d+\]\s+22/tcp(?:\s+\(v6\))?\s+DENY IN\s+(\S+)\s*", line)
        if fields:
            try:
                source = ipaddress.ip_network(fields[1], strict=False)
                if source.num_addresses == 1 and str(source.network_address) == address:
                    return line.strip()
            except ValueError:
                continue
    return None


def act(path, case_id, action, owner, allow_live, runner=ufw):
    with closing(connection(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        case = db.execute("SELECT * FROM soc_cases WHERE id=?", (case_id,)).fetchone()
        plan = db.execute("SELECT * FROM soc_response WHERE case_id=?", (case_id,)).fetchone()
        if not case or case["stage"] not in soc.STAGES[:2]:
            raise Conflict("열린 사건에서 진행하세요.")
        source = target(case["source"])
        command = rule(source)
        status = plan["status"] if plan else None
        allowed = {"preview": (None, "반려", "규칙 미확인"), "approve": ("미리보기",), "reject": ("미리보기", "승인"),
                   "execute": ("승인",), "verify": ("실행 중", "명령 완료", "결과 미확인", "검증 보류", "규칙 미확인")}
        if action not in allowed or status not in allowed[action]:
            raise Conflict("사건 상태가 바뀌었습니다. 화면을 다시 확인하세요.")
        if action == "verify" and status == "실행 중":
            running = db.execute("""SELECT 1 FROM soc_history WHERE case_id=? AND status='실행 중'
                AND at >= datetime('now','-2 minutes') LIMIT 1""", (case_id,)).fetchone()
            if running:
                raise Conflict("실행 결과를 기다리고 있습니다. 잠시 후 정책을 다시 조회하세요.")
        if action == "execute" and plan["owner"] != owner:
            raise Conflict("승인한 세션에서 실행하세요.")
        if action in ("execute", "verify") and not allow_live:
            raise Conflict("실제 방화벽 작업이 비활성 상태입니다.")
        state, detail = {
            "preview": ("미리보기", "ufw " + " ".join(command)),
            "approve": ("승인", f"{source} → TCP/22 차단 승인"),
            "reject": ("반려", "담당자가 차단 계획을 반려했습니다."),
            "execute": ("실행 중", "PolicyKit 인증 및 명령 실행 요청"),
            "verify": ("검증 요청", "ufw status numbered"),
        }[action]
        # Reserve execution before crossing the system privilege boundary.
        if action != "verify":
            db.execute("""INSERT INTO soc_response VALUES(?,?,?,?) ON CONFLICT(case_id)
                DO UPDATE SET status=excluded.status, detail=excluded.detail, owner=excluded.owner""",
                       (case_id, state, detail, owner))
            db.execute("UPDATE soc_cases SET stage='조사 중' WHERE id=?", (case_id,))
        record(db, case_id, state, detail)
    if action not in ("execute", "verify"):
        return
    try:
        if action == "execute":
            runner(*command)
            state, detail = "명령 완료", "UFW 명령 종료 코드 0 · 정책 재조회 필요"
        else:
            match = policy_line(runner("status", "numbered"), source)
            state, detail = ("정책 확인", match) if match else ("규칙 미확인", "활성 UFW에서 일치하는 규칙을 확인하지 못했습니다.")
    except (system.ReadError, Conflict) as exc:
        state = "결과 미확인" if action == "execute" else "검증 보류"
        detail = str(exc)
    with closing(connection(path)) as db, db:
        changed = db.execute("UPDATE soc_response SET status=?, detail=? WHERE case_id=? AND status=?",
                             (state, detail, case_id, "실행 중" if action == "execute" else status)).rowcount
        if changed:
            record(db, case_id, state, detail)
            if state == "정책 확인":
                db.execute("UPDATE soc_cases SET stage='대응 검증 완료' WHERE id=?", (case_id,))
