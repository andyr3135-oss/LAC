"""Verify live firewall request controls with no real rule execution."""
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import audit, firewall, system
from core.system import ReadError
from web.app import create_app


class FirewallLiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "audit.sqlite3"
        self.app = create_app({"TESTING": True, "AUDIT_DB": self.db, "FIREWALL_LIVE": True})
        self.client = self.app.test_client()
        tools = patch.object(firewall, "available", return_value=True)
        tools.start()
        self.addCleanup(tools.stop)
        self.run_command = patch.object(firewall, "run", return_value="verified")
        self.execute = self.run_command.start()
        self.addCleanup(self.run_command.stop)

    def preview(self):
        html = self.client.get("/firewall").get_data(as_text=True)
        csrf = re.search(r'name="csrf" value="([^"]+)"', html)[1]
        response = self.client.post("/firewall", data={
            "csrf": csrf, "port": "8443", "action": "deny", "protocol": "tcp",
        })
        self.assertEqual(response.status_code, 303)
        self.assertIn("관리자 인증 후 적용", self.client.get(response.location).get_data(as_text=True))
        self.execute.assert_not_called()
        return {"csrf": csrf, "preview_id": response.location.split("=")[-1], "confirm": "yes"}

    def test_accept_and_block_duplicate(self):
        data = self.preview()
        result = self.client.post("/firewall/apply", data=data)
        self.assertEqual(result.status_code, 303)
        self.assertIn("실제 UFW 명령 완료", self.client.get(result.location).get_data(as_text=True))
        self.assertEqual(self.client.post("/firewall/apply", data=data).status_code, 409)
        self.execute.assert_called_once_with(
            "/usr/bin/pkexec", "--disable-internal-agent", firewall.basic_controls.HELPER, "firewall",
            "deny", "8443/tcp", timeout=75,
        )
        self.assertEqual(audit.history(self.db)[1][3], audit.OUTCOME)

    def test_reject_request_without_confirmation_or_ownership(self):
        data = self.preview()
        for changes in ({"confirm": ""}, {"preview_id": "42"}, {"csrf": "bad"}):
            self.assertEqual(self.client.post("/firewall/apply", data={**data, **changes}).status_code, 400)
        response = self.client.post("/firewall/apply", data=data, environ_base={"REMOTE_ADDR": "192.0.2.1"})
        self.assertEqual(response.status_code, 403)
        self.app.config["FIREWALL_LIVE"] = False
        self.assertEqual(self.client.post("/firewall/apply", data=data).status_code, 403)
        self.execute.assert_not_called()

    def test_authentication_cancelled(self):
        data = self.preview()
        self.execute.side_effect = ReadError("error", "pkexec", 126)
        response = self.client.post("/firewall/apply", data=data, follow_redirects=True)
        self.assertIn("관리자 인증을 취소했습니다", response.get_data(as_text=True))
        self.assertIn("취소", audit.history(self.db)[0][3])

    def test_cli_keeps_firewall_command_after_redirect(self):
        data = self.preview()
        with patch.object(firewall, "run", system.run), patch.object(system, "_run", return_value="verified"):
            response = self.client.post("/firewall/apply", data=data, follow_redirects=True)
        self.assertIn(
            f"/usr/bin/pkexec --disable-internal-agent {firewall.basic_controls.HELPER} firewall deny 8443/tcp",
            response.get_data(as_text=True),
        )
        self.assertNotIn(
            "/usr/bin/pkexec", self.client.get("/firewall").get_data(as_text=True)
        )
    def test_timeout_means_unknown_outcome(self):
        self.execute.side_effect = ReadError("timeout", "pkexec")
        self.assertIn("결과 미확인", firewall.apply("ufw allow 8443/tcp"))

    def test_backend_rejects_non_port_command(self):
        for invalid in ("ufw enable", "ufw allow 65536/tcp", "ufw allow 1/tcp; id", "ufw allow 22"):
            with self.subTest(rule=invalid), self.assertRaises(ValueError):
                firewall.apply(invalid)
        self.execute.assert_not_called()

    def test_source_ip_preview_and_apply(self):
        response = self.client.get("/firewall?scope=host&action=deny&port=22")
        csrf = re.search(r'name="csrf" value="([^"]+)"', response.get_data(as_text=True))[1]
        for source, canonical in (("192.0.2.8", "192.0.2.8"), ("2001:0db8::a", "2001:db8::a")):
            data = {"scope": "host", "source": source, "port": "22", "action": "deny",
                    "protocol": "tcp", "csrf": csrf}
            preview = self.client.post("/firewall", data=data)
            self.assertEqual(preview.status_code, 303)
            command = f"ufw insert 1 deny in proto tcp from {canonical} to any port 22"
            self.assertIn(command, self.client.get(preview.location).get_data(as_text=True))
            self.execute.assert_not_called()
            approval = {"csrf": csrf, "preview_id": preview.location.split("=")[-1], "confirm": "yes",
                        "source": "192.0.2.200"}
            self.assertEqual(self.client.post("/firewall/apply", data=approval).status_code, 303)
            self.execute.assert_called_once_with("/usr/bin/pkexec", "--disable-internal-agent",
                                                 firewall.basic_controls.HELPER, "firewall", *command.split()[1:], timeout=75)
            self.execute.reset_mock()
        for scope, source in (("host", ""), ("host", "192.0.2.0/24"), ("host", "any"), ("all", "192.0.2.8")):
            self.assertEqual(self.client.post("/firewall", data={**data, "scope": scope,
                                                                 "source": source}).status_code, 400)
        self.execute.assert_not_called()
