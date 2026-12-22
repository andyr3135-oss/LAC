"""Exercise administration validation, audit, and a real temporary chmod."""
import pwd
import re
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import audit, basic_controls, management, system
from web.app import create_app

PROFILE = "a1b2c3d4-e5f6-4b1b-8a8a-0123456789ab"


class ManagementPlanTests(unittest.TestCase):
    def test_listener_visibility_and_shared_socket(self):
        sample = (
            'tcp LISTEN 0 128 [::]:8080 [::]:* users:(("app",pid=21,fd=3),("app",pid=22,fd=3)) cgroup:/system.slice/app.service\n'
            'udp UNCONN 0 0 *:5353 *:* cgroup:/user.slice/user-1000.slice/user@1000.service/app.slice/test.service'
        )
        with patch.object(system, "run", return_value=sample):
            rows = system.socket_owners()
        self.assertEqual([row[3] for row in rows], ["21", "22", "—"])
        self.assertEqual(rows[0][-1], "app.service")
        self.assertEqual(rows[2][-1], "—")

    def test_service_boot_change_is_independent_of_runtime(self):
        for operation, before, after in [("enable", "disabled", "enabled"), ("disable", "enabled", "disabled")]:
            with patch.object(management, "run", return_value=before):
                plan = management.plan("service-" + operation, {"unit": "lac-test.service"})
            self.assertEqual(plan.args, (management.SYSTEMCTL, operation, "lac-test.service"))
            self.assertIn("--property=UnitFileState", plan.verify)
            with patch.object(management, "run_result", return_value=system.CommandResult(plan.verify, after, 0)):
                self.assertTrue(management.verify_service(plan)[1]["verified"])
        for state in ("static", "masked", "enabled", ""):
            with patch.object(management, "run", return_value=state), self.assertRaises(ValueError):
                management.plan("service-enable", {"unit": "lac-test.service"})

    def test_service_readback(self):
        for operation, state, verified in [("restart", "active", True), ("stop", "inactive", True),
                                           ("start", "failed", False), ("reload", "active", True)]:
            plan = management.plan("service-" + operation, {"unit": "lac-test.service"})
            result = system.CommandResult(plan.verify, state + "\n", 0)
            steady = {"ActiveState": state, "SubState": "running", "Result": "success", "ExecMainCode": "0",
                      "ExecMainStatus": "0", "NRestarts": "0"}
            with patch.object(management, "run_result", return_value=result) as read, \
                 patch.object(management, "service_status", return_value=steady), \
                 patch.object(management, "SETTLE_SECONDS", 0.05), patch.object(management, "SETTLE_INTERVAL", 0.01):
                _, details = management.verify_service(plan)
            read.assert_called_once_with(*plan.verify)
            self.assertEqual(details["verified"], verified)

    def test_account_group_and_service_plans(self):
        with patch.object(management.os, "geteuid", return_value=1000), \
             patch.object(management, "account", return_value=SimpleNamespace(pw_uid=1001, pw_gid=2000)), \
             patch.object(management, "group", return_value=SimpleNamespace(gr_gid=2100)):
            operations = {
                "user-add": ({"user": "student"}, "useradd"),
                "user-delete": ({"user": "student"}, "userdel"),
                "group-add": ({"group": "lab"}, "groupadd"),
                "group-rename": ({"group": "lab", "new_group": "lab2"}, "groupmod"),
                "group-delete": ({"group": "lab"}, "groupdel"),
                "member-add": ({"user": "student", "group": "lab"}, "usermod"),
                "member-remove": ({"user": "student", "group": "lab"}, "gpasswd"),
                "primary-group": ({"user": "student", "group": "lab"}, "usermod"),
                "service-start": ({"unit": "ssh.service"}, "systemctl"),
                "service-stop": ({"unit": "ssh.service"}, "systemctl"),
                "service-restart": ({"unit": "ssh.service"}, "systemctl"),
            }
            for action, (values, program) in operations.items():
                with self.subTest(action=action):
                    prepared = management.plan(action, values)
                    self.assertEqual(Path(prepared.args[0]).name, program)
                    self.assertTrue(prepared.requires_admin)
        with self.assertRaises(ValueError):
            management.plan("user-add", {"user": "--root"})
        with self.assertRaises(ValueError):
            management.plan("service-start", {"unit": "ssh.service; id"})
        with self.assertRaises(ValueError):
            management.account("root")

    def test_network_save_and_activate_are_separate(self):
        with patch.object(management, "profiles", return_value=[(PROFILE, "Wired connection")]):
            options = {"profile": PROFILE, "address": "192.0.2.20/24", "gateway": "192.0.2.1"}
            fixed = management.plan("network-static", options)
            self.assertEqual(fixed.args[1:5], ("connection", "modify", "uuid", PROFILE))
            self.assertEqual(fixed.args[-2:], ("ipv4.gateway", "192.0.2.1"))
            self.assertIn("auto", management.plan("network-dhcp", options).args)
            self.assertIn("up", management.plan("network-activate", options).args)
            for gateway in ("192.0.2.20", "198.51.100.1", "192.0.2.0", "192.0.2.255"):
                with self.assertRaises(ValueError):
                    management.plan("network-static", {**options, "gateway": gateway})
            with self.assertRaises(ValueError):
                management.plan("network-static", {**options, "address": "192.0.2.20"})

    def test_permissions_only_on_pinned_owned_files(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            target = home / "sample"
            target.write_text("temporary")
            target.chmod(0)
            (home / "link").symlink_to(target)
            with patch.object(pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=temp)):
                values = {"mode": "640", "path": "sample"}
                prepared = management.plan("permissions", values)
                self.assertIn("완료", management.execute(prepared, values))
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
                with self.assertRaises(ValueError):
                    management.execute(prepared, values)
                for path in ("../sample", "/etc/passwd", "link"):
                    with self.subTest(path=path), self.assertRaises(ValueError):
                        management.plan("permissions", {**values, "path": path})


class ManagementWebTests(unittest.TestCase):
    def test_group_and_user_actions_keep_selected_context(self):
        fixtures = {
            ("getent", "passwd"): (
                "alice:x:2000:2100::/home/alice:/bin/bash\n"
                "bob:x:2001:2200::/home/bob:/bin/bash\n"
                "carol:x:2002:2200::/home/carol:/bin/bash\n"
            ),
            ("getent", "group"): "lab:x:2100:bob\nother:x:2200:\n",
        }
        with tempfile.TemporaryDirectory() as temp, patch.object(
            system, "run", side_effect=lambda *args: fixtures[args]
        ), patch.object(management, "account", return_value=SimpleNamespace(pw_uid=2001, pw_gid=2200)), patch.object(
            management, "group", return_value=SimpleNamespace(gr_gid=2100)
        ):
            app = create_app({"TESTING": True, "AUDIT_DB": Path(temp) / "audit.sqlite3"})
            client = app.test_client()
            group_page = client.get("/groups?group=lab").get_data(as_text=True)
            self.assertIn("구성원 추가", group_page)
            self.assertIn("operation=member-remove&amp;group=lab&amp;user=bob", group_page)
            self.assertIn("operation=group-rename&amp;group=lab", group_page)
            self.assertNotIn("operation=member-remove&amp;group=lab&amp;user=alice", group_page)

            add = client.get("/manage?operation=member-add&group=lab&focus=group").get_data(as_text=True)
            self.assertIn('<option value="lab" selected>', add)
            self.assertIn('<option value="carol">', add)
            self.assertNotIn('<option value="alice">', add)
            self.assertNotIn('<option value="bob">', add)

            remove = client.get("/manage?operation=member-remove&group=lab&user=bob&focus=group").get_data(as_text=True)
            self.assertIn('<option value="bob" selected>', remove)
            csrf = re.search(r'name="csrf" value="([^"]+)"', remove)[1]
            review = client.post("/manage", data={
                "operation": "member-remove", "group": "lab", "user": "bob", "focus": "group", "csrf": csrf,
            }).get_data(as_text=True)
            self.assertIn("변경 내용 확인", review)
            self.assertIn("<dd>bob</dd>", review)
            self.assertIn("<dd>lab</dd>", review)
            self.assertIn('href="/groups?group=lab"', review)
            self.assertIn("/usr/bin/gpasswd --delete bob lab", review)
            user_page = client.get("/accounts?user=bob").get_data(as_text=True)
            self.assertIn("operation=primary-group&amp;user=bob", user_page)
            self.assertIn("operation=member-remove&amp;group=lab&amp;user=bob", user_page)

    def test_guarded_form_then_audited_command(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "audit.sqlite3"
            app = create_app({"TESTING": True, "AUDIT_DB": db, "ADMIN_LIVE": True})
            client = app.test_client()
            html = client.get("/manage").get_data(as_text=True)
            csrf = re.search(r'name="csrf" value="([^"]+)"', html)[1]
            with patch.object(basic_controls, "current_helper", return_value=True), \
                 patch.object(basic_controls, "schedules", return_value=[]), \
                 patch.object(basic_controls, "run", return_value="executed") as runner, \
                 patch.object(management, "run_result", return_value=system.CommandResult(
                     (), "lac_student:x:2001:2001::/home/lac_student:/bin/bash", 0)):
                preview = client.post("/manage", data={"operation": "user-add", "user": "lac_student", "csrf": csrf})
                self.assertEqual(preview.status_code, 200)
                runner.assert_not_called()
                page = preview.get_data(as_text=True)
                self.assertIn("/usr/sbin/useradd --create-home", page)
                entry = re.search(r'name="entry" value="(\d+)"', page)[1]
                apply = {"entry": entry, "csrf": csrf, "confirm": "yes"}
                self.assertEqual(client.post("/manage/apply", data={**apply, "csrf": "bad"}).status_code, 400)
                self.assertEqual(client.post("/manage/apply", data=apply, environ_base={"REMOTE_ADDR": "192.0.2.5"}).status_code, 403)
                app.config["ADMIN_LIVE"] = False
                self.assertEqual(client.post("/manage/apply", data=apply).status_code, 403)
                app.config["ADMIN_LIVE"] = True
                result = client.post("/manage/apply", data=apply, follow_redirects=True)
                self.assertIn("실제 변경 완료", result.get_data(as_text=True))
                self.assertEqual(client.post("/manage/apply", data=apply).status_code, 409)
                runner.assert_called_once_with(
                    "/usr/bin/pkexec", "--disable-internal-agent", basic_controls.HELPER,
                    "user-add", "lac_student", timeout=180,
                )
            history = audit.history(db)
            self.assertEqual(len(history), 2)
            self.assertEqual(history[1][3], audit.OUTCOME)
            self.assertIn("실제 변경 완료", history[0][3])
            detail = audit.details(db, [history[0][0]])[history[0][0]]
            self.assertTrue(detail["verification"]["verified"])
            self.assertNotIn("/home/", detail["verification"]["output"])
