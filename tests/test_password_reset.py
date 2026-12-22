"""Reset a password with a forced change. The secret must never reach argv, the session or the audit DB."""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import audit, basic_controls, lac_admin, management, system
from web.app import create_app

SECRET = "Lab-Reset-7381-quiet"


def person(uid=2001, name="student01"):
    return SimpleNamespace(pw_uid=uid, pw_name=name, pw_gid=uid)


class PasswordRules(unittest.TestCase):
    def test_rules_reject_short_control_name_and_repetition(self):
        self.assertIsNone(lac_admin.password_problem("student01", SECRET))
        for bad in ("short-11ch", "a" * 129, "line\nbreak-12345", "tab\there-12345", "xxStudent01-2024", "abababababab"):
            with self.subTest(bad=bad):
                problem = lac_admin.password_problem("student01", bad)
                self.assertIsNotNone(problem)
                self.assertNotIn(bad, problem)


class PasswordPlan(unittest.TestCase):
    def plan(self, uid=2001):
        with patch.object(management, "account", return_value=person(uid)), \
             patch.object(management.os, "geteuid", return_value=1000):
            return management.plan("user-password", {"user": "student01"})

    def test_plan_targets_regular_accounts_and_carries_no_secret(self):
        prepared = self.plan()
        self.assertEqual(prepared.helper, ("user-password", "student01", "2001"))
        self.assertEqual(prepared.args, (lac_admin.CHPASSWD,))
        self.assertIn("다음 로그인 때 비밀번호를 직접 바꿔야", prepared.note)
        self.assertIn("user-password", management.HIGH_RISK)
        for uid in (1000, 0, 70000):
            with self.subTest(uid=uid), self.assertRaises(ValueError):
                self.plan(uid)

    def test_secret_goes_through_stdin_only(self):
        prepared = self.plan()
        seen = {}

        def fake_run(*args, stdin=None, **kwargs):
            seen["args"] = args
            seen["input"] = os.read(stdin, 1024).decode()
            return "verified\n"

        with patch.object(basic_controls, "current_helper", return_value=True), \
             patch.object(basic_controls, "run", side_effect=fake_run):
            outcome = basic_controls.execute(prepared, {"user": "student01", "password": SECRET})
        self.assertTrue(outcome.startswith("실제 변경 완료"), outcome)
        self.assertEqual(seen["input"], SECRET + "\n")
        self.assertNotIn(SECRET, " ".join(seen["args"]))
        self.assertEqual(seen["args"][-3:], ("user-password", "student01", "2001"))

    def test_policy_rejection_and_old_helper(self):
        prepared = self.plan()
        error = system.ReadError("error", "pkexec", 3)
        with patch.object(basic_controls, "current_helper", return_value=True), \
             patch.object(basic_controls, "run", side_effect=error):
            self.assertIn("비밀번호 정책", basic_controls.execute(prepared, {"password": SECRET}))
        with patch.object(basic_controls, "installed", return_value=True), \
             patch.object(basic_controls, "current_helper", return_value=False), \
             patch.object(basic_controls, "run") as runner:
            self.assertIn("권한 도구", basic_controls.execute(prepared, {"password": SECRET}))
            runner.assert_not_called()


class HelperReset(unittest.TestCase):
    def test_helper_feeds_chpasswd_by_stdin_and_requires_forced_change(self):
        entries = iter([["student01", "$y$old", "19700", "0"], ["student01", "$y$new", "0", "0"]])
        calls = []
        with patch.object(lac_admin.pwd, "getpwnam", return_value=person()), \
             patch.object(lac_admin.sys, "stdin", SimpleNamespace(read=lambda size: SECRET + "\n")), \
             patch.object(lac_admin, "shadow_fields", side_effect=lambda name: next(entries)), \
             patch.object(lac_admin.subprocess, "run") as chpasswd, \
             patch.object(lac_admin, "call", side_effect=lambda *args, **kw: calls.append(args) or ""):
            lac_admin.dispatch(1000, "user-password", ["student01", "2001"])
        self.assertEqual(chpasswd.call_args.args[0], (lac_admin.CHPASSWD,))
        self.assertEqual(chpasswd.call_args.kwargs["input"], f"student01:{SECRET}\n")
        self.assertEqual(calls, [(lac_admin.CHAGE, "-d", "0", "student01")])

    def test_helper_refuses_caller_wrong_uid_and_unchanged_hash(self):
        with patch.object(lac_admin.pwd, "getpwnam", return_value=person()):
            for uid, expected in ((2001, "2001"), (1000, "2002")):
                with self.subTest(uid=uid), self.assertRaises(ValueError):
                    lac_admin.dispatch(uid, "user-password", ["student01", expected])
        same = ["student01", "$y$same", "0", "0"]
        with patch.object(lac_admin.pwd, "getpwnam", return_value=person()), \
             patch.object(lac_admin.sys, "stdin", SimpleNamespace(read=lambda size: SECRET)), \
             patch.object(lac_admin, "shadow_fields", return_value=same), \
             patch.object(lac_admin.subprocess, "run"), patch.object(lac_admin, "call", return_value=""), \
             self.assertRaises(ValueError):
            lac_admin.dispatch(1000, "user-password", ["student01", "2001"])
        with patch.object(lac_admin.pwd, "getpwnam", return_value=person()), \
             patch.object(lac_admin.sys, "stdin", SimpleNamespace(read=lambda size: SECRET)), \
             patch.object(lac_admin, "shadow_fields", return_value=same), \
             patch.object(lac_admin.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "chpasswd")), \
             self.assertRaises(lac_admin.Rejected):
            lac_admin.dispatch(1000, "user-password", ["student01", "2001"])


class PasswordFlow(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Path(self.directory.name) / "audit.sqlite3"
        self.client = create_app({"TESTING": True, "AUDIT_DB": self.db, "ADMIN_LIVE": True}).test_client()
        self.patches = [patch.object(management, "account", return_value=person()),
                        patch.object(management.os, "geteuid", return_value=1000),
                        patch.object(basic_controls, "current_helper", return_value=True),
                        patch.object(basic_controls, "schedules", return_value=("예약 없음", "예약 없음"))]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.directory.cleanup()

    def value(self, response, key):
        return re.search(f'name="{key}" value="([^"]+)"', response.get_data(as_text=True))[1]

    def preview(self):
        csrf = self.value(self.client.get("/manage"), "csrf")
        response = self.client.post("/manage", data={"operation": "user-password", "user": "student01",
                                                     "password": SECRET, "csrf": csrf})
        return csrf, response

    def test_mismatch_keeps_the_preview_and_runs_nothing(self):
        csrf, preview = self.preview()
        page = preview.get_data(as_text=True)
        self.assertIn('type="password" name="password"', page)
        self.assertIn('autocomplete="new-password"', page)
        with patch.object(basic_controls, "run") as runner:
            response = self.client.post("/manage/apply", data={"csrf": csrf, "confirm": "yes", "entry": self.value(preview, "entry"),
                                                               "password": SECRET, "password_confirm": SECRET + "x"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("두 비밀번호가 다릅니다", response.get_data(as_text=True))
        self.assertIn('name="password"', response.get_data(as_text=True))
        runner.assert_not_called()

    def test_secret_is_absent_from_session_audit_and_page(self):
        csrf, preview = self.preview()
        with self.client.session_transaction() as saved:
            self.assertNotIn(SECRET, repr(dict(saved)))
        with patch.object(basic_controls, "run", side_effect=lambda *a, stdin=None, **k: os.read(stdin, 1024) and "verified\n"):
            applied = self.client.post("/manage/apply", data={"csrf": csrf, "confirm": "yes", "entry": self.value(preview, "entry"),
                                                              "password": SECRET, "password_confirm": SECRET})
            self.assertEqual(applied.status_code, 303)
            page = self.client.get(applied.headers["Location"]).get_data(as_text=True)
        self.assertIn("다음 로그인 때 변경 요구 확인", page)
        self.assertNotIn(SECRET, page)
        with self.client.session_transaction() as saved:
            self.assertNotIn(SECRET, repr(dict(saved)))
        self.assertNotIn(SECRET.encode(), self.db.read_bytes())
        entry = audit.history(self.db)[0]
        self.assertTrue(entry[3].startswith("실제 변경 완료"))


if __name__ == "__main__":
    unittest.main()
