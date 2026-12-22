import json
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

    def test_system_disk_is_excluded_even_with_nested_root_and_unused_sibling(self):
        def partition(name):
            return dict(name=name, type="part", fstype="ext4", uuid="test-" + name,
                        mountpoints=[None], **{"maj:min": "8:1"})

        root = dict(type="lvm", mountpoints=["/"])
        system = dict(type="disk", mountpoints=[None], children=[
            dict(partition("sda1"), children=[root]), partition("sda2")])
        extra = dict(type="disk", mountpoints=[None], children=[partition("sdb1")])
        with patch.object(controls, "run") as run:
            run.return_value = json.dumps({"blockdevices": [system, extra]})
            self.assertEqual(list(controls.partitions()), ["sdb1"])
            with self.assertRaises(ValueError):
                management.plan("disk-mount", {"device": "sda2"})
            run.return_value = json.dumps({"blockdevices": [extra]})
            with self.assertRaisesRegex(ValueError, "시스템 디스크"):
                controls.partitions()

    def test_disk_options_match_operation_and_show_empty_state(self):
        client = create_app({"TESTING": True, "AUDIT_DB": self.db}).test_client()
        def form(action):
            return client.get("/manage?operation=" + action, headers={"X-LAC-Drawer": "1"}).get_data(as_text=True)

        devices = {name: dict(name=name, fstype="ext4", mountpoints=paths) for name, paths in [
            ("free1", [None]), ("media1", ["/media/test"]), ("boot1", ["/boot"]),
        ]}
        with patch.object(controls, "partitions", return_value=devices):
            mount, unmount = form("disk-mount"), form("disk-unmount")
            self.assertIn('value="free1"', mount)
            self.assertNotIn('value="media1"', mount)
            self.assertIn('value="media1"', unmount)
            self.assertNotIn('value="free1"', unmount)
            self.assertNotIn('value="boot1"', mount + unmount)
            devices.clear()
            empty = form("disk-mount")
            self.assertIn("선택할 수 있는 파티션이 없습니다.", empty)
            self.assertIn('disabled>변경 내용 확인', empty)

    def test_disk_authorization_busy_and_timeout_are_distinct(self):
        disk = {"mountpoints": ["/media/test"], "maj:min": "1:2", "uuid": "sample"}
        values = {"device": "test"}
        with patch.object(controls, "partitions", return_value={"test": disk}):
            plan = management.plan("disk-unmount", values)
            for state, suffix, message in [
                ("error", "NotAuthorizedCanObtain", "PolicyKit"),
                ("error", "DeviceBusy", "사용 중"),
                ("timeout", "", "결과 미확인"),
            ]:
                diagnostic = "org.freedesktop.UDisks2.Error." + suffix + ": private detail"
                error = controls.ReadError(state, controls.UDISKS, diagnostic=diagnostic)
                with self.subTest(state=state, suffix=suffix), patch.object(controls, "run", side_effect=error):
                    outcome = management.execute(plan, values)
                    self.assertIn(message, outcome)
                    self.assertNotIn("private detail", outcome)

    def test_disk_readback_error_or_replacement_never_confirms_success(self):
        disk = {"mountpoints": [None], "maj:min": "1:2", "uuid": "sample"}
        values = {"device": "test"}
        with patch.object(controls, "partitions", return_value={"test": disk}) as parts:
            plan = management.plan("disk-mount", values)
            disk["mountpoints"] = ["/media/test"]
            with patch.object(controls, "run", side_effect=["", controls.ReadError("denied", "findmnt")]):
                self.assertIn("미확인", management.execute(plan, values))
            disk["uuid"] = "replaced"
            with patch.object(controls, "run", return_value="") as run:
                self.assertIn("미확인", management.execute(plan, values))
                run.assert_called_once()
                parts.side_effect = controls.ReadError("timeout", "lsblk")
                self.assertIn("미확인", management.execute(plan, values))

    def test_guarded_network_revalidates_argv_before_any_system_change(self):
        with patch.object(admin, "STATE", self.home), patch.object(admin, "call") as run:
            for action, args in [
                ("network-static", [PROFILE, "192.0.2.10/24", "192.0.2.10"]),
                ("network-static", [PROFILE, "192.0.2.10/24", "198.51.100.1"]),
                ("network-static", [PROFILE, "192.0.2.10/24", "192.0.2.255"]),
                ("network-static", [PROFILE, "192.0.2.0/24", ""]),
                ("network-static", [PROFILE, "192.0.2.10", ""]),
                ("network-static", [PROFILE, "192.0.2.10/24"]),
                ("network-dhcp", [PROFILE, "extra"]),
                ("network-activate", []),
            ]:
                with self.subTest(action=action, args=args), self.assertRaises(ValueError):
                    admin.guarded(action, args)
            run.assert_not_called()
        self.assertEqual(admin.static_ipv4("192.0.2.0/31", "192.0.2.1"), ("192.0.2.0/31", "192.0.2.1"))
        self.assertEqual(admin.static_ipv4("192.0.2.10/32", ""), ("192.0.2.10/32", ""))

    def test_network_requires_current_helper(self):
        with patch.object(management, "profiles", return_value=[(PROFILE, "test")]), \
             patch.object(controls, "installed", return_value=True), \
             patch.object(controls, "current_helper", return_value=False), patch.object(controls, "run") as run:
            for action in controls.GUARDED:
                values = dict(profile=PROFILE, address="192.0.2.10/24", gateway="")
                self.assertIn("실패", management.execute(management.plan(action, values), values))
            run.assert_not_called()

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
