"""Watching other servers: PTAC's list, a real sshd on loopback, and when a server counts as lost."""
import getpass
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from core import link, remote
from tests.test_link import KEY, Desk, room, units
from web.app import create_app

SSHD = shutil.which("sshd") or "/usr/sbin/sshd"


def row(i=1, name="web-01", **more):
    return {"id": i, "name": name, "host": "192.0.2.10", "port": 22, "user": "ops", "key": None, "jump": None, "alias": None, **more}


def answer(*failed, memory=40, disks=None, machine="far", systemd=True):
    """What a server says; percentages like the other tests."""
    space = {p: os.statvfs_result((4096, 4096, 1000, 1000 - n, 1000 - n, 100, 90, 90, 0, 255)) for p, n in (disks or {"/": 500}).items()}
    return remote.Look(machine, units(*failed)[0].rows if systemd else None,
                       {"MemTotal": 1000000, "MemAvailable": 1000000 - memory * 10000, "SwapTotal": 0, "SwapFree": 0},
                       [f"/dev/sd{n} {p} ext4 rw 0 0" for n, p in enumerate(space)], space)


class Listed(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tac = Path(folder.name) / "tac"
        self.tac.mkdir()
        p = patch.dict(os.environ, {"TAC_DATA_DIR": str(self.tac)})
        p.start()
        self.addCleanup(p.stop)

    def share(self, *rows, mode=0o600, **more):
        file = self.tac / "servers.json"
        file.write_text(json.dumps({"schema": 1, "servers": rows, **more}))
        file.chmod(mode)


class BookTests(Listed):
    def test_reads_the_list_with_jumps(self):
        self.share(row(), row(2, "db", host="10.0.0.5", jump=1, alias="tac-via-a", key="/k y"))
        db = remote.book()["2"]
        self.assertEqual(db.address, "ops@10.0.0.5:22 · 경유 ops@192.0.2.10:22")
        argv = remote.argv(db, "/tmp/x")
        proxy = next(a for a in argv if a.startswith("ProxyCommand="))
        self.assertIn("-W 10.0.0.5:22 -- 192.0.2.10", proxy)
        self.assertIn("StrictHostKeyChecking=yes", proxy)
        self.assertIn("HostKeyAlias=tac-via-a", argv)

    def test_refuses_what_it_cannot_trust(self):
        with self.assertRaisesRegex(remote.ListError, "없습니다"):
            remote.book()
        for bad in (row(host="-oProxyCommand=x"), row(host="a b"), row(user="-x"), row(port="22"), row(port=0), row(key="id"),
                    row(alias="a b"), row(jump=9), row(id=True), row(name=None), "x"):
            self.share(bad)
            with self.assertRaises(remote.ListError, msg=bad):
                remote.book()
        self.share(row(), mode=0o644)
        with self.assertRaisesRegex(remote.ListError, "권한"):
            remote.book()
        self.share(row(), schema=2)
        with self.assertRaises(remote.ListError):
            remote.book()


class FleetTests(Listed):
    def setUp(self):
        super().setUp()
        self.path = self.tac.parent / "plac" / "audit.sqlite3"
        self.desk = Desk()
        self.addCleanup(self.desk.close)
        self.says = {"1": answer(), "2": answer()}
        self.tried = []

        def look(server, sockets):
            self.tried.append(server.name)
            said = self.says[server.id]
            if isinstance(said, Exception):
                raise said
            return said
        for target, value in (("core.link.system.services", units), ("core.link.measure", room), ("core.link.remote.look", look),
                              ("core.link.own_machine", lambda: "here"), ("core.link.host", lambda: "this-pc"),
                              ("core.link.remote.evidence", lambda server, unit, sockets, lines: (
                                  dict(ActiveState="failed", SubState="failed", Result="exit-code", ExecMainCode="1", ExecMainStatus="3", NRestarts="0"), ["token=abc"] * 9)),
                              ("core.link.remote.programs", lambda server, sockets: [("java", 2 << 20), ("java", 1 << 20), ("sh", 4096)])):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        self.share(row(), row(2, "db-01", host="192.0.2.11"))
        link.connect(self.path, str(self.desk.port), KEY)
        self.watch, self.fleet = link.Watcher(self.path), link.Fleet(self.path)

    def look(self, times=1, **says):
        self.says.update({k[1:]: v for k, v in says.items()})
        for _ in range(times):
            self.fleet.step()
        self.watch.step()

    def events(self):
        return [(m["host"], m["target"], m["state"]) for m in self.desk.got if m["kind"] != "hello"]

    def rows(self):
        return {s["title"]: (s["state"], s["note"]) for s in link.overview(self.path)["servers"]}

    def test_nothing_is_contacted_until_chosen(self):
        self.look(3)
        self.assertEqual(self.tried, [])
        self.assertEqual(self.rows(), {"web-01": ("released", ""), "db-01": ("released", "")})

    def test_failures_carry_the_name_of_the_server(self):
        self.says["1"] = answer("old.service")
        self.assertEqual(link.choose(self.path, {"1": False, "2": False}), {})
        self.assertEqual(self.rows()["web-01"][0], "waiting")
        self.look(2, _1=answer("old.service", "nginx.service", disks={"/": 500, "/var": 950}), _2=answer("nginx.service"))
        self.assertEqual(sorted(self.events()), [("db-01", "nginx.service", "failed"), ("web-01", "disk:/var", "failed"), ("web-01", "nginx.service", "failed")])
        event = next(m for m in self.desk.got if m.get("target") == "nginx.service")
        self.assertEqual((event["kind"], event["detail"], event["logs"]), ("service", "결과 exit-code · 종료 코드 3", ["token=***"] * link.LOG_LINES))
        self.look(4, _1=answer("old.service"), _2=answer("nginx.service"))
        self.assertEqual(set(self.events()[3:]), {("web-01", "disk:/var", "released"), ("web-01", "nginx.service", "recovered")})
        self.look(4, _2=answer(memory=97))
        self.assertEqual(next(m for m in self.desk.got if m.get("target") == "memory")["logs"], ["java 3.0 GiB (2개)", "sh 4 MiB"])

    def test_lost_server_is_one_event_and_holds_the_rest(self):
        link.choose(self.path, {"1": True, "2": False})
        self.look(2, _1=answer("nginx.service"))
        gone = remote.Unseen("제한 시간 안에 응답이 없습니다.")
        self.look(3, _1=gone)                        # a reboot may take that long
        self.look(1, _1=answer("nginx.service"))
        self.look(3, _1=gone)
        self.assertEqual(len(self.events()), 1)
        self.look(9, _1=gone)
        self.assertEqual(self.events()[1:], [("web-01", "server", "failed")])
        self.assertEqual((self.desk.got[-1]["kind"], self.desk.got[-1]["urgent"], self.desk.got[-1]["detail"]), ("server", True, gone.reason))
        self.assertEqual(self.rows()["web-01"], ("failed", gone.reason))
        self.look(4, _1=answer("nginx.service"))
        self.assertEqual(self.events()[2:], [("web-01", "server", "recovered")])

    def test_trouble_on_this_pc_says_nothing_about_servers(self):
        link.choose(self.path, {"1": False})
        self.look(9, _1=remote.Unseen("이 PC의 네트워크가 끊겨 있습니다.", True))
        self.assertEqual(self.events(), [])
        self.assertEqual(self.rows()["web-01"], ("unknown", "이 PC의 네트워크가 끊겨 있습니다."))

    def test_server_behind_a_lost_one_is_not_reported_too(self):
        self.share(row(), row(2, "db-01", host="10.0.0.5", jump=1, alias="x"))
        link.choose(self.path, {"1": False, "2": False})
        gone = remote.Unseen("SSH 포트가 연결을 거부합니다.")
        self.look(6, _1=gone, _2=gone)
        self.assertEqual(self.events(), [("web-01", "server", "failed")])
        self.assertIn("경유 서버 web-01", self.rows()["db-01"][1])

    def test_only_servers_that_answer_can_be_chosen(self):
        self.says = {"1": remote.Unseen("인증에 실패했습니다."), "2": answer(machine="here")}
        refused = link.choose(self.path, {"1": False, "2": False})
        self.assertEqual(refused["web-01"], "인증에 실패했습니다.")
        self.assertIn("이 PC입니다", refused["db-01"])
        self.assertEqual(link.load(self.path)["servers"], {})
        with self.assertRaises(link.LinkError):
            link.choose(self.path, {"9": False})

    def test_unchosen_removed_or_replaced_servers_are_released(self):
        link.choose(self.path, {"1": False, "2": False})
        self.look(2, _1=answer("a.service"), _2=answer("b.service"))
        self.share(row(name="renamed"), row(2, "db-01", host="192.0.2.99"))      # same id, another machine
        self.tried.clear()
        self.look()
        self.assertEqual(self.events()[2:], [("db-01", "b.service", "released")])
        self.assertEqual(self.tried, ["renamed"])
        link.choose(self.path, {})
        self.look()
        self.assertEqual(self.events()[3:], [("web-01", "a.service", "released")])      # the name on the ticket
        self.assertEqual(self.rows(), {"renamed": ("released", ""), "db-01": ("released", "")})

    def test_unreadable_list_changes_nothing(self):
        link.choose(self.path, {"1": False})
        self.look(2, _1=answer("a.service"))
        (self.tac / "servers.json").unlink()
        self.look(9)
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(list(link.load(self.path)["servers"]), ["1"])
        self.assertIn("없습니다", link.overview(self.path)["book"])

    def test_server_without_systemd(self):
        link.choose(self.path, {"1": False})
        self.look(2, _1=answer(systemd=False, disks={"/": 990}))
        self.assertEqual(self.events(), [("web-01", "disk:/", "failed")])
        self.assertEqual(self.rows()["web-01"], ("recovered", "서비스 상태를 읽지 못했습니다."))

    def test_same_names_are_told_apart(self):
        self.share(row(), row(2, host="192.0.2.11"), row(3, "this-pc"))
        self.assertEqual(set(self.rows()), {"web-01 (192.0.2.10:22)", "web-01 (192.0.2.11:22)", "this-pc (192.0.2.10:22)"})

    def test_database_from_before(self):
        file = self.path.parent / "link.sqlite3"
        file.unlink()
        with closing(sqlite3.connect(file)) as db, db:
            db.executescript("""CREATE TABLE units(unit TEXT PRIMARY KEY, state TEXT NOT NULL, since TEXT NOT NULL);
                CREATE TABLE events(seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, unit TEXT NOT NULL, state TEXT NOT NULL, at TEXT NOT NULL,
                    body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting', ticket INTEGER, sent TEXT);
                INSERT INTO units VALUES('a.service','failed','2026-12-23T00:00:00+00:00');
                INSERT INTO events(id,unit,state,at,body,status) VALUES('x','a.service','failed','2026-12-23T00:00:00+00:00','{}','sent');""")
        view = link.overview(self.path)
        self.assertEqual(view["units"], [("", "this-pc", "a.service", "failed", "2026-12-23T00:00:00+00:00")])
        self.assertEqual(view["events"][0][1:3], ("this-pc", "a.service"))
        for _ in range(4):
            self.watch.step()
        self.assertEqual(self.events(), [("this-pc", "a.service", "recovered")])

    def test_page(self):
        self.share(row(name="<b>web"), row(2, "db-01", host="192.0.2.11"))
        self.says["2"] = remote.Unseen("인증에 실패했습니다.")
        client = create_app({"TESTING": True, "AUDIT_DB": self.path}).test_client()
        self.assertIn("&lt;b&gt;web", client.get("/link").get_data(as_text=True))
        with client.session_transaction() as session:
            form = {"csrf": session["csrf"], "action": "servers"}
        page = client.post("/link", data={**form, "watch": ["1", "2"], "urgent": ["1"]}, follow_redirects=True).get_data(as_text=True)
        self.assertIn("db-01: 인증에 실패했습니다.", page)
        self.assertIn("1대 감시", page)
        self.assertEqual(link.load(self.path)["servers"], {"1": {"at": "ops@192.0.2.10:22", "urgent": True}})
        self.assertIn("다시 고르세요", client.post("/link", data={**form, "watch": "7"}).get_data(as_text=True))
        self.look(1)
        self.assertIn("디스크 /", client.get("/link").get_data(as_text=True))


@skipUnless(os.access(SSHD, os.X_OK), "sshd not installed")
class RealSsh(Listed):
    """A throwaway sshd of this user on loopback."""

    def setUp(self):
        super().setUp()
        for name in ("host", "user", "other"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.tac / name)], check=True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        (self.tac / "conf").write_text(f"Port {self.port}\nListenAddress 127.0.0.1\nHostKey {self.tac}/host\nPidFile none\nUsePAM no\nStrictModes no\n"
                                       f"AuthorizedKeysFile {self.tac}/user.pub\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n")
        self.trust("host")
        self.sshd = None
        self.start()
        self.addCleanup(lambda: (self.sshd.terminate(), self.sshd.wait()))
        self.sockets = self.tac / "s"

    def start(self):
        self.sshd = subprocess.Popen([SSHD, "-D", "-f", str(self.tac / "conf")], stderr=subprocess.DEVNULL)
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(.05)
        self.fail("sshd did not start")

    def trust(self, name):
        public = " ".join((self.tac / f"{name}.pub").read_text().split()[:2])
        (self.tac / "known_hosts").write_text(f"[127.0.0.1]:{self.port} {public}\nvia {public}\n")

    def server(self, **more):
        me = dict(host="127.0.0.1", port=self.port, user=getpass.getuser(), key=str(self.tac / "user"))
        self.share(row(**{**me, **more}), row(2, "inner", **me, jump=1, alias="via"))
        return remote.book()

    def test_same_answer_as_reading_this_pc_directly(self):
        for server in self.server().values():        # directly, and through itself
            look = remote.look(server, self.sockets)
            self.assertEqual(look.machine, link.own_machine())
            here, there = link.measure(), link.measure_far(look)
            self.assertEqual((here[1], here[0].keys()), (there[1], there[0].keys()))
            for target, reading in here[0].items():
                self.assertAlmostEqual(reading[0], there[0][target][0], delta=3, msg=target)
        self.assertTrue(link.biggest(remote.programs(server, self.sockets)))
        status, logs = remote.evidence(server, "no-such-unit.service", self.sockets, 6)
        self.assertEqual(status.keys(), set(link.management.STATUS_PROPERTIES))

    def reason(self, server):
        with self.assertRaises(remote.Unseen) as caught:
            remote.look(server, self.tac / os.urandom(4).hex())
        return caught.exception.reason, caught.exception.ours

    def test_reasons(self):
        self.assertIn("인증", self.reason(self.server(key=str(self.tac / "other"))["1"])[0])
        self.assertTrue(self.reason(self.server(key=str(self.tac / "missing"))["1"])[1])
        server = self.server()["1"]
        self.trust("other")
        self.assertIn("다릅니다", self.reason(server)[0])
        before = (self.tac / "known_hosts").read_text()
        (self.tac / "known_hosts").write_text("")
        self.assertIn("등록되지", self.reason(server)[0])
        self.assertEqual((self.tac / "known_hosts").read_text(), "", before)      # nothing is trusted here
        self.trust("host")
        self.sshd.terminate()
        self.sshd.wait()
        self.assertEqual(self.reason(server), ("SSH 포트가 연결을 거부합니다.", False))
        self.start()
        self.assertTrue(remote.look(server, self.sockets).units)
