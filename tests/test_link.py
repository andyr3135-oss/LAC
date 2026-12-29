"""PLAC side of the PIOC link: what counts as a failure, delivery and the page."""
import json
import os
import sqlite3
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from types import SimpleNamespace
from unittest.mock import mock_open, patch

from core import link
from core.system import Table
from web.app import create_app

KEY = "ab" * 32


def units(*failed, state="ok", looping=()):
    rows = [["cron.service", "loaded", "active", "running", "Cron"]]
    rows += [[u, "loaded", "failed", "failed", ""] for u in failed]
    rows += [[u, "loaded", "activating", "auto-restart", ""] for u in looping]
    return [Table("", (), rows if state == "ok" else [], state)]


def room(memory=40, listed=True, **disks):
    """Disk names become mount points: var=95 is /var at 95 %."""
    rows = {"memory": memory, **{f"disk:/{'' if name == 'root' else name}": p for name, p in ({"root": 50} | disks).items() if p != "unmounted"}}
    return {k: None if p is None else (p, f"사용 {p}%") for k, p in rows.items()}, listed


class Desk:
    """A small stand-in for PIOC that checks and signs like the real one."""

    def __init__(self, port=0):
        self.got, self.status, self.seal = [], 200, True
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                stamp = self.headers["X-Link-Time"]
                good = self.headers["X-Link-Sign"] == link.sign(KEY, stamp, raw, "to-pioc")
                message = json.loads(raw)
                status = outer.status if good else 401
                if status == 200:
                    outer.got.append(message)
                body = json.dumps({"ok": True, "ticket": 7 if message["kind"] != "hello" else None}).encode()
                self.send_response(status)
                if outer.seal:
                    self.send_header("X-Link-Sign", link.sign(KEY, stamp, body, "from-pioc"))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass
        self.server = HTTPServer(("127.0.0.1", port), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()

    def events(self):
        return [(m["target"], m["state"]) for m in self.got if m["kind"] != "hello"]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class LinkTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "audit.sqlite3"
        self.desk = Desk()
        self.addCleanup(lambda: self.desk.close())
        self.now = units()
        self.usage = room()
        for target, value in (("core.link.system.services", lambda: self.now),
                              ("core.link.measure", lambda: self.usage),
                              ("core.link.evidence", lambda unit: ("결과 exit-code", ["log line"]))):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        self.watch = link.Watcher(self.path)

    def connect(self, **more):
        return link.connect(self.path, str(self.desk.port), KEY, **more)

    def look(self, now, times=1):
        self.now = now
        for _ in range(times):
            self.watch.step()

    def test_nothing_happens_without_a_key(self):
        self.look(units("a.service"), 3)
        self.assertFalse((self.path.parent / "link.sqlite3").exists())

    def test_failure_and_recovery_are_sent_once(self):
        self.connect()
        self.look(units("a.service"))
        self.assertEqual(self.desk.events(), [])      # one look is not enough
        self.look(units("a.service"), 5)
        self.assertEqual(self.desk.events(), [("a.service", "failed")])
        self.look(units(), 3)
        self.look(units("a.service"))                 # a short good spell is not a recovery
        self.look(units(), 3)
        self.assertEqual(len(self.desk.events()), 1)
        self.look(units(), 5)
        self.assertEqual(self.desk.events(), [("a.service", "failed"), ("a.service", "recovered")])

    def test_unreadable_state_is_not_a_recovery(self):
        self.connect()
        self.look(units("a.service"), 2)
        self.look(units(state="unavailable"), 10)
        self.look(units(state="empty"), 10)
        self.assertEqual(self.desk.events(), [("a.service", "failed")])
        self.assertIn("읽지 못했습니다", link.overview(self.path)["looked"])

    def test_restart_loop_counts_and_earlier_failures_do_not(self):
        self.now = units("old.service")
        self.connect()
        self.look(units("old.service", looping=("loop.service",)), 3)
        self.assertEqual(self.desk.events(), [("loop.service", "failed")])
        self.assertIn("old.service", [u for _, _, u, state, _ in link.overview(self.path)["units"] if state == "before"])

    def test_waits_for_pioc_and_keeps_the_order(self):
        self.connect()
        port = self.desk.port
        self.desk.close()
        self.look(units("a.service", "b.service"), 2)
        self.look(units("b.service"), 4)
        view = link.overview(self.path)
        self.assertEqual((view["waiting"], view["online"]), (3, False))
        self.watch = link.Watcher(self.path)          # PLAC restarted
        self.desk = Desk(port)
        self.look(units("b.service"))
        self.assertEqual(self.desk.events(), [("a.service", "failed"), ("b.service", "failed"), ("a.service", "recovered")])
        view = link.overview(self.path)
        self.assertEqual((view["waiting"], view["online"], view["events"][0][5]), (0, True, 7))
        with closing(sqlite3.connect(self.path.parent / "link.sqlite3")) as db:
            self.assertEqual({r[0] for r in db.execute("SELECT body FROM events")}, {"{}"})   # logs are gone once delivered

    def test_unsigned_answers_do_not_count(self):
        self.connect()
        self.desk.seal = False
        self.look(units("a.service"), 2)
        view = link.overview(self.path)
        self.assertEqual(view["waiting"], 1)
        self.assertIn("확인하지 못했습니다", view["error"])

    def test_refused_event_does_not_block_the_next(self):
        self.connect()
        self.desk.status = 400
        self.look(units("a.service"), 2)
        self.desk.status = 200
        self.look(units("a.service", "b.service"), 2)
        self.assertEqual(self.desk.events(), [("b.service", "failed")])

    def test_urgent_and_excluded_services(self):
        self.connect()
        link.change(self.path, "a", "noise.service")
        self.look(units("a.service", "noise.service", "c.service"), 2)
        self.assertEqual({m["target"]: m["urgent"] for m in self.desk.got if m["kind"] == "service"}, {"a.service": True, "c.service": False})
        link.change(self.path, "a", "noise.service c.service")
        self.look(units("a.service", "noise.service", "c.service"), 2)
        self.assertEqual(self.desk.events()[-1], ("c.service", "released"))
        for text in ("x;y", "../a", "a" * 130):
            with self.assertRaises(link.LinkError):
                link.change(self.path, text, "")

    def use(self, times=1, **more):
        self.usage = room(**more)
        self.look(self.now, times)

    def test_full_disk_is_sent_once_and_needs_some_room_to_recover(self):
        self.connect()
        self.use(var=90)
        self.assertEqual(self.desk.events(), [])
        self.use(5, var=93)
        self.assertEqual(self.desk.events(), [("disk:/var", "failed")])
        event = self.desk.got[-1]
        self.assertEqual((event["kind"], event["detail"], event["urgent"]), ("resource", "사용 93%", False))
        self.use(6, var=88)                           # just below the limit is not enough
        self.use(3, var=70)
        self.use(1, var=91)
        self.use(3, var=70)
        self.assertEqual(len(self.desk.events()), 1)
        self.use(1, var=70)
        self.assertEqual(self.desk.events()[1:], [("disk:/var", "recovered")])

    def limits(self, target, name, looks):
        """90 is already short; 87 is not yet enough. Just beside them the answer flips."""
        self.connect()
        self.use(9, **{name: 89.9})
        self.assertEqual(self.desk.events(), [])
        self.use(looks, **{name: 90})
        self.assertEqual(self.desk.events(), [(target, "failed")])
        self.use(9, **{name: 87})
        self.assertEqual(len(self.desk.events()), 1)
        self.use(4, **{name: 86.9})
        self.assertEqual(self.desk.events()[1:], [(target, "recovered")])

    def test_exact_disk_limits(self):
        self.limits("disk:/var", "var", 2)

    def test_exact_memory_limits(self):
        with patch("core.link.big_processes", return_value=[]):
            self.limits("memory", "memory", 4)

    def test_short_memory_must_last(self):
        self.connect()
        with patch("core.link.big_processes", return_value=["java 3.1 GiB"]):
            self.use(3, memory=97)
            self.use(1, memory=60)
            self.use(3, memory=97)
            self.assertEqual(self.desk.events(), [])
            self.use(1, memory=97)
        self.assertEqual(self.desk.events(), [("memory", "failed")])
        self.assertEqual(self.desk.got[-1]["logs"], ["java 3.1 GiB"])

    def test_unreadable_usage_changes_nothing(self):
        self.connect()
        self.use(2, var=95, memory=50)
        self.use(9, var=None, memory=None)
        self.assertEqual(self.desk.events(), [("disk:/var", "failed")])
        self.assertEqual(link.overview(self.path)["looked"], "메모리 사용량을 읽지 못했습니다. 디스크 사용량을 읽지 못했습니다.")
        self.use(9, listed=False)
        self.assertEqual(len(self.desk.events()), 1)

    def test_disks_are_still_watched_while_systemd_is_silent(self):
        self.connect()
        self.look(units("a.service"), 1)
        self.now = units(state="unavailable")
        self.use(3, var=95)
        self.assertEqual(self.desk.events(), [("disk:/var", "failed")])
        self.look(units("a.service"), 1)              # the count waited meanwhile
        self.assertEqual(self.desk.events()[1:], [("a.service", "failed")])

    def test_unmounted_disk_is_released(self):
        self.connect()
        self.use(2, var=95)
        self.use(3)
        self.assertEqual(len(self.desk.events()), 1)
        self.use(1)
        self.assertEqual(self.desk.events()[1:], [("disk:/var", "released")])

    def test_limits_and_skipped_disks(self):
        self.connect()
        self.use(4, var=95, backup=99, memory=95)
        self.assertEqual({t for t, _ in self.desk.events()}, {"disk:/var", "disk:/backup", "memory"})
        link.change(self.path, "", "", "90", "", "/backup/")
        self.use(5, var=95, backup=99, memory=95)
        self.assertEqual(set(self.desk.events()[3:]), {("disk:/backup", "released"), ("memory", "released")})
        link.change(self.path, "", "")                # settings that are not sent stay
        conf = link.load(self.path)
        self.assertEqual((conf["disk"], conf["memory"], conf["skip"]), (90, None, ["/backup"]))
        states = {name: state for _, name, _, _, state in link.overview(self.path)["resources"]}
        self.assertEqual(states, {"메모리": "released", "디스크 /": "recovered", "디스크 /var": "failed", "디스크 /backup": "released"})
        for bad in (("49", "", ""), ("100", "", ""), ("x", "", ""), ("", "9.5", ""), ("", "", "var"), ("", "", "/a\x07")):
            with self.assertRaises(link.LinkError):
                link.change(self.path, "", "", *bad)

    def test_settings_from_before_this_feature(self):
        self.connect()
        conf = link.load(self.path)
        for name in ("disk", "memory", "skip"):
            del conf[name]
        link.save(self.path, conf)
        self.use(2, var=90)
        self.assertEqual(self.desk.events(), [("disk:/var", "failed")])

    def test_connect_checks_first(self):
        for port, key in ((str(self.desk.port), "cd" * 32), ("80", KEY), ("x", KEY), (str(self.desk.port), "short")):
            with self.assertRaises(link.LinkError):
                link.connect(self.path, port, key)
        self.assertIsNone(link.load(self.path))
        self.connect()
        self.assertEqual(os.stat(self.path.parent / "link.json").st_mode & 0o777, 0o600)
        self.look(units("a.service"), 2)
        link.disconnect(self.path)
        self.look(units("b.service"), 3)
        self.assertEqual(self.desk.events(), [("a.service", "failed")])

    def test_secrets_are_hidden(self):
        for text, secret in (("password=hunter2 next", "hunter2"), ("API_KEY: abc123", "abc123"), ("Authorization: Bearer zzz9", "zzz9"),
                             ("postgres://app:pw77@db/x", "pw77"), ('"token": "qq11"', "qq11"), ("비밀번호: 가나다1", "가나다1")):
            self.assertNotIn(secret, link.clean(text), text)
        self.assertEqual(link.clean("Main process exited, code=exited, status=1/FAILURE"), "Main process exited, code=exited, status=1/FAILURE")

    def test_page(self):
        client = create_app({"TESTING": True, "AUDIT_DB": self.path}).test_client()
        self.assertIn("연결 안 됨", client.get("/link").get_data(as_text=True))
        self.assertEqual(client.post("/link", data={"action": "connect"}).status_code, 403)
        with client.session_transaction() as session:
            csrf = session["csrf"]
        form = {"csrf": csrf, "action": "connect", "port": str(self.desk.port), "key": "00" * 32}
        self.assertIn("연결 키가 맞지 않습니다", client.post("/link", data=form).get_data(as_text=True))
        page = client.post("/link", data={**form, "key": KEY}, follow_redirects=True).get_data(as_text=True)
        self.assertIn("PIOC와 연결했습니다", page)
        self.assertNotIn(KEY, page)
        page = client.post("/link", data={"csrf": csrf, "action": "change", "urgent": "<b>"}).get_data(as_text=True)
        self.assertIn("서비스 이름을 확인하세요", page)
        self.assertNotIn("<b>", page)
        self.usage = room(var=95)
        self.look(units(), 2)
        page = client.post("/link", data={"csrf": csrf, "action": "change", "disk": "80", "memory": "", "skip": "/x"}, follow_redirects=True).get_data(as_text=True)
        for text in ("감시 설정을 저장했습니다", "디스크 /var", "사용 95%", "부족", "감시 안 함"):
            self.assertIn(text, page)
        page = client.post("/link", data={"csrf": csrf, "action": "change", "disk": "7", "skip": "/x"}).get_data(as_text=True)
        self.assertIn("50~99", page)
        client.post("/link", data={"csrf": csrf, "action": "disconnect"})
        self.assertIsNone(link.load(self.path))


class PageGuardTests(TestCase):
    def test_login_is_required(self):
        with TemporaryDirectory() as folder:
            app = create_app({"TESTING": True, "AUTH_ENABLED": True, "AUDIT_DB": Path(folder) / "a.sqlite3", "AUTH_DB": Path(folder) / "auth.sqlite3"})
            self.assertEqual(app.test_client().get("/link").status_code, 302)
            self.assertEqual(app.test_client().post("/link").status_code, 401)


class MeasureTests(TestCase):
    def drives(self, *lines):
        with patch("builtins.open", mock_open(read_data="".join(f"{x} 0 0\n" for x in lines))):
            return link.drives()

    def test_only_writable_local_disks_once_each(self):
        self.assertEqual(self.drives(
            "/dev/sda3 / ext4 rw,relatime", "/dev/sda3 /var/snap/x ext4 rw", "/dev/loop1 /snap/core squashfs ro,nodev",
            "tmpfs /run tmpfs rw", "nas:/x /mnt/nas nfs4 rw", "/dev/sdb1 /media/me/USB vfat rw",
            "/dev/sdc1 /srv/my\\040data xfs rw", "/dev/sdd1 /ro ext4 ro,relatime", "/dev/sde1 /a\\012b ext4 rw"), ["/", "/srv/my data"])

    def test_percent_like_df_and_file_count(self):
        def fs(**more):
            return SimpleNamespace(**{**dict(f_frsize=4096, f_blocks=1000, f_bfree=150, f_bavail=100, f_files=100, f_ffree=80, f_favail=80), **more})
        with patch("core.link.os.statvfs", return_value=fs()):
            percent, text = link.disk_reading("/")
            self.assertAlmostEqual(percent, 100 * 850 / 950)      # what root keeps back is not free
            self.assertNotIn("파일 개수", text)
        with patch("core.link.os.statvfs", return_value=fs(f_ffree=1, f_favail=1)):
            percent, text = link.disk_reading("/")
            self.assertEqual(percent, 99)
            self.assertIn("파일 개수 한도의 99.0% 사용", text)
        with patch("core.link.os.statvfs", return_value=fs(f_bfree=1000, f_bavail=990)):
            self.assertNotIn("파일 개수", link.disk_reading("/")[1])      # nearly empty: not worth a word
        with patch("core.link.os.statvfs", return_value=fs(f_files=0, f_ffree=0, f_favail=0)):
            self.assertLess(link.disk_reading("/")[0], 90)        # btrfs has no such limit

    def test_this_host(self):
        usage, listed = link.measure()
        self.assertTrue(listed)
        self.assertGreater(usage["memory"][0], 0)
        self.assertTrue(link.big_processes())
        with patch("core.link.drives", side_effect=OSError), patch("core.link.memory_reading", side_effect=ValueError):
            self.assertEqual(link.measure(), ({"memory": None}, False))


class EvidenceTests(TestCase):
    def test_reason_without_the_obvious_and_with_masked_logs(self):
        status = dict(ActiveState="failed", SubState="failed", Result="exit-code", ExecMainCode="1", ExecMainStatus="3", NRestarts="0")
        logs = [Table("", (), [("token=abc987",)] * 9, "ok")]
        with patch("core.link.management.service_status", return_value=status), patch("core.link.system.journal", return_value=logs):
            detail, lines = link.evidence("a.service")
        self.assertTrue(detail.startswith("결과 exit-code"), detail)
        self.assertEqual(lines, ["token=***"] * link.LOG_LINES)
