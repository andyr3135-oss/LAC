"""Separate systemd state from a service's readiness to accept loopback connections."""
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from core import management, system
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


def systemd_reports(state):
    return patch.object(management, "run_result", return_value=system.CommandResult((), state + "\n", 0))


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
        self.assertEqual(verification["readiness"], {"checked": False})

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


if __name__ == "__main__":
    unittest.main()
