import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from core import soc
from web.app import create_app


class SocTests(TestCase):
    def test_incident_lifecycle(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "audit.sqlite3"
            app = create_app({"TESTING": True, "AUDIT_DB": path})
            client = app.test_client()
            self.assertEqual(client.get("/soc").status_code, 200)
            self.assertEqual(client.post("/soc").status_code, 400)
            with client.session_transaction() as session:
                csrf = session["csrf"]
            lines = []
            for second, action in enumerate(["Failed"] * 5 + ["Accepted"], start=600):
                lines.append(json.dumps({"_COMM": "sshd", "__REALTIME_TIMESTAMP": str(second * 1000000),
                                         "MESSAGE": f"{action} password for demo from 192.0.2.8 port 2022 ssh2"}))
            with patch.object(soc.system, "run", return_value="\n".join(lines)):
                for _ in range(2):
                    response = client.post("/soc", data={"action": "scan", "csrf": csrf}, follow_redirects=True)
                    self.assertIn("후속 로그인 관측", response.get_data(as_text=True))
            case, = soc.recent(path)
            self.assertEqual(case["failures"], 5)
            with patch.dict(os.environ, {"LAC_SOC_MODEL": "fixture"}), patch("core.soc.http.client.HTTPConnection") as http:
                response = http.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = json.dumps({"response": "접속 일정을 확인하세요."}).encode()
                result = client.post("/soc", data={"csrf": csrf, "case": case["id"], "action": "explain"})
                self.assertIn("접속 일정을 확인하세요.", result.get_data(as_text=True))
                payload = json.loads(http.return_value.request.call_args.args[2])
                self.assertNotIn(case["source"], payload["prompt"])

            def stage(name):
                return client.post("/soc", data={"csrf": csrf, "case": case["id"], "stage": name}).status_code
            self.assertEqual(stage("대응 검증 완료"), 409)
            self.assertEqual(stage("조사 중"), 303)
            self.assertEqual(stage("정상 활동 확인"), 303)
            self.assertEqual(stage("조사 중"), 409)

    def test_approved_response_and_direct_policy_readback(self):
        from core import soc_response as response
        from contextlib import closing
        from unittest.mock import Mock
        with TemporaryDirectory() as directory:
            path = Path(directory) / "audit.sqlite3"
            with closing(soc.incidents(path)) as db, db:
                db.execute("""INSERT INTO soc_cases(source,bucket,failures,first_seen,last_seen)
                              VALUES('192.0.2.8',1,5,600,605)""")
            runner = Mock(return_value="")
            def act(action, owner="local", enabled=True):
                response.act(path, 1, action, owner, enabled, runner)
            with self.assertRaises(response.Conflict):
                act("execute")
            act("preview")
            act("reject")
            with self.assertRaises(response.Conflict):
                act("execute")
            act("preview")
            act("approve")
            for owner, enabled in (("other", True), ("local", False)):
                with self.assertRaises(response.Conflict):
                    act("execute", owner, enabled)
            runner.assert_not_called()
            act("execute")
            runner.assert_called_once_with(*response.rule("192.0.2.8"))
            with self.assertRaises(response.Conflict):
                act("execute")
            runner.return_value = "Status: inactive"
            act("verify")
            case, plan, _, _ = response.read(path, 1)
            self.assertEqual(plan["status"], "규칙 미확인")
            self.assertEqual(case["stage"], "조사 중")
            self.assertFalse(soc.advance(path, 1, "대응 검증 완료"))
            runner.return_value = "Status: active\n[ 1] 22/tcp DENY IN 192.0.2.8"
            act("verify")
            case, plan, history, _ = response.read(path, 1)
            self.assertEqual(case["stage"], "대응 검증 완료")
            self.assertEqual(plan["status"], "정책 확인")
            self.assertEqual(history[-1]["detail"], "[ 1] 22/tcp DENY IN 192.0.2.8")
            self.assertIsNone(response.policy_line(runner.return_value, "192.0.2.80"))

    def test_visual_response_example_isolated(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "live.sqlite3"
            client = create_app({"TESTING": True, "ARCHIVE_TESTS": True, "AUDIT_DB": path}).test_client()
            for step in range(5):
                with patch("core.soc_response.system.run", side_effect=AssertionError):
                    result = client.get(f"/learn/soc/response?step={step}")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.get_data(as_text=True).count('class="observed"'), 6 + step)
            self.assertFalse(path.exists())

    def test_collector_indicator_uses_recent_success(self):
        from core import soc_monitor
        from contextlib import closing
        with TemporaryDirectory() as directory, patch.object(soc_monitor, "time", return_value=1200):
            path = Path(directory) / "audit.sqlite3"
            client = create_app({"TESTING": True, "AUDIT_DB": path}).test_client()
            self.assertEqual(client.get("/soc/health").json["label"], "수집 대기")
            self.assertFalse(path.exists())
            for stamp, message, active, label in [
                (1199, "SSH 저널 0건 · 탐지 조건 일치 0건", True, "작동 중"),
                (1199, "수집 오류 · 권한 부족", False, "수집 오류"),
                (1100, "SSH 저널 4건", False, "수집 응답 없음"),
            ]:
                with closing(soc_monitor.status_db(path)) as db, db:
                    db.execute("INSERT OR REPLACE INTO soc_monitor VALUES(1,?,?)", (stamp, message))
                self.assertEqual(client.get("/soc/health").json, {"active": active, "label": label})
                self.assertIn(f'data-active="{"yes" if active else "no"}"', client.get("/").get_data(as_text=True))
            self.assertEqual(client.get("/firewall").status_code, 200)

    def test_success_in_next_poll_and_bucket(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "soc.db"
            def entries(action, seconds):
                return "\n".join(json.dumps({"_COMM": "sshd", "__REALTIME_TIMESTAMP": str(t * 1000000),
                    "MESSAGE": f"{action} password for demo from 192.0.2.9 port 1234 ssh2"}) for t in seconds)
            soc.ingest(path, entries("Failed", range(595, 600)))
            soc.ingest(path, entries("Accepted", [1200]))
            self.assertEqual(soc.recent(path)[0]["success_seen"], 0)
            for _ in range(2):
                soc.ingest(path, entries("Accepted", [601]))
            view = soc.workbench(path, "192.0.2.9", "urgent")
            self.assertEqual(view["totals"]["urgent"], 1)
            self.assertEqual(len(view["cases"]), 1)
            from core.soc_response import read
            self.assertEqual(len(read(path, view["cases"][0]["id"])[3]), 6)

    def test_searches_all_incidents_before_pagination(self):
        from contextlib import closing
        with TemporaryDirectory() as directory:
            path = Path(directory) / "soc.db"
            with closing(soc.incidents(path)) as db, db:
                db.executemany("""INSERT INTO soc_cases(source,bucket,failures,first_seen,last_seen,success_seen)
                    VALUES(?,1,5,?,?,?)""", ((f"192.0.2.{i}", i, i, int(i == 1)) for i in range(1, 131)))
            view = soc.workbench(path)
            self.assertEqual((view["cases"][0]["id"], view["pages"], view["count"]), (1, 6, 130))
            self.assertEqual(soc.workbench(path, "#2 ")["count"], 1)
            self.assertEqual(len(soc.workbench(path, page=999)["cases"]), 5)

    def test_poll_history_distinguishes_no_data_and_missing_poll(self):
        from core import soc_monitor
        with TemporaryDirectory() as directory, patch.object(soc_monitor, "time", return_value=36000):
            path = Path(directory) / "soc.db"
            self.assertTrue(all(state == "unknown" for _, state in soc_monitor.coverage(path)))
            for result, expected in [((0, 0), "ok"), ((1, 1000), "limit")]:
                with patch.object(soc, "scan", return_value=result):
                    soc_monitor.poll(path)
                self.assertEqual(soc_monitor.coverage(path)[-1][1], expected)
            with patch.object(soc, "scan", side_effect=ValueError("bad input")):
                soc_monitor.poll(path)
            self.assertEqual(soc_monitor.coverage(path)[-1][1], "error")


class SshOriginTests(TestCase):
    """The login name is chosen by the client and may look like a log line."""

    def cases(self, *messages):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "audit.sqlite3"
            soc.ingest(path, "\n".join(json.dumps({"_COMM": "sshd", "__REALTIME_TIMESTAMP": str((600 + i) * 1000000),
                                                   "MESSAGE": message}) for i, message in enumerate(messages)))
            return [(case["source"], case["failures"], case["success_seen"]) for case in soc.recent(path)]

    def test_name_cannot_blame_another_address(self):
        # Written by OpenSSH 8.9 for: ssh -l 'a from 198.51.100.7 port 22 ssh2' (addresses replaced)
        forged = "Failed password for invalid user a from 198.51.100.7 port 22 ssh2 from 203.0.113.9 port 40984 ssh2"
        self.assertEqual(self.cases(*[forged] * 5), [("203.0.113.9", 5, 0)])
        self.assertEqual(self.cases(*[forged.replace("203.0.113.9", "2001:db8::9")] * 5), [("2001:db8::9", 5, 0)])

    def test_name_with_spaces_is_counted(self):
        self.assertEqual(self.cases(*["Failed password for invalid user a b from 203.0.113.9 port 4 ssh2"] * 5),
                         [("203.0.113.9", 5, 0)])

    def test_key_details_and_keyboard_interactive(self):
        failed = ["Failed keyboard-interactive/pam for demo from 203.0.113.9 port 4 ssh2"] * 4 + [
            "Failed publickey for demo from 203.0.113.9 port 4 ssh2: ED25519-CERT SHA256:x ID k from 198.51.100.7 port 1 ssh2"]
        accepted = "Accepted publickey for demo from 203.0.113.9 port 4 ssh2: ED25519 SHA256:abc"
        self.assertEqual(self.cases(*failed, accepted), [("203.0.113.9", 5, 1)])
