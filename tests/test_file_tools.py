import io
import secrets
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from core import audit, files, file_tools as tools
from web.app import create_app


class FileToolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = self.home / ".audit"
        home = patch.object(files.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=tmp.name))
        home.start()
        self.addCleanup(home.stop)
        self.data = {"한글.txt": b"text", "image.bin": bytes(range(256))}
        for name, blob in self.data.items():
            (self.home / name).write_bytes(blob)

    def test_restore_and_source_preservation(self):
        for action, undo, name in (("backup", "restore", "backup.zip"), ("encrypt", "decrypt", "archive.lac")):
            password = secrets.token_urlsafe()
            path = tools.execute(action, "", self.data, password)
            archive = tools.read(path, [name])
            if action == "encrypt":
                with self.assertRaises(ValueError):
                    tools.execute(undo, path, archive, password + "x")
                with self.assertRaises(ValueError):
                    tools.execute(undo, path, {name: archive[name][:-1]}, password)
            dest = tools.execute(undo, path, archive, password)
            self.assertEqual(tools.read(dest, list(self.data)), self.data)
            self.assertEqual(tools.read("", list(self.data)), self.data)

    def test_tar_roundtrip(self):
        for kind in tools.TAR_TYPES:
            target = tools.execute(kind, "", self.data)
            restored = tools.execute("restore", target, tools.read(target, ["backup." + kind]))
            self.assertEqual(tools.read(restored, list(self.data)), self.data)

    @unittest.skipUnless(Path("/usr/bin/gpg").exists(), "GPG unavailable")
    def test_gpg_roundtrip(self):
        password = secrets.token_urlsafe()
        folder = tools.execute("gpg", "", self.data, password)
        restored = tools.execute("decrypt", folder, tools.read(folder, ["archive.zip.gpg"]), password)
        self.assertEqual(tools.read(restored, list(self.data)), self.data)

    def test_reject_unsafe_inputs(self):
        (self.home / "link").symlink_to("image.bin")
        with self.assertRaises(ValueError):
            tools.read("", ["link"])
        for name in ["../outside", "/etc/test", ".secret", "dir/file"]:
            with self.assertRaises(ValueError):
                tools.execute("restore", "", {"test.zip": tools.pack({name: b"a"})})
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("large", b"0" * (files.MAX_BYTES + 1))
        with self.assertRaises(ValueError):
            tools.unpack(blob.getvalue())

    def test_schedule_claim_once_and_cancel(self):
        tools.schedule(self.db, "", list(self.data), "23:15")
        with closing(audit.connect(self.db)) as db, db:
            db.execute("UPDATE file_jobs SET due='2000-01-01 23:15'")
        tools.tick(self.db)
        tools.tick(self.db)
        job, _, _, _, left, target = tools.schedules(self.db)[0]
        self.assertEqual(left, 6)
        self.assertEqual(tools.unpack((self.home / target / "backup.zip").read_bytes()), self.data)
        tools.cancel(self.db, job)
        self.assertFalse(tools.schedules(self.db))
        self.assertTrue((self.home / target).exists())

    def test_web_preview_and_encryption(self):
        client = create_app({"TESTING": True, "AUDIT_DB": self.db}).test_client()
        url = "/protection"
        self.assertEqual(client.post(url).status_code, 403)
        client.get(url)
        with client.session_transaction() as session:
            form = dict(csrf=session["csrf"], file="image.bin")
        self.assertEqual(client.post(url, data=form).status_code, 200)
        digest = tools.hashes(self.data)["image.bin"]
        response = client.post(url, data=dict(form, confirm="yes", action="compare", expected=digest))
        self.assertIn("SHA-256 일치", response.get_data(as_text=True))
        (self.home / "image.bin").write_bytes(b"changed")
        self.assertEqual(client.post(url, data=dict(form, confirm="yes", action="backup")).status_code, 400)
        self.assertFalse(list(self.home.glob("Backup-*")))
        client.post(url, data=form)
        password = secrets.token_urlsafe()
        response = client.post(url, data=dict(form, confirm="yes", action="encrypt",
                                              password=password, repeat=password))
        self.assertEqual(response.status_code, 303)
        self.assertNotIn(password.encode(), self.db.read_bytes())
        self.assertNotIn(password, str(response.headers))
        self.assertEqual(len(list(self.home.glob("Encrypted-*/archive.lac"))), 1)

    def test_separate_file_menus(self):
        client = create_app({"TESTING": True, "AUDIT_DB": self.db}).test_client()
        explorer = client.get("/files").get_data(as_text=True)
        panels = {"/protection": "암호화 및 복호화", "/file-backup": "매일 백업",
                  "/file-compression": "압축 및 해제"}
        for url, title in panels.items():
            with self.subTest(url=url):
                self.assertIn(f'formaction="{url}"', explorer)
                start = client.get(url).get_data(as_text=True)
                self.assertIn(f'href="{url}" aria-label=', start)
                self.assertIn('method="post"', start.split('홈 기준 경로<input')[0].rsplit('<form', 1)[1])
                with client.session_transaction() as session:
                    form = dict(csrf=session["csrf"], file="image.bin")
                preview = client.post(url, data=form).get_data(as_text=True)
                for panel in panels.values():
                    self.assertEqual(panel in preview, panel == title)
                if url != "/protection":
                    action = "schedule" if url == "/file-backup" else "tar"
                    result = client.post(url, data=dict(form, action=action, confirm="yes", clock="22:00"))
                    self.assertEqual(result.status_code, 303)
                    if action == "schedule":
                        self.assertEqual(urlsplit(result.location).path, url)
