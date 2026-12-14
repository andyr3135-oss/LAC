from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from core import audit, auth, files, system
from web.app import create_app


def input_value(response, name):
    return re.search(r'name="' + name + r'" value="([^"]+)"', response.get_data(as_text=True))[1]


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        storage = TemporaryDirectory(prefix="lac-upgrade-")
        self.addCleanup(storage.cleanup)
        self.root = Path(storage.name)
        self.config = {"TESTING": True, "AUTH_DB": self.root / "auth.sqlite3",
                       "AUDIT_DB": self.root / "audit.sqlite3", "FIREWALL_LIVE": False}

    def test_handover_uses_counts_and_preserves_unavailable_state(self):
        audit.record_outcome(self.config["AUDIT_DB"], "private-test-command", "실패 · private-message")
        audit.record(self.config["AUDIT_DB"], "private-preview")
        client = create_app(self.config).test_client()
        with patch.object(system, "services", return_value=[system.Table("units", (), [], "denied")]):
            report = client.get("/dashboard/handover.json")
        self.assertEqual(report.status_code, 200)
        self.assertIsNone(report.json["failed_services"])
        self.assertEqual(report.json["unconfirmed_24h"], 1)
        self.assertNotIn(b"private", report.data)
        self.assertIn("attachment", report.headers["Content-Disposition"])
        history = client.get("/audit?scope=shift")
        self.assertIn(b"private-test-command", history.data)
        self.assertNotIn(b"private-preview", history.data)

    def test_signed_in_routes_csrf_and_revocation(self):
        password = "temporary test login credential"
        auth.initialize(self.config["AUTH_DB"], password)
        app = create_app({**self.config, "AUTH_ENABLED": True})
        client = app.test_client()
        self.assertEqual(client.get("/").status_code, 302)
        self.assertEqual(client.get("/dashboard/metrics").status_code, 401)
        self.assertEqual(client.get("/dashboard/handover.json").status_code, 401)
        self.assertEqual(client.post("/login", data={"password": password}).status_code, 403)
        csrf = input_value(client.get("/login"), "csrf")
        self.assertEqual(client.post("/login", data={"csrf": csrf, "password": "incorrect"}).status_code, 401)
        self.assertNotIn(password.encode(), self.config["AUTH_DB"].read_bytes())
        response = client.post("/login", data={"csrf": csrf, "password": password})
        self.assertEqual(response.status_code, 303)
        self.assertIn("HttpOnly", response.headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", response.headers["Set-Cookie"])
        self.assertEqual(client.get("/dashboard/metrics").status_code, 200)
        with client.session_transaction() as session:
            token, csrf = session["auth"], session["csrf"]
        self.assertEqual(client.post("/logout", data={"csrf": "invalid"}).status_code, 403)
        self.assertEqual(client.post("/logout", data={"csrf": csrf}).status_code, 303)
        self.assertFalse(auth.active(self.config["AUTH_DB"], token))

    def test_login_throttle_and_uninitialized_instance(self):
        app = create_app({**self.config, "AUTH_ENABLED": True})
        self.assertEqual(app.test_client().get("/login").status_code, 503)
        auth.initialize(self.config["AUTH_DB"], "temporary test credential")
        with patch.object(auth, "check_password_hash", return_value=False):
            for _ in range(auth.ATTEMPT_LIMIT):
                self.assertEqual(auth.login(self.config["AUTH_DB"], "bad")[1], 401)
            self.assertEqual(auth.login(self.config["AUTH_DB"], "bad")[1], 429)

    def test_real_file_creation_zip_permissions_and_readback(self):
        home = self.root / "home"
        home.mkdir()
        nested = home / "lab"
        nested.mkdir()
        source = nested / "example.txt"
        source.write_bytes(b"Linux Administration Center\n")
        (nested / "link.txt").symlink_to(source)
        client = create_app({**self.config, "ADMIN_LIVE": True}).test_client()

        with patch.object(files.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home))):
            markup = client.get("/files?path=lab")
            self.assertIn("example.txt", markup.get_data(as_text=True))
            csrf = input_value(markup, "csrf")
            base = {"csrf": csrf, "path": "lab"}
            response = client.post("/files", data={**base, "intent": "create", "kind": "file", "name": "new.txt"})
            self.assertEqual(response.status_code, 303)
            self.assertEqual((nested / "new.txt").stat().st_mode & 0o777, 0o600)
            response = client.post("/files", data={**base, "file": ["example.txt", "new.txt"]})
            self.assertEqual(response.status_code, 200)
            with ZipFile(BytesIO(response.data)) as archive:
                self.assertIsNone(archive.testzip())
                self.assertEqual(archive.read("example.txt"), source.read_bytes())
                self.assertEqual(archive.read("new.txt"), b"")
            response.close()
            self.assertEqual(client.post("/files", data={**base, "file": "link.txt"}).status_code, 400)
            self.assertEqual(client.get("/files?path=../outside").status_code, 400)
            review = client.post("/manage", data={"csrf": csrf, "operation": "permissions",
                                                  "path": "lab/example.txt", "mode": "640"})
            applied = client.post("/manage/apply", data={"csrf": csrf, "confirm": "yes",
                                  "entry": input_value(review, "entry")}, follow_redirects=True)
            self.assertEqual(applied.status_code, 200)
            self.assertEqual(source.stat().st_mode & 0o777, 0o640)
            self.assertIn("검증 일치", applied.get_data(as_text=True))
            self.assertIn("종료 코드 0", client.get("/audit").get_data(as_text=True))

    def test_journal_window_preserves_filters(self):
        client = create_app(self.config).test_client()
        with patch.object(system, "run", return_value="snapshot") as runner:
            response = client.get("/logs?window=1h&unit=cron.service&priority=err&keyword=shot")
        self.assertEqual(response.status_code, 200)
        runner.assert_called_once_with("journalctl", "--no-pager", "--lines=100", "--output=short-iso",
                                       "--since=1 hour ago", "--unit=cron.service", "--priority=err")
        self.assertEqual(client.get("/logs?window=unknown").status_code, 400)

    def test_explorer_tree_and_audited_file_mutations(self):
        home = self.root / "home"
        folder = home / "Projects"
        folder.mkdir(mode=0o700, parents=True)
        source = folder / "original.txt"
        source.write_text("test file")
        replacement = folder / "renamed.txt"
        busy = folder / "busy"
        busy.mkdir()
        (busy / "child.txt").touch()
        link = folder / "symbolic.txt"
        link.symlink_to(source)
        client = create_app({**self.config, "ADMIN_LIVE": True}).test_client()
        with patch.object(files.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home))):
            self.assertEqual(client.get("/files/tree").json, {"folders": [["Projects", "Projects"]]})
            self.assertEqual(client.get("/files/tree?path=../outside").status_code, 400)
            page = client.get("/files?path=Projects")
            self.assertIn('data-shell="enterprise"', page.get_data(as_text=True))
            csrf = input_value(page, "csrf")

            def preview(action, path, **fields):
                return client.post("/manage", data={"csrf": csrf, "operation": action, "path": path, **fields})

            def apply(response, confirmed=True):
                return client.post("/manage/apply", data={"csrf": csrf, "entry": input_value(response, "entry"),
                                                          "confirm": "yes" if confirmed else "no"})

            for invalid in ("Projects/symbolic.txt", "/original.txt", "Projects/../original.txt"):
                self.assertEqual(preview("file-delete", invalid).status_code, 400)
            plan = preview("file-rename", "Projects/original.txt", new_name="renamed.txt")
            self.assertEqual(plan.status_code, 200)
            self.assertEqual(apply(plan, False).status_code, 400)
            replacement.write_text("existing destination")
            self.assertGreaterEqual(apply(plan).status_code, 400)
            self.assertEqual(replacement.read_text(), "existing destination")
            replacement.unlink()
            self.assertEqual(apply(plan).status_code, 303)
            self.assertFalse(source.exists())
            self.assertEqual(replacement.read_text(), "test file")
            self.assertEqual(apply(plan).status_code, 400)

            stale = preview("file-delete", "Projects/renamed.txt")
            replacement.write_text("updated after review")
            self.assertEqual(apply(stale).status_code, 409)
            self.assertEqual(replacement.read_text(), "updated after review")

            delete = preview("file-delete", "Projects/renamed.txt")
            self.assertEqual(delete.status_code, 200)
            self.assertEqual(apply(delete).status_code, 303)
            self.assertFalse(replacement.exists())
            delete_folder = preview("file-delete", "Projects/busy")
            self.assertEqual(apply(delete_folder).status_code, 303)
            self.assertTrue((busy / "child.txt").exists())
            (busy / "child.txt").unlink()
            self.assertEqual(apply(preview("file-delete", "Projects/busy")).status_code, 303)
            self.assertFalse(busy.exists())
            self.assertTrue(link.is_symlink())

        db = self.config["AUDIT_DB"]
        history = audit.history(db)
        self.assertTrue(any(row[3].startswith("실패") for row in history))
        details = audit.details(db, [row[0] for row in history])
        self.assertTrue(any(result["action"] == "file-rename" and result["verification"]["verified"]
                            for result in details.values()))

    def test_service_log_requires_a_valid_unit_and_caps_the_preview(self):
        client = create_app(self.config).test_client()
        mock_log = "\n".join(f"line {index}" for index in range(15))
        with patch.object(system, "run", return_value=mock_log) as runner:
            self.assertEqual(client.get("/services/log").status_code, 400)
            self.assertEqual(client.get("/services/log?unit=invalid").status_code, 400)
            response = client.get("/services/log?unit=worker.service")
        runner.assert_called_once_with("journalctl", "--no-pager", "--lines=100", "--output=short-iso",
                                       "--unit=worker.service")
        self.assertEqual(response.json["lines"], [f"line {index}" for index in range(7, 15)])
