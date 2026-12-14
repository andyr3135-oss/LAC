import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from core import process_control, system
from web.app import create_app


class ControlTests(unittest.TestCase):
    def test_boot_and_kernel(self):
        with patch.object(system, "run", return_value="sample") as run:
            system.journal(boot="-1", kernel=True)
            self.assertIn("--boot=-1", run.call_args.args)
            self.assertIn("_TRANSPORT=kernel", run.call_args.args)
            for params in ({"boot": "--help"}, {"unit": "test.service", "kernel": True}):
                with self.assertRaises(ValueError):
                    system.journal(**params)
            run.assert_called_once()

    def test_protected_targets(self):
        for value in ["0", "1", "-1", "abc", str(os.getpid()), str(os.getppid())]:
            with self.assertRaises(ValueError):
                process_control.target(value)

    def test_child_preview_identity_and_exit(self):
        with tempfile.TemporaryDirectory() as directory, subprocess.Popen(["sleep", "30"]) as child:
            try:
                app = create_app({"TESTING": True, "AUDIT_DB": Path(directory) / "audit.db", "ADMIN_LIVE": True})
                client = app.test_client()
                html = client.get("/manage?operation=process-term").get_data(as_text=True)
                csrf = re.search(r'name="csrf" value="([^"]+)"', html)[1]
                pid = str(child.pid)
                page = client.post("/manage", data={"operation": "process-term", "pid": pid, "csrf": csrf})
                self.assertIn("kill -TERM " + pid, page.get_data(as_text=True))
                self.assertIsNone(child.poll())
                entry = re.search(r'name="entry" value="(\d+)"', page.get_data(as_text=True))[1]
                data = {"entry": entry, "csrf": csrf, "confirm": "yes"}
                identity = process_control.target(pid)
                with patch.object(process_control.os, "geteuid", return_value=os.geteuid() + 1):
                    with self.assertRaises(ValueError):
                        process_control.target(pid)
                with self.assertRaises(ValueError):
                    process_control.terminate(identity[:-1] + ("changed",))
                with patch.object(process_control.signal, "pidfd_send_signal"), \
                        patch.object(process_control.select, "poll") as poll:
                    poll.return_value.poll.return_value = []
                    self.assertIn("결과 미확인", process_control.terminate(identity))
                with patch.object(process_control, "target", return_value=identity[:-1] + ("changed",)):
                    self.assertEqual(client.post("/manage/apply", data=data).status_code, 409)
                self.assertIsNone(child.poll())
                result = client.post("/manage/apply", data=data, follow_redirects=True)
                self.assertIn("프로세스 종료 확인", result.get_data(as_text=True))
                self.assertEqual(child.wait(timeout=2), -15)
            finally:
                if child.poll() is None:
                    child.terminate()
