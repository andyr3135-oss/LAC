import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import basic_controls as controls, lac_admin as admin, management, files
from web.app import create_app

PROFILE = "a1b2c3d4-e5f6-4b1b-8a8a-0123456789ab"


class BasicTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.db = self.home / "audit.db"
        self.file = self.home / "note.txt"
        self.file.write_text("sample")
        home = patch.object(files.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=temp.name))
        home.start()
        self.addCleanup(home.stop)

    def test_editor_private_preview_and_save(self):
        client = create_app({"TESTING": True, "ADMIN_LIVE": True, "AUDIT_DB": self.db}).test_client()
        html = client.get("/manage?operation=file-edit&path=note.txt").get_data(as_text=True)
        def field(name, source):
            return re.search(r'name="' + name + '" value="([^"]+)"', source)[1]
        data = dict(operation="file-edit", path="note.txt", revision=field("revision", html),
                    content="  수정 예시 & <tag>\n", csrf=field("csrf", html))
        preview = client.post("/manage", data=data)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(self.file.read_text(), "sample")
        confirm = dict(entry=field("entry", preview.get_data(as_text=True)), csrf=data["csrf"], confirm="yes")
        self.assertEqual(client.post("/manage/apply", data=dict(confirm, content="changed")).status_code, 409)
        self.assertEqual(client.post("/manage/apply", data=dict(confirm, content=data["content"])).status_code, 303)
        self.assertEqual(self.file.read_text(), data["content"])
        with client.session_transaction() as state:
            self.assertNotIn("수정 예시", str(dict(state)))
        self.assertNotIn("수정 예시".encode(), self.db.read_bytes())

    def test_editor_rejects_replacement_and_links(self):
        _, revision, _ = controls.read_text("note.txt")
        self.file.write_text("someone else")
        with self.assertRaises(ValueError):
            controls.save_text("note.txt", revision, "changed")
        (self.home / "link").symlink_to(self.file)
        for item in ("link", "../outside", ".hidden"):
            with self.assertRaises(ValueError):
                controls.read_text(item)

    def test_owner_and_account(self):
        person = SimpleNamespace(pw_name="example", pw_uid=20001)
        with patch.object(management, "account", return_value=person), \
                patch.object(management, "group", return_value=SimpleNamespace(gr_gid=20001, gr_name="team")):
            p = management.plan("file-owner", dict(user="example", group="team", path="note.txt"))
            self.assertEqual(p.helper[1], "note.txt")
            self.assertTrue(p.requires_admin)
            with patch.object(admin.pwd, "getpwnam", return_value=person), \
                    patch.object(admin, "call", side_effect=["example P", "", "example L"]) as run:
                admin.dispatch(1000, "user-lock", ["example", "20001"])
                self.assertEqual(run.call_args_list[1].args, (admin.PASSWD, "-l", "example"))
                with self.assertRaises(ValueError):
                    admin.dispatch(20001, "user-lock", ["example", "20001"])
            person.pw_uid = os.geteuid()
            with self.assertRaises(ValueError):
                management.plan("user-unlock", dict(user="example"))

    def test_power_and_timer(self):
        for invalid in ("-1", "0", "1441", "1;echo"):
            with self.assertRaises(ValueError):
                management.plan("power-off", dict(delay=invalid))
        self.assertEqual(management.plan("power-reboot", dict(delay="8")).args[-1], "+8")
        with patch.object(admin, "call", side_effect=["", "active"]) as run:
            admin.dispatch(1000, "job-add", ["refresh", "5"])
            self.assertIn("--on-active=5min", run.call_args_list[0].args)
            with self.assertRaises(ValueError):
                admin.dispatch(1000, "job-add", ["unknown", "5"])

    def test_disk_limits(self):
        disk = {"mountpoints": ["/"], "maj:min": "1:2", "uuid": "sample"}
        with patch.object(controls, "partitions", return_value={"test": disk}):
            with self.assertRaises(ValueError):
                management.plan("disk-unmount", dict(device="test"))
            disk["mountpoints"] = [None]
            plan = management.plan("disk-mount", dict(device="test"))
            self.assertIn("ro,nosuid,nodev,noexec", plan.args)
            disk["mountpoints"] = ["/media/test"]
            for result in ("1:2 ro,nodev", "1:3 ro,nodev,nosuid,noexec", "1:2 rw,nodev,nosuid,noexec"):
                with patch.object(controls, "run", side_effect=["", result]):
                    self.assertIn("미확인", management.execute(plan, {"device": "test"}))
            with patch.object(controls, "run", side_effect=["", "1:2 ro,nodev,nosuid,noexec"]):
                self.assertIn("완료", management.execute(plan, {"device": "test"}))

    def test_upgrade_simulation(self):
        with patch.object(controls, "run", side_effect=["Installed: 1\n Candidate: 2", "", "Inst sample (2)"]):
            plan = management.plan("package-upgrade", dict(upgrade="sample"))
            self.assertEqual(plan.helper, ("package-upgrade", "sample", "2"))
            self.assertIn("--no-remove", plan.args)
        with self.assertRaises(ValueError):
            management.plan("package-upgrade", dict(upgrade="--help"))

    def test_firewall_restore_and_keep(self):
        rules = (self.home / "rules", self.home / "rules6")
        for path in rules:
            path.write_text("before")
        def fake(*args):
            if args[0] == admin.UFW and args[1] == "deny":
                rules[0].write_text("after")
            return "Status: active"
        with patch.object(admin, "STATE", self.home / "state"), patch.object(admin, "RULES", rules), \
                patch.object(admin, "call", side_effect=fake) as runner:
            admin.STATE.mkdir()
            for keep in (False, True):
                admin.guarded("firewall", ["deny", "8443/tcp"])
                self.assertEqual(rules[0].read_text(), "after")
                ticket = admin.json.loads((admin.STATE / "pending").read_text())["ticket"]
                with self.assertRaises(ValueError):
                    admin.finish("wrong", True)
                admin.finish(ticket, keep)
                self.assertEqual(rules[0].read_text(), "after" if keep else "before")
            self.assertIn("--on-active=180s", runner.call_args_list[1].args)
            admin.fw_args(["insert", "1", "deny", "in", "proto", "tcp", "from", "192.0.2.1", "to", "any", "port", "22"])

    def test_network_revert_and_no_change_without_timer(self):
        old = ["manual", "192.0.2.50/24", ""]
        with patch.object(admin, "STATE", self.home), patch.object(admin, "call") as runner, \
                patch.object(admin, "ipv4", side_effect=[old, ["auto", "", ""], old, old]), \
                patch.object(admin, "set_ipv4") as update:
            admin.guarded("network-dhcp", [PROFILE])
            ticket = admin.json.loads((self.home / "pending").read_text())["ticket"]
            admin.finish(ticket, False)
            update.assert_called_with(PROFILE, old)
            runner.side_effect = OSError
            with self.assertRaises(OSError):
                admin.guarded("network-dhcp", [PROFILE])
            self.assertEqual(update.call_count, 2)

    def test_checkpoint_revert_and_reject_expired_confirmation(self):
        def fake(*args):
            if "CheckpointCreate" in args:
                return 'o "/org/freedesktop/NetworkManager/Checkpoint/8"'
            if "--active" in args:
                return PROFILE
            if "CheckpointRollback" in args:
                return 'a{su} 1 "example" 0'
            return ""
        with patch.object(admin, "STATE", self.home), patch.object(controls, "STATE", self.home), \
                patch.object(admin, "call", side_effect=fake) as runner:
            admin.guarded("network-activate", [PROFILE])
            ticket = controls.pending()["ticket"]
            with patch.object(admin.time, "time", return_value=9999999999):
                with self.assertRaises(ValueError):
                    admin.finish(ticket, True)
            admin.finish(ticket, False)
            self.assertIn("CheckpointRollback", runner.call_args.args)
            self.assertIsNone(controls.pending())

    def test_immediate_power_and_unknown_action(self):
        with patch.object(admin, "STATE", self.home), patch.object(admin, "call") as run:
            admin.dispatch(1000, "reboot-now", [])
            run.assert_called_once_with(admin.SYSTEMCTL, "--no-block", "reboot")
            with self.assertRaises(ValueError):
                admin.dispatch(1000, "unregistered", [])
            run.assert_called_once()
