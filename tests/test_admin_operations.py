"""Exercise the root entry point without running privileged commands."""
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import audit, basic_controls, lac_admin, management, system
from web.app import create_app


class AdminOperations(unittest.TestCase):
    def test_fixed_commands_and_invalid_operands(self):
        with patch.object(lac_admin, "call") as run:
            lac_admin.dispatch(2000, "service-start", ["example.service"])
            run.assert_called_once_with("/usr/bin/systemctl", "start", "example.service", timeout=100)
            run.reset_mock()
            for action, args in (
                ("service-start", ["--now.service"]), ("service-restart", ["../example.service"]),
                ("service-start", ["a.service", "b.service"]), ("service-enable", ["a.service", "--now"]),
                ("service-edit", ["a.service"]), ("package-install", ["bash"]),
                ("package-remove", ["tree", "--force-all"]), ("group-rename", ["staff", "sudo"]),
                ("user-add", ["root"]), ("member-add", ["sample", "adm"]),
                ("group-add", ["-a"]), ("user-add", ["x;id"]),
            ):
                with self.subTest(action=action, args=args), self.assertRaises(ValueError):
                    lac_admin.dispatch(2000, action, args)
            run.assert_not_called()

    def test_target_ids_checked_again_in_helper(self):
        with patch.object(lac_admin, "admin_ids", return_value=(2003, 2020, 2021)), \
             patch.object(lac_admin, "call") as run:
            for ids in ([], ["2002", "2020", "2021"], ["2003", "2020", "2022"]):
                with self.assertRaises(ValueError):
                    lac_admin.dispatch(2000, "member-add", ["sample", "team", *ids])
            run.assert_not_called()
            lac_admin.dispatch(2000, "member-add", ["sample", "team", "2003", "2020", "2021"])
            run.assert_called_once_with("/usr/sbin/usermod", "--append", "--groups", "team", "sample", timeout=100)

    def test_system_and_caller_protection(self):
        for uid, gid in ((0, 2001), (2000, 2001), (2002, 27), (2002, 3000)):
            with self.subTest(uid=uid, gid=gid), self.assertRaises(ValueError):
                lac_admin.admin_ids(2000, "member-add", ["person", "team"],
                                    lambda _: SimpleNamespace(pw_uid=uid, pw_gid=3000),
                                    lambda _: SimpleNamespace(gr_gid=gid))
        with patch.object(lac_admin.os.path, "lexists", return_value=True), self.assertRaises(ValueError):
            management.plan("user-add", {"user": "former"})

    def test_missing_or_outdated_helper_never_falls_back(self):
        prepared = management.plan("service-start", {"unit": "test.service"})
        with patch.object(basic_controls, "current_helper", return_value=False), \
             patch.object(basic_controls, "run") as runner:
            self.assertIn("실패", management.execute(prepared, {}))
            runner.assert_not_called()

    def test_readback_is_independent_and_matches_numeric_ids(self):
        for action, command, response, code, correct in (
            ("member-add", "id", "2000 21001", 0, False),
            ("member-remove", "id", "", 0, False),
            ("primary-group", "id", "2100", 0, True),
            ("user-delete", "getent", "", 2, True),
            ("group-delete", "getent", "team:x:2100:", 0, False),
            ("package-install", "dpkg-query", "unpacked 1.0", 0, False),
            ("package-remove", "dpkg-query", "half-installed 1.0", 0, False),
            ("package-remove", "dpkg-query", "", 1, True),
        ):
            plan = management.Plan((), (command, "team"), target_identity=(2100,), helper=(action, "team"))
            with self.subTest(action=action), patch.object(
                management, "run_result", return_value=system.CommandResult(plan.verify, response, code)
            ):
                self.assertEqual(management.verify_admin(plan)[1]["verified"], correct)

    def test_successful_exit_with_missing_user_is_audited_as_unconfirmed(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "audit.sqlite3"
            client = create_app({"TESTING": True, "AUDIT_DB": db, "ADMIN_LIVE": True}).test_client()
            def value(response, key):
                return re.search(f'name="{key}" value="([^"]+)"', response.get_data(as_text=True))[1]
            with patch.object(basic_controls, "current_helper", return_value=True), \
                 patch.object(basic_controls, "schedules", return_value=[]), \
                 patch.object(basic_controls, "run", return_value="executed"), \
                 patch.object(management, "run_result", return_value=system.CommandResult((), "", 2)):
                csrf = value(client.get("/manage"), "csrf")
                preview = client.post("/manage", data={"operation": "user-add", "user": "lac_absent", "csrf": csrf})
                result = client.post("/manage/apply", data={"csrf": csrf, "confirm": "yes",
                                                            "entry": value(preview, "entry")})
                self.assertEqual(result.status_code, 303)
            entry = audit.history(db)[0]
            self.assertTrue(entry[3].startswith("결과 미확인"))
            self.assertFalse(audit.details(db, [entry[0]])[entry[0]]["verification"]["verified"])
