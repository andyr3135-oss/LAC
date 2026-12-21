"""Exercise public practice routes, artifact ownership and local scheduling."""
import io
import re
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import audit, basic_controls, management, practical
from core.system import CommandResult, ReadError
from web.app import create_app


class PracticeWebTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.database = Path(tmp.name) / "audit.sqlite3"
        self.app = create_app({"TESTING": True, "ARCHIVE_TESTS": True, "AUDIT_DB": self.database, "ADMIN_LIVE": False})
        self.client = self.app.test_client()
        self.headers = {"X-LAC-Drawer": "1"}

    def test_real_archive_and_session_bound_download(self):
        self.assertIn(b'data-drawer-link href="/practice/compression"', self.client.get("/compression").data)
        form = self.client.get("/practice/compression", headers=self.headers).get_data(as_text=True)
        csrf = re.search(r'name="csrf" value="([^"]+)"', form)[1]
        request = dict(exercise="archive", format="tar.gz", text="웹 실습 확인", csrf=csrf)
        result = self.client.post("/practice/compression", data=request, headers=self.headers, follow_redirects=True)
        self.assertIn('압축 해제 결과가 원본과 일치합니다.', result.get_data(as_text=True))
        self.assertIn(b'data-drawer-response', result.data)
        download = re.search(rb'href="(/practice/compression/download/\d+)"', result.data)[1].decode()
        response = self.client.get(download)
        self.assertEqual(response.status_code, 200)
        with tarfile.open(fileobj=io.BytesIO(response.data), mode="r:gz") as archive:
            self.assertEqual(archive.extractfile("sample.txt").read(), request["text"].encode())
        self.assertEqual(self.app.test_client().get(download).status_code, 404)
        self.assertEqual(self.client.get(download.replace("compression", "backup")).status_code, 404)
        self.assertEqual(audit.history(self.database)[0][3], "실습 실행 완료")

    def test_invalid_or_nonlocal_practice_requests_do_not_run(self):
        form = self.client.get("/practice/scheduler").get_data(as_text=True)
        csrf = re.search(r'name="csrf" value="([^"]+)"', form)[1]
        request = dict(exercise="install", interval="5", confirm="yes", csrf=csrf)
        with patch("core.practical.run") as runner:
            self.assertEqual(self.client.post("/practice/scheduler", data={**request, "csrf": "invalid"}).status_code, 403)
            remote = {"REMOTE_ADDR": "192.0.2.5"}
            self.assertEqual(self.client.post("/practice/scheduler", data=request, environ_base=remote).status_code, 403)
            self.assertEqual(self.client.post("/practice/scheduler", data={**request, "confirm": ""}).status_code, 400)
            self.assertEqual(self.client.post("/practice/scheduler", data={**request, "interval": "* * * * *"}).status_code, 400)
            runner.assert_not_called()
        self.assertEqual(audit.history(self.database), [])


class PracticeCommandTests(unittest.TestCase):
    def test_scheduler_updates_only_its_own_entry(self):
        original = "MAILTO=student\n0 8 * * * /usr/bin/logger existing\n"
        current = original

        def crontab(*arguments, cwd, **_):
            nonlocal current
            if arguments == (practical.CRON, "-l"):
                return current
            self.assertEqual(arguments, (practical.CRON, "crontab.lab"))
            current = (cwd / "crontab.lab").read_text()
            return ""

        with tempfile.TemporaryDirectory() as temp, patch.object(practical, "run", side_effect=crontab):
            path = Path(temp)
            _, install, remove = practical.ACTIONS["scheduler"]
            result = practical.perform(install, {"confirm": "yes", "interval": "5"}, path)
            self.assertFalse(result.failed)
            self.assertEqual(current.count(practical.CRON_TAG), 1)
            self.assertTrue(current.startswith(original))
            practical.perform(install, {"confirm": "yes", "interval": "10"}, path)
            self.assertEqual(current.count(practical.CRON_TAG), 1)
            self.assertIn("*/10", current)
            practical.perform(remove, {"confirm": "yes"}, path)
            self.assertEqual(current, original)

    def test_missing_tools_are_reported_without_claiming_success(self):
        exercise = practical.ACTIONS["storage"][1]
        with tempfile.TemporaryDirectory() as temp, patch.object(
            practical, "run", side_effect=ReadError("missing", "mkfs.ext4")
        ):
            result = practical.perform(exercise, {}, Path(temp))
        self.assertTrue(result.failed)
        self.assertIsNone(result.artifact)
        self.assertIn("mkfs.ext4", result.message)

    def test_package_scope_and_readback(self):
        with self.assertRaises(ValueError):
            management.plan("package-install", {"package": "openssh-server"})
        plan = management.plan("package-remove", {"package": "tree"})
        self.assertEqual(plan.args, ("/usr/bin/dpkg", "--remove", "--", "tree"))
        with patch.object(basic_controls, "current_helper", return_value=True), \
             patch.object(basic_controls, "run", return_value="executed"), \
             patch.object(management, "run_result", return_value=CommandResult(
                 plan.verify, "config-files 2.1.0\n", 0)) as runner:
            self.assertIn("확인 대기", management.execute(plan, {"package": "tree"}))
            self.assertIn("실제 변경 완료", management.verify_admin(plan)[0])
            self.assertEqual(runner.call_args.args[0], "/usr/bin/dpkg-query")
