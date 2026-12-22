"""Exercise live Ubuntu collectors and deterministic failure/edge cases."""
import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import audit, system, telemetry
from web.app import create_app


class LiveUbuntuTests(unittest.TestCase):
    def command(self, *args):
        return subprocess.check_output(args, text=True, timeout=5, env={**os.environ, "LC_ALL": "C.UTF-8"})

    def test_dashboard_matches_linux(self):
        metrics = system.host_metrics()
        self.assertEqual(metrics["hostname"], self.command("hostname").strip())
        mem = self.command("free", "-k").splitlines()[1].split()
        self.assertEqual(metrics["total"], int(mem[1]))
        self.assertLess(abs(metrics["used"] - (int(mem[1]) - int(mem[6]))), metrics["total"] // 10)
        uptime = float(self.command("cat", "/proc/uptime").split()[0])
        days, clock = metrics["uptime"].split("일 ")
        hours, minutes, seconds = map(int, clock.split(":"))
        self.assertLess(abs(uptime - (int(days) * 86400 + hours * 3600 + minutes * 60 + seconds)), 5)
        independent_loads = self.command("cat", "/proc/loadavg").split()[:3]
        self.assertEqual(len(metrics["loads"]), 3)
        for observed, expected in zip(metrics["loads"], independent_loads):
            self.assertAlmostEqual(float(observed), float(expected), delta=2.0)
        root = next(row for row in system.dashboard()[1].rows if row[-1] == "/")
        self.assertEqual(root[:2], self.command("df", "-hP", "/").splitlines()[1].split()[:2])

    def test_current_account_and_process_match_linux(self):
        username = getpass.getuser()
        account = next(row for row in system.accounts() if row[0] == username)
        self.assertEqual(account[:3], (username, self.command("id", "-u").strip(),
                                       self.command("id", "-g").strip()))
        records = system.account_tables(selected=username)[1].rows
        self.assertIn(account[2], {gid for _, gid, kind in records if kind == "기본"})
        independent = dict(line.split(maxsplit=1) for line in
                           self.command("ps", "-eo", "pid=,comm=").splitlines())
        matches = [row for row in system.processes()[0].rows if row[0] in independent]
        self.assertTrue(matches)
        for row in matches:
            actual, expected = row[-1], independent[row[0]]
            # A kernel worker's current workqueue can change between the two ps calls.
            if re.fullmatch(r"kworker/u?\d+:\d+H?(-.*)?", expected):
                self.assertEqual(actual.partition("-")[0], expected.partition("-")[0])
            else:
                self.assertEqual(actual, expected)

    def test_network_and_systemd_report_live_availability(self):
        cases = [
            (("ip", "-j", "address", "show"), system.network()[0]),
            (("ss", "-H", "-lntu"), system.network()[-1]),
            (("systemctl", "list-units", "--type=service", "--all", "--no-pager",
              "--no-legend", "--plain", "--full"), system.services()[0]),
        ]
        for args, table in cases:
            with self.subTest(command=args[0]):
                result = subprocess.run(args, capture_output=True, text=True, timeout=5,
                                        env={**os.environ, "LC_ALL": "C.UTF-8"})
                if result.returncode or (not result.stdout and "not permitted" in result.stderr):
                    self.assertIn(table.state, {"denied", "unavailable", "error"})
                    if "not permitted" in result.stderr or "Permission denied" in result.stderr:
                        self.assertEqual(table.state, "denied")
                elif args[0] == "ip":
                    self.assertEqual({row[0] for row in table.rows},
                                     {item["ifname"] for item in json.loads(result.stdout)})
                else:
                    self.assertIn(table.state, {"ok", "empty"})

    def test_journal_empty_live(self):
        unit = "lac-verification-unit-that-does-not-exist.service"
        table = system.journal(unit=unit)[0]
        status = subprocess.run(("journalctl", "--no-pager", "--output=short-iso", f"--unit={unit}"),
                                capture_output=True, text=True, timeout=5,
                                env={**os.environ, "LC_ALL": "C.UTF-8"})
        if "-- No entries --" in status.stdout:
            self.assertEqual(table.state, "empty")
        else:
            self.assertIn(table.state, {"denied", "unavailable"})


class CollectorTests(unittest.TestCase):
    def test_missing_command(self):
        with self.assertRaises(system.ReadError) as error:
            system.run("/lac-test-nonexistent")
        self.assertEqual(error.exception.state, "missing")

    def test_permission_and_unavailable(self):
        cases = [("Failed to open files: Permission denied", "denied"),
                 ("No journal files were found.", "unavailable")]
        for diagnostic, state in cases:
            with self.subTest(state=state):
                with self.assertRaises(system.ReadError) as error:
                    system.run(sys.executable, "-c", f"import sys; sys.exit({diagnostic!r})")
                self.assertEqual(error.exception.state, state)

    def test_permission_error_without_nonzero_exit_status(self):
        with self.assertRaises(system.ReadError) as error:
            system.run(sys.executable, "-c", "import sys; print('Operation not permitted', file=sys.stderr)")
        self.assertEqual(error.exception.state, "denied")

    def test_process_limits(self):
        with patch.object(system, "MAX_BYTES", 64):
            with self.assertRaises(system.ReadError) as error:
                system.run(sys.executable, "-c", "print('x' * 1000)")
            self.assertEqual(error.exception.state, "limit")
        with patch.object(system, "TIMEOUT", 0.1):
            with self.assertRaises(system.ReadError) as error:
                system.run(sys.executable, "-c", "import time; time.sleep(3)")
            self.assertEqual(error.exception.state, "timeout")

    def test_primary_membership_from_passwd_even_without_explicit_member(self):
        with patch.object(system, "run", side_effect=[
            "alice:x:1000:10::/home/alice:/bin/bash\n",
            "alice:x:1000:10::/home/alice:/bin/bash\n",
            "staff:x:10:\nsudo:x:27:alice\nother:x:40:bob\n",
        ]):
            details, groups = system.account_tables(selected="alice")
        self.assertEqual(details.rows[0][0], "alice")
        self.assertEqual(groups.rows, [("staff", "10", "기본"), ("sudo", "27", "보조")])

    def test_group_membership_distinguishes_primary_and_supplementary(self):
        with patch.object(system, "run", side_effect=[
            "staff:x:10:alice,bob,bob,external\nother:x:20:\n",
            "alice:x:1000:10::/home/alice:/bin/bash\nbob:x:1001:20::/home/bob:/bin/bash\n"
            "carol:x:1002:10::/home/carol:/bin/bash\n",
        ]):
            detail, primary, supplementary = system.group_tables(selected="staff")
        self.assertEqual(detail.rows, [("staff", "10")])
        self.assertEqual(primary.rows, [("alice", "1000"), ("carol", "1002")])
        self.assertEqual(supplementary.rows, [("bob", "1001"), ("external", "—")])

    def test_network_structured_addresses_routes_and_ownerless_sockets(self):
        fixtures = [
            '[{"ifname":"ens33","operstate":"UP","addr_info":[{"local":"192.0.2.2","prefixlen":24}]}]',
            '[{"dst":"default","gateway":"192.0.2.1","dev":"ens33"}]',
            "[]",
            "tcp LISTEN 0 128 127.0.0.1:443 0.0.0.0:*\nudp UNCONN 0 0 0.0.0.0:53 0.0.0.0:*",
        ]
        with patch.object(system, "run", side_effect=fixtures) as command:
            interfaces, ipv4, ipv6, sockets = system.network()
        self.assertEqual(interfaces.rows, [("ens33", "UP", "192.0.2.2/24")])
        self.assertEqual(ipv4.rows[0][1], "192.0.2.1")
        self.assertEqual(ipv6.state, "empty")
        self.assertEqual(sockets.rows, [("tcp", "LISTEN", "127.0.0.1:443"),
                                        ("udp", "UNCONN", "0.0.0.0:53")])
        command.assert_called_with("ss", "-H", "-lntu")


class WebTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "audit.sqlite3"
        self.client = create_app({"TESTING": True, "AUDIT_DB": self.db}).test_client()

    def test_routes_and_korean_ui(self):
        for route in ("/", "/dashboard", "/accounts?q=roo", "/accounts?user=root", "/network",
                      "/processes", "/services", "/logs", "/packages", "/storage", "/firewall", "/static/console.css"):
            with self.subTest(route=route):
                with self.client.get(route) as response:
                    self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/missing-route").status_code, 404)
        self.assertIn("가동 시간", self.client.get("/").get_data(as_text=True))
        self.assertIn("기본", self.client.get("/accounts?user=root").get_data(as_text=True))

    def test_live_metrics_keep_other_readings_when_one_source_is_unavailable(self):
        with patch.object(telemetry, "network_bytes", side_effect=PermissionError):
            response = self.client.get("/dashboard/metrics")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIsNone(response.json["network"])
        self.assertGreater(response.json["cpu"]["total"], 0)
        self.assertGreater(response.json["memory"]["total"], 0)
        self.assertGreaterEqual(response.json["disk"]["available"], 0)

    def test_login_identity_default_and_full_directory(self):
        users = [("human", "1500", "2000", "/home/human", "/bin/bash"),
                 ("worker", "1501", "2001", "/var/lib/worker", "/usr/sbin/nologin")]
        groups = [("primary", "2000", []), ("ops", "44", ["human"]), ("daemon", "2001", ["worker"])]
        with patch("core.management.accounts", return_value=users), patch("core.management.groups", return_value=groups):
            accounts = self.client.get("/accounts").get_data(as_text=True)
            self.assertIn(">human</strong>", accounts)
            self.assertNotIn(">worker</strong>", accounts)
            visible = self.client.get("/groups").get_data(as_text=True)
            self.assertIn(">primary</strong>", visible)
            self.assertIn(">ops</strong>", visible)
            self.assertNotIn(">daemon</strong>", visible)
        self.assertIn('value="root"', self.client.get("/accounts?scope=all").get_data(as_text=True))

    def test_groups_search_and_detail_with_real_root_group(self):
        listed = self.client.get("/groups?q=0").get_data(as_text=True)
        self.assertIn('<select id="account-picker" name="group"', listed)
        self.assertIn('<option value="root">root · GID 0</option>', listed)
        self.assertNotIn('aria-label="그룹 목록"', listed)
        self.assertNotIn("기본 그룹 소속 계정", listed)
        detail = self.client.get("/groups?group=root").get_data(as_text=True)
        self.assertIn('<option value="root" selected>', detail)
        self.assertIn("기본 그룹 소속 계정", detail)
        self.assertIn("보조 그룹 소속 계정", detail)
        self.assertIn("/accounts?user=root", detail)
        self.assertIn('data-state="empty"', self.client.get(
            "/groups?group=lac-nonexistent-group").get_data(as_text=True))
        self.assertNotIn("그룹 레코드의 구성원", self.client.get("/accounts").get_data(as_text=True))
        for path in ("/learn", "/learn/soc", "/guide", "/project-lab", "/practice/storage", "/compression"):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertNotIn("학습 모드", detail)
        self.assertEqual(self.client.post("/practice/storage").status_code, 404)

    def test_logs_validate_and_escape(self):
        for query in ("unit=--help", "priority=unknown"):
            self.assertEqual(self.client.get(f"/logs?{query}").status_code, 400)
        with patch.object(system, "run", return_value="<script>alert(1)</script>\nunrelated\n") as run:
            html = self.client.get("/logs?unit=ssh.service&priority=err&keyword=alert").get_data(as_text=True)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("unrelated", html)
        run.assert_called_once_with("journalctl", "--no-pager", "--lines=100", "--output=short-iso",
                                    "--unit=ssh.service", "--priority=err")

    def test_cli_traces_live_calls_and_isolates_requests(self):
        logs = self.client.get("/logs?priority=err").get_data(as_text=True)
        self.assertIn("journalctl --no-pager --lines=100 --output=short-iso --priority=err", logs)
        accounts = self.client.get("/accounts?user=root").get_data(as_text=True)
        self.assertIn("getent passwd", accounts)
        self.assertIn("getent group", accounts)
        self.assertNotIn("--priority=err", accounts)
        dashboard = self.client.get("/").get_data(as_text=True)
        self.assertIn('data-kind="source"', dashboard)
        self.assertIn("/proc/meminfo", dashboard)
        self.assertIn("df -hP", dashboard)


    def test_firewall_accepted_once_without_command_and_invalid_rejected(self):
        html = self.client.get("/firewall").get_data(as_text=True)
        csrf = re.search(r'name="csrf" value="([^"]+)"', html)[1]
        form = {"protocol": "udp", "port": "5353", "action": "deny", "csrf": csrf}
        with patch("subprocess.Popen", side_effect=AssertionError("firewall called a command")):
            valid = self.client.post("/firewall", data=form)
            self.assertEqual(valid.status_code, 303)
            rendered = self.client.get(valid.location).get_data(as_text=True)
            self.assertIn("ufw deny 5353/udp", rendered)
            self.assertIn("ufw status numbered", rendered)
            self.assertIn("SIMULATION", rendered)
            self.assertIn("방화벽 명령은 실행되지 않았습니다.", rendered)
            self.assertNotIn('data-kind="command"', rendered)
            self.assertEqual(self.client.post("/firewall", data={**form, "port": "65536"}).status_code, 400)
            self.assertEqual(self.client.post("/firewall", data={**form, "csrf": "invalid"}).status_code, 400)
        records = audit.history(self.db)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0][2:], ("ufw deny 5353/udp", audit.OUTCOME))
