"""Separate systemd state from a service's readiness to accept loopback connections."""
import re
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from core import audit, basic_controls, management, system
from web.app import create_app


def free_port():
    with socket.socket() as probe:
        probe.bind((management.READY_HOST, 0))
        return probe.getsockname()[1]


class DelayedListener:
    """Bind a loopback port only after a delay, like a service still importing modules."""

    def __init__(self, port, delay):
        self.port, self.delay = port, delay
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)

    def serve(self):
        if self.stop.wait(self.delay):
            return
        with socket.socket() as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((management.READY_HOST, self.port))
            server.listen()
            server.settimeout(0.1)
            while not self.stop.is_set():
                try:
                    server.accept()[0].close()
                except OSError:
                    pass

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(2)


def service_plan(operation, port):
    return management.Plan((management.SYSTEMCTL, operation, "lab.service"),
                           (management.SYSTEMCTL, "show", "--property=ActiveState", "--value", "lab.service"),
                           helper=("service-" + operation, "lab.service"), ready_port=port)


def status(active="active", sub="running", result="success", code="0", exit_status="0", restarts="0"):
    return {"ActiveState": active, "SubState": sub, "Result": result, "ExecMainCode": code,
            "ExecMainStatus": exit_status, "NRestarts": restarts}


class systemd_reports:
    """Patch the first ActiveState read and the later status reads, which may change over time."""

    def __init__(self, state, *later):
        self.patches = [patch.object(management, "run_result", return_value=system.CommandResult((), state + "\n", 0)),
                        patch.object(management, "service_status", side_effect=self.next_status),
                        patch.object(management, "SETTLE_SECONDS", 0.3), patch.object(management, "SETTLE_INTERVAL", 0.05)]
        self.later = list(later) or [status()]

    def next_status(self, unit):
        return self.later.pop(0) if len(self.later) > 1 else self.later[0]

    def __enter__(self):
        for item in self.patches:
            item.start()
        return self

    def __exit__(self, *_):
        for item in reversed(self.patches):
            item.stop()


class ServiceReadiness(unittest.TestCase):
    def test_port_input_is_optional_and_bounded(self):
        self.assertIsNone(management.ready_port(""))
        self.assertEqual(management.ready_port("18461"), 18461)
        for raw in ("0", "65536", "080", "80;id", " 80", "-1", "１２"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                management.ready_port(raw)
        self.assertIn("ready_port", management.ACTIONS["service-restart"][1])
        self.assertNotIn("ready_port", management.ACTIONS["service-stop"][1])
        self.assertNotIn("ready_port", management.ADMIN_FIELDS["service-start"])

    def test_active_without_port_says_readiness_is_unchecked(self):
        with systemd_reports("active"):
            outcome, verification = management.verify_service(service_plan("start", None))
        self.assertTrue(verification["verified"])
        self.assertIn("확인하지 않음", outcome)
        self.assertIn("유지", outcome)
        self.assertEqual(verification["readiness"], {"checked": False})
        self.assertEqual(verification["stability"]["final"], "active")

    def test_unit_that_exits_after_reporting_active_is_not_a_success(self):
        exited = status("failed", "failed", "exit-code", "1", "3")
        with systemd_reports("active", status(), exited):
            outcome, verification = management.verify_service(service_plan("start", None))
        self.assertFalse(verification["verified"])
        self.assertTrue(outcome.startswith("결과 미확인 · active였던 서비스가"), outcome)
        self.assertIn("failed로 바뀜", outcome)
        self.assertIn("결과 exit-code · 종료 코드 3", outcome)
        self.assertEqual(verification["failure"]["ExecMainStatus"], "3")

    def test_restart_loop_is_detected_even_while_active(self):
        with systemd_reports("active", status(restarts="0"), status(restarts="1")):
            outcome, verification = management.verify_service(service_plan("restart", None))
        self.assertFalse(verification["verified"])
        self.assertIn("자동 재시작됨", outcome)
        self.assertIn("자동 재시작 1회", outcome)

    def test_port_wait_stops_early_when_the_unit_stops(self):
        port = free_port()
        crashed = status("failed", "failed", "signal", "2", "9")
        with systemd_reports("active", status(), crashed), patch.object(management, "READY_TIMEOUT", 5):
            outcome, verification = management.verify_service(service_plan("start", port))
        self.assertFalse(verification["verified"])
        self.assertTrue(verification["readiness"]["stopped"])
        self.assertLess(verification["readiness"]["ms"], 2500)
        self.assertIn("시그널 9", outcome)

    def test_immediate_failure_attaches_systemd_verdict(self):
        with systemd_reports("failed", status("failed", "failed", "exit-code", "1", "1")):
            outcome, verification = management.verify_service(service_plan("start", None))
        self.assertIn("관측 상태 failed", outcome)
        self.assertIn("종료 코드 1", outcome)
        self.assertEqual(verification["unit"], "lab.service")

    def test_status_parser_and_summary(self):
        output = "ActiveState=failed\nSubState=failed\nResult=signal\nExecMainCode=2\nExecMainStatus=15\nNRestarts=0\n"
        with patch.object(management, "run", return_value=output) as runner:
            parsed = management.service_status("lab.service")
        self.assertEqual(runner.call_args.args[-2:], ("--", "lab.service"))
        self.assertEqual(management.failure_summary(parsed), "상태 failed/failed · 결과 signal · 시그널 15")
        self.assertEqual(management.failure_summary(status()), "상태 active/running")

    def test_refused_then_accepted_is_recorded(self):
        port = free_port()
        with DelayedListener(port, 0.6), systemd_reports("active"):
            outcome, verification = management.verify_service(service_plan("restart", port))
        ready = verification["readiness"]
        self.assertTrue(verification["verified"], outcome)
        self.assertTrue(ready["accepted"])
        self.assertGreaterEqual(ready["refused"], 1)
        self.assertGreaterEqual(ready["ms"], 500)
        self.assertIn("연결 수락", outcome)
        self.assertIn(f"{port} 연결 수락", verification["output"])

    def test_active_without_listener_is_unconfirmed(self):
        port = free_port()
        with systemd_reports("active"), patch.object(management, "READY_TIMEOUT", 0.5):
            outcome, verification = management.verify_service(service_plan("start", port))
        self.assertTrue(outcome.startswith("결과 미확인"), outcome)
        self.assertFalse(verification["verified"])
        self.assertFalse(verification["readiness"]["accepted"])
        self.assertGreaterEqual(verification["readiness"]["refused"], 1)

    def test_failed_systemd_state_skips_port_probe(self):
        with systemd_reports("failed"), patch.object(management, "wait_for_port") as waiting:
            outcome, verification = management.verify_service(service_plan("start", 1))
        waiting.assert_not_called()
        self.assertFalse(verification["verified"])
        self.assertIn("관측 상태 failed", outcome)

    def test_stop_never_probes_a_port(self):
        with systemd_reports("inactive"), patch.object(management, "wait_for_port") as waiting:
            outcome, _ = management.verify_service(service_plan("stop", None))
        waiting.assert_not_called()
        self.assertEqual(outcome, "실제 변경 완료 · 서비스 상태 inactive")

    def test_preview_rejects_a_port_already_served_by_another_process(self):
        port = free_port()
        with DelayedListener(port, 0), patch.object(management, "run", return_value="inactive\n"), \
             patch.object(management, "admin_ids", return_value=()):
            for _ in range(50):
                if management.probe_port(port, 0.1) == "accepted":
                    break
            with self.assertRaisesRegex(ValueError, "이미 연결을 받고"):
                management.plan("service-start", {"unit": "lab.service", "ready_port": str(port)})
        with patch.object(management, "run", return_value="inactive\n"), \
             patch.object(management, "admin_ids", return_value=()):
            prepared = management.plan("service-start", {"unit": "lab.service", "ready_port": str(port)})
        self.assertEqual(prepared.ready_port, port)
        self.assertEqual(prepared.helper, ("service-start", "lab.service"))
        self.assertIn(f"</dev/tcp/127.0.0.1/{port}", prepared.verification)



class ServiceBootLookup(unittest.TestCase):
    """The list renders without scanning every unit file; the inspector asks for one unit."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.client = create_app({"TESTING": True, "AUDIT_DB": Path(self.directory.name) / "audit.sqlite3"}).test_client()

    def tearDown(self):
        self.directory.cleanup()

    def test_page_does_not_list_unit_files(self):
        commands = []
        original = system.run

        def record(*args, **kwargs):
            commands.append(args)
            return original(*args, **kwargs)

        with patch.object(system, "run", side_effect=record):
            response = self.client.get("/services")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("list-unit-files", [part for command in commands for part in command])
        self.assertIn(b'data-boot-url="/services/boot"', response.data)

    def test_boot_lookup_validates_and_reads_one_unit(self):
        self.assertEqual(self.client.get("/services/boot?unit=ssh.service;id").status_code, 400)
        self.assertEqual(self.client.get("/services/boot?unit=--all").status_code, 400)
        with patch.object(system, "run", return_value="enabled\n") as runner:
            response = self.client.get("/services/boot?unit=lab.service")
        self.assertEqual(response.get_json(), {"state": "ok", "value": "enabled"})
        self.assertEqual(runner.call_args.args, ("systemctl", "show", "--property=UnitFileState", "--value", "--", "lab.service"))
        with patch.object(system, "run", side_effect=system.ReadError("denied", "systemctl")):
            self.assertEqual(self.client.get("/services/boot?unit=lab.service").get_json()["state"], "error")



class ServiceFailureFlow(unittest.TestCase):
    """Apply a start that exits right away and read the result page and audit record."""

    def test_failure_verdict_is_audited_and_journal_is_only_rendered(self):
        secret_line = "2026-12-22T02:03:28+0000 host sh[1]: lac-fail: configuration file /etc/lac-fail.conf is missing"
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "audit.sqlite3"
            client = create_app({"TESTING": True, "AUDIT_DB": db, "ADMIN_LIVE": True}).test_client()

            def value(response, key):
                return re.search(f'name="{key}" value="([^"]+)"', response.get_data(as_text=True))[1]

            journal_calls = []

            def fake_journal(unit, **kwargs):
                journal_calls.append((unit, kwargs))
                return [system.Table("Journal", ("로그",), [(secret_line,)], "ok")]

            exited = status("failed", "failed", "exit-code", "1", "3")
            with patch.object(basic_controls, "current_helper", return_value=True), \
                 patch.object(basic_controls, "schedules", return_value=[]), \
                 patch.object(basic_controls, "run", return_value="executed"), \
                 systemd_reports("active", status(), exited), \
                 patch("web.app.journal", side_effect=fake_journal):
                csrf = value(client.get("/manage"), "csrf")
                preview = client.post("/manage", data={"operation": "service-start", "unit": "lac-fail.service",
                                                       "ready_port": "", "csrf": csrf})
                applied = client.post("/manage/apply", data={"csrf": csrf, "confirm": "yes", "entry": value(preview, "entry")})
                self.assertEqual(applied.status_code, 303)
                page = client.get(applied.headers["Location"]).get_data(as_text=True)
            entry = audit.history(db)[0]
            detail = audit.details(db, [entry[0]])[entry[0]]
            self.assertTrue(entry[3].startswith("결과 미확인 · active였던 서비스가"), entry[3])
            self.assertEqual(detail["verification"]["failure"]["ExecMainStatus"], "3")
            self.assertIsInstance(detail["started_at"], int)
            self.assertEqual(journal_calls[0][0], "lac-fail.service")
            self.assertEqual(journal_calls[0][1]["since_epoch"], detail["started_at"] - 1)
            self.assertIn("작업 이후 로그 · lac-fail.service", page)
            self.assertIn("lac-fail.conf is missing", page)
            self.assertIn("종료 코드 3", page)
            self.assertNotIn("lac-fail.conf", db.read_bytes().decode("utf-8", "replace"))

    def test_journal_since_is_bounded(self):
        import time
        for bad in (-1, int(time.time()) + 60, int(time.time()) - 8 * 86400, "1700000000"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                system.journal("lab.service", since_epoch=bad)
        with self.assertRaises(ValueError):
            system.journal("lab.service", window="1h", since_epoch=int(time.time()))
        with patch.object(system, "run", return_value="") as runner:
            system.journal("lab.service", since_epoch=int(time.time()) - 5)[0].rows
        self.assertTrue(any(str(part).startswith("--since=@") for part in runner.call_args.args))


if __name__ == "__main__":
    unittest.main()
