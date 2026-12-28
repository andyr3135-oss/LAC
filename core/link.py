"""Watch services, disks and memory and report trouble to PIOC, the ticket desk on this PC.

This PC is watched directly. Other servers are watched over SSH (core/remote.py)
once the administrator picks them from the ones registered in PTAC.

Nothing runs until an administrator pastes the key that PIOC shows. Events
wait in link.sqlite3 until PIOC has confirmed them, so PIOC may be down for a
while. The event format is described in PIOC's itoc/core/link.py (schema 1).
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import json
import logging
import os
from pathlib import Path
import re
import socket
import sqlite3
from threading import RLock
from time import monotonic, sleep, time
from uuid import uuid4

from core import management, remote, system, telemetry

INTERVAL = 15          # seconds between looks
FAIL_LOOKS = 2         # a service must be down this many looks in a row
GOOD_LOOKS = 4         # and up this many before it counts as working again
HELLO = 60
LOG_LINES = 6
TIMEOUT = 5
KEEP_DAYS = 30
SLOW = {"memory": 4, "server": 4}      # short peaks of memory use and a quick reboot are normal
LIMIT = 90             # percent in use that counts as short, until changed
MARGIN = 3             # and this far below it counts as enough again
SECRET = re.compile(r"(?i)((?:password|passwd|pwd|secret|token|api[_-]?key|authorization|비밀번호)[\"']?\s*[=:]\s*)(?:(?:bearer|basic)\s+)?\S+")
LOGIN = re.compile(r"(://[^/\s:@]*:)[^@\s]+@")
lock = RLock()


class LinkError(ValueError):
    """The text is shown to the administrator."""


def folder(path):
    return Path(path).parent


def load(path):
    try:
        conf = json.loads((folder(path) / "link.json").read_text(encoding="utf-8"))
        return {"port": int(conf["port"]), "key": str(conf["key"]), "urgent": list(conf["urgent"]), "exclude": list(conf["exclude"]),
                "disk": conf.get("disk", LIMIT), "memory": conf.get("memory", LIMIT), "skip": list(conf.get("skip", [])),
                "servers": {str(i): {"at": str(v["at"]), "urgent": bool(v["urgent"])} for i, v in conf.get("servers", {}).items()}}
    except FileNotFoundError:
        return None


def save(path, conf):
    target = folder(path) / "link.json"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = target.with_name("link.json.new")
    temp.unlink(missing_ok=True)
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        json.dump(conf, stream)
    os.replace(temp, target)


def connect_db(path):
    target = folder(path) / "link.sqlite3"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(target, timeout=3)
    os.chmod(target, 0o600)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS items(server TEXT NOT NULL, unit TEXT NOT NULL, host TEXT NOT NULL, state TEXT NOT NULL,
            since TEXT NOT NULL, PRIMARY KEY(server, unit));      -- server: id in PTAC, empty for this PC
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, unit TEXT NOT NULL,
            state TEXT NOT NULL, at TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
            ticket INTEGER, sent TEXT);
        CREATE TABLE IF NOT EXISTS facts(name TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    # Databases from before other servers could be watched
    if "host" not in {row[1] for row in db.execute("PRAGMA table_info(events)")} or db.execute("SELECT 1 FROM sqlite_master WHERE name='units'").fetchone():
        with lock, db:
            db.execute("BEGIN IMMEDIATE")
            if "host" not in {row[1] for row in db.execute("PRAGMA table_info(events)")}:
                db.execute("ALTER TABLE events ADD COLUMN host TEXT NOT NULL DEFAULT ''")
                db.execute("UPDATE events SET host=?", (host(),))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='units'").fetchone():
                db.execute("INSERT OR IGNORE INTO items SELECT '', unit, ?, state, since FROM units", (host(),))
                db.execute("DROP TABLE units")
    return db


def now_text():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fact(db, name, value=None):
    if value is not None:
        db.execute("INSERT OR REPLACE INTO facts VALUES(?,?)", (name, value))
        return value
    row = db.execute("SELECT value FROM facts WHERE name=?", (name,)).fetchone()
    return row[0] if row else ""


# -- talking to PIOC --------------------------------------------------------
def sign(key, stamp, body, way):
    return hmac.new(key.encode(), f"{way}\n{stamp}\n".encode() + body, hashlib.sha256).hexdigest()


def post(conf, message):
    """Send one message; returns (status, reply). Only answers signed with our key count."""
    body = json.dumps(message, ensure_ascii=False).encode()
    stamp = str(int(time()))
    link = http.client.HTTPConnection("127.0.0.1", conf["port"], timeout=TIMEOUT)
    try:
        link.request("POST", "/link/v1/events", body, {"Content-Type": "application/json", "X-Link-Time": stamp,
                                                       "X-Link-Sign": sign(conf["key"], stamp, body, "to-pioc")})
        response = link.getresponse()
        raw = response.read(65536)
        seal = response.getheader("X-Link-Sign") or ""
    except (OSError, http.client.HTTPException) as exc:
        raise LinkError("PIOC에 연결하지 못했습니다. PIOC가 켜져 있는지 확인하세요.") from exc
    finally:
        link.close()
    if response.status == 401:
        raise LinkError("연결 키가 맞지 않습니다. PIOC에서 새 키를 만들어 다시 연결하세요.")
    if not hmac.compare_digest(sign(conf["key"], stamp, raw, "from-pioc").encode(), seal.encode()):
        raise LinkError("이 포트의 응답을 PIOC로 확인하지 못했습니다. 포트 번호를 확인하세요.")
    try:
        return response.status, json.loads(raw)
    except ValueError as exc:
        raise LinkError("PIOC의 응답을 읽지 못했습니다.") from exc


def hello(conf):
    status, _ = post(conf, {"schema": 1, "source": "PLAC", "kind": "hello", "host": host()})
    if status != 200:
        raise LinkError("PIOC가 연결을 받지 않았습니다. 두 제품을 최신판으로 맞추세요.")


def host():
    return (re.sub(r"[^\w.-]", "-", socket.gethostname()) or "localhost")[:64]


# -- settings ---------------------------------------------------------------
def unit_list(text):
    names = []
    for word in re.split(r"[\s,]+", text.strip()):
        if not word:
            continue
        word = word if word.endswith(".service") else word + ".service"
        if not re.fullmatch(system.SERVICE_UNIT, word) or len(word) > 100:
            raise LinkError(f"서비스 이름을 확인하세요: {word[:60]}")
        if word not in names:
            names.append(word)
    if len(names) > 50:
        raise LinkError("서비스는 50개까지 적을 수 있습니다.")
    return names


def limit(text):
    text = text.strip()
    if not text:
        return None
    if not re.fullmatch(r"[0-9]{2}", text) or int(text) < 50:
        raise LinkError("기준은 50~99 사이의 숫자입니다. 감시하지 않으려면 비워 두세요.")
    return int(text)


def path_list(text):
    paths = []
    for line in filter(None, map(str.strip, text.splitlines())):
        line = line.rstrip("/") or "/"
        if not line.startswith("/") or not line.isprintable() or len(line) > 90:
            raise LinkError(f"디스크 경로를 확인하세요: {line[:60]}")
        if line not in paths:
            paths.append(line)
    if len(paths) > 50:
        raise LinkError("디스크는 50개까지 적을 수 있습니다.")
    return paths


def connect(path, port, key, urgent="", exclude=""):
    """Check the key with PIOC first. Services that are already broken are not
    reported; a disk or memory that is already short is, because it gets worse."""
    if not re.fullmatch(r"\d{4,5}", port.strip()) or not 1024 <= int(port) <= 65535:
        raise LinkError("PIOC 포트는 1024~65535 사이의 숫자입니다.")
    if not re.fullmatch(r"[0-9a-f]{64}", key.strip()):
        raise LinkError("PIOC 설정의 ‘연결’에서 만든 키를 그대로 붙여 넣으세요.")
    conf = {"port": int(port), "key": key.strip(), "urgent": unit_list(urgent), "exclude": unit_list(exclude),
            "disk": LIMIT, "memory": LIMIT, "skip": [], "servers": {}}
    bad = failing()
    if bad is None:
        raise LinkError("서비스 상태를 읽지 못해 감시를 시작할 수 없습니다.")
    hello(conf)
    with lock, closing(connect_db(path)) as db, db:
        baseline(db, "", host(), bad)
        fact(db, "ok", now_text())
        fact(db, "error", " ")
        save(path, conf)
    return conf


def baseline(db, server, name, bad):
    """What was broken before the watch began is not news."""
    db.executemany("INSERT OR IGNORE INTO items VALUES(?,?,?,'before',?)", [(server, u, name, now_text()) for u in sorted(bad)])


def choose(path, wanted):
    """Watch these servers: {id: urgent}. A new one is tried first; returns
    the ones that did not answer as {name: reason}, which stay off."""
    if not load(path):
        raise LinkError("먼저 PIOC를 연결하세요.")
    try:
        book = remote.book()
    except remote.ListError as exc:
        raise LinkError(str(exc)) from exc
    if len(wanted) > remote.LIMIT:
        raise LinkError(f"서버는 {remote.LIMIT}대까지 감시할 수 있습니다.")
    if not wanted.keys() <= book.keys():
        raise LinkError("PTAC의 서버 목록이 바뀌었습니다. 다시 고르세요.")
    old = load(path)["servers"]
    kept = {i for i in wanted if i in old and old[i]["at"] == book[i].address}
    fresh, refused, bad = [i for i in wanted if i not in kept], {}, {}
    mine = own_machine()
    with ThreadPoolExecutor(8) as pool:
        for i, (look, trouble) in zip(fresh, pool.map(lambda i: glance(path, book[i]), fresh)):
            if trouble:
                refused[book[i].name] = trouble.reason
            elif mine and look.machine == mine:
                refused[book[i].name] = "이 PC입니다. 이 PC는 이미 감시하고 있습니다."
            else:
                bad[i] = failed_units(look.units) if look.units else set()
    names = titles(book)
    with lock, closing(connect_db(path)) as db, db:
        conf = load(path)
        if not conf:
            raise LinkError("먼저 PIOC를 연결하세요.")
        for i, units in bad.items():
            baseline(db, i, names[i], units)
            fact(db, f"server:{i}", "{}")
        conf["servers"] = {i: {"at": book[i].address, "urgent": bool(wanted[i])} for i in wanted if i in kept or i in bad}
        save(path, conf)
    return refused


def change(path, urgent, exclude, disk=None, memory=None, skip=None):
    """None leaves a setting as it is; an empty limit turns that watch off."""
    with lock:
        conf = load(path)
        if not conf:
            raise LinkError("먼저 PIOC를 연결하세요.")
        conf.update(urgent=unit_list(urgent), exclude=unit_list(exclude))
        for name, text, read in (("disk", disk, limit), ("memory", memory, limit), ("skip", skip, path_list)):
            if text is not None:
                conf[name] = read(text)
        save(path, conf)
    return conf


def disconnect(path):
    with lock:
        (folder(path) / "link.json").unlink(missing_ok=True)
        with closing(connect_db(path)) as db, db:
            for table in ("items", "facts"):
                db.execute(f"DELETE FROM {table}")
            db.execute("DELETE FROM events WHERE status='waiting'")


def overview(path):
    """Everything the page shows. The key never leaves the file."""
    try:
        conf = load(path)
    except (OSError, ValueError, KeyError, TypeError):
        return {"linked": False, "error": "연결 설정 파일을 읽을 수 없습니다. 다시 연결하세요.", "events": [], "units": [], "resources": [], "servers": [], "book": "", "waiting": 0}
    with closing(connect_db(path)) as db:
        ok, error, looked = (fact(db, name) for name in ("ok", "error", "looked"))
        fresh = bool(ok) and (datetime.now(timezone.utc) - datetime.fromisoformat(ok)).total_seconds() < 3 * HELLO
        items = db.execute("SELECT server, unit, host, state, since FROM items ORDER BY since DESC").fetchall()
        short = {(server, unit) for server, unit, *_ in items if kind(unit) != "service"}
        seen = {name[7:]: json.loads(value) for name, value in db.execute("SELECT name, value FROM facts WHERE name LIKE 'server:%'")}
        servers, problem = roster(conf, seen, short) if conf else ([], "")
        usage = [("", host(), measure()[0])] if conf else []
        usage += [(row["id"], row["title"], seen.get(row["id"], {}).get("usage", {})) for row in servers if row["watched"] and row["state"] == "recovered"]
        return {
            "servers": servers, "book": problem,
            "resources": [(name, label(t), r, bound(conf, t), "released" if bound(conf, t) is None else "failed" if (server, t) in short else "recovered")
                          for server, name, rows in usage for t, r in rows.items()],
            "disk": conf["disk"] or "" if conf else "", "memory": conf["memory"] or "" if conf else "",
            "skip": "\n".join(conf["skip"]) if conf else "",
            "linked": conf is not None, "port": conf["port"] if conf else 8800,
            "urgent": "\n".join(conf["urgent"]) if conf else "", "exclude": "\n".join(conf["exclude"]) if conf else "",
            "online": conf is not None and fresh and not error.strip(), "ok": ok, "error": error.strip(), "looked": looked.strip(),
            "waiting": db.execute("SELECT count(*) FROM events WHERE status='waiting'").fetchone()[0],
            "units": [(server, name, unit, state, since) for server, unit, name, state, since in items if kind(unit) == "service"],
            "events": db.execute("SELECT at, host, unit, state, status, ticket FROM events ORDER BY seq DESC LIMIT 20").fetchall()}


def titles(book):
    """Name of each server in tickets. PTAC allows the same name twice."""
    count = Counter([host(), *(s.name for s in book.values())])
    return {i: (s.name if count[s.name] == 1 else f"{s.name} ({s.host}:{s.port})")[:64] for i, s in book.items()}


def roster(conf, seen, short):
    """Servers registered in PTAC with what is known about each, for the page."""
    try:
        book, problem = remote.book(), ""
    except remote.ListError as exc:
        return [], str(exc)
    names, rows = titles(book), []
    for i, server in sorted(book.items(), key=lambda pair: pair[1].name.lower()):
        chosen = conf["servers"].get(i)
        watched, now = bool(chosen and chosen["at"] == server.address), seen.get(i, {})
        state = "released" if not watched else "failed" if (i, "server") in short else "waiting" if not now.get("at") else \
            "unknown" if now["problem"] else "recovered"
        rows.append({"id": i, "title": names[i], "address": server.address, "watched": watched, "urgent": bool(chosen and chosen["urgent"]),
                     "state": state, "note": now.get("problem") or now.get("blind", "") if watched else ""})
    return rows, problem


# -- looking at services ----------------------------------------------------
def failing():
    """Names of failed services, or None when systemd could not be asked."""
    units, = system.services()
    if units.state != "ok":      # an empty list is not a healthy host either
        return None
    return failed_units(units.rows)


def failed_units(rows):
    return {row[0] for row in rows if len(row) > 3 and (row[2] == "failed" or row[3] == "auto-restart")
            and re.fullmatch(system.SERVICE_UNIT, row[0]) and len(row[0]) <= 100}


# -- looking at disks and memory ---------------------------------------------
def kind(target):
    """"server" is the server as a whole: it cannot be reached."""
    return "server" if target == "server" else "resource" if target == "memory" or target.startswith("disk:/") else "service"


def is_resource(target):
    return kind(target) == "resource"


def label(target):
    return "서버 접속" if target == "server" else "메모리" if target == "memory" else f"디스크 {target[5:]}" if is_resource(target) else target


def bound(conf, target):
    """The limit for this disk or for memory; None when it is not watched."""
    if target == "memory":
        return conf["memory"]
    return None if target[5:] in conf["skip"] else conf["disk"]


def drives():
    """One mount point for each writable local disk. Network shares are left out
    because asking a dead one never returns, removable media because full is fine."""
    with open("/proc/self/mounts", encoding="utf-8", errors="replace") as stream:
        return pick_drives(stream)


def pick_drives(lines):
    found = {}
    for line in lines:
        source, point, kind, options = line.split()[:4]
        if not (source.startswith("/dev/") or kind == "zfs") or "ro" in options.split(","):
            continue
        point = system.mount_path(point)
        if point.startswith(("/media/", "/run/media/")) or not point.isprintable() or len(point) > 90:
            continue
        if source not in found or len(point) < len(found[source]):      # bind mounts show the same disk again
            found[source] = point
    return sorted(found.values())


def gib(size):
    return f"{size / 2 ** 30:.1f} GiB" if size >= 2 ** 30 else f"{size / 2 ** 20:.0f} MiB"


def disk_reading(point):
    """(percent, text) like df. A disk is also full when it can hold no more files."""
    return space_reading(os.statvfs(point))


def space_reading(fs):
    used, files = fs.f_blocks - fs.f_bfree, fs.f_files - fs.f_ffree
    space = 100 * used / max(used + fs.f_bavail, 1)
    count = 100 * files / max(files + fs.f_favail, 1) if fs.f_files else 0
    text = f"사용 {space:.1f}% · 남은 공간 {gib(fs.f_bavail * fs.f_frsize)}"
    return max(space, count), f"{text} · 파일 개수 한도의 {count:.1f}% 사용" if count > max(space, 50) else text


def memory_reading():
    return use_reading(system.memory_usage(), telemetry.swap())


def use_reading(now, swap):
    text = f"사용 {now['percent']:.1f}% · 남은 메모리 {gib((now['total'] - now['used']) * 1024)}"
    return now["percent"], text + (f" · 스왑 {100 * swap['used'] / swap['total']:.0f}% 사용" if swap["total"] else "")


def reading(how, *args):
    try:
        return how(*args)
    except (OSError, ValueError, KeyError, IndexError):
        return None


def measure():
    """({target: (percent, text) or None when unreadable}, whether the disk list was readable)"""
    points = reading(drives)
    return {"memory": reading(memory_reading), **{f"disk:{p}": reading(disk_reading, p) for p in points or ()}}, points is not None


def measure_far(look):
    """The same for what another server answered."""
    def memory():
        m = look.memory or {}
        if m["MemTotal"] <= 0:
            raise ValueError("MemTotal")
        used = m["MemTotal"] - m["MemAvailable"]
        return use_reading({"used": used, "total": m["MemTotal"], "percent": round(100 * used / m["MemTotal"], 1)},
                           {"total": m["SwapTotal"], "used": m["SwapTotal"] - m["SwapFree"]})
    points = reading(pick_drives, look.mounts) if look.mounts else None
    return {"memory": reading(memory), **{f"disk:{p}": reading(lambda: space_reading(look.space[p])) for p in points or ()}}, points is not None


def own_machine():
    try:
        return Path("/etc/machine-id").read_text().strip()
    except OSError:
        return ""


def sockets(path):
    return folder(path) / "ssh"


def glance(path, server):
    """(look, None) or (None, why there is none)"""
    try:
        return remote.look(server, sockets(path)), None
    except remote.Unseen as exc:
        return None, exc


def big_processes():
    """Names of the programs that hold the most memory. Command lines may carry secrets and are not read."""
    found = []
    for file in Path("/proc").glob("[0-9]*/status"):
        try:
            fields = dict(line.split(":", 1) for line in file.read_text(errors="replace").splitlines() if ":" in line)
            kib = int(fields["RssAnon"].split()[0])
        except (OSError, KeyError, ValueError, IndexError):
            continue      # it ended, or is a kernel thread
        found.append((fields["Name"].strip(), kib))
    return biggest(found)


def biggest(programs):
    size, count = Counter(), Counter()
    for name, kib in programs:
        size[name] += kib
        count[name] += 1
    return [clean(f"{name} {gib(kib * 1024)}" + (f" ({count[name]}개)" if count[name] > 1 else "")) for name, kib in size.most_common(5)]


def clean(line):
    line = re.sub(r"[\x00-\x1f\x7f]", " ", line)
    return LOGIN.sub(r"\1***@", SECRET.sub(r"\1***", line))[:300]


def tell(target, state, reading):
    """(detail, extra lines) for one event on this PC."""
    if is_resource(target):
        return reading[1] if reading else "", big_processes() if (target, state) == ("memory", "failed") else []
    return evidence(target) if state == "failed" else ("", [])


def tell_far(path, server, target, state, reading):
    if state != "failed" or target == "server" or is_resource(target) and target != "memory":
        return reading[1] if reading else "", []
    try:
        if target == "memory":
            return reading[1] if reading else "", biggest(remote.programs(server, sockets(path)))
        status, logs = remote.evidence(server, target, sockets(path), LOG_LINES)
    except remote.Unseen:
        return "원인을 조회하지 못했습니다." if kind(target) == "service" else reading[1], []
    return clean(verdict(status)), [clean(line) for line in logs[-LOG_LINES:]]


def verdict(status):
    # Every reported unit has failed; only the reason is news.
    return management.failure_summary(status).partition(" · ")[2] or "systemd가 원인을 남기지 않았습니다."


def evidence(unit):
    """systemd's verdict and the last log lines, with anything like a password hidden."""
    try:
        detail = verdict(management.service_status(unit))
    except system.ReadError:
        detail = "원인을 조회하지 못했습니다."
    result, = system.journal(unit, since_epoch=int(time()) - 600)
    logs = [clean(row[0]) for row in result.rows[-LOG_LINES:]] if result.state == "ok" else []
    return clean(detail), logs


class Tracker:
    """Counts looks at one server and turns lasting changes into events."""

    def __init__(self, path, server=""):
        self.path, self.server = path, server
        self.bad, self.good, self.gone = Counter(), Counter(), Counter()

    def judge(self, conf, name, failed, usage, listed, tell, reached=None):
        """failed: broken services or None when unknown. usage, listed: from measure().
        reached: True, False or None when unknown; this PC is always None."""
        with closing(connect_db(self.path)) as db:
            known = dict(db.execute("SELECT unit, state FROM items WHERE server=?", (self.server,)))
        off = {u for u in known.keys() | usage.keys() if (bound(conf, u) is None if is_resource(u) else u in conf["exclude"])}
        bad = (failed or set()) - set(conf["exclude"])
        good = {u for u in known if kind(u) == "service"} - bad if failed is not None else set()
        bad |= {u for u, r in usage.items() if u not in off and r and r[0] >= bound(conf, u)}
        good |= {u for u, r in usage.items() if u not in off and r and r[0] < bound(conf, u) - MARGIN}
        gone = {u for u in known if listed and u.startswith("disk:/") and u not in usage}
        if reached is not None:
            (good if reached else bad).add("server")

        def unread(u):      # unknown is neither failed nor working: its count waits
            if u == "server":
                return reached is None
            return failed is None if not is_resource(u) else usage[u] is None if u in usage else not listed

        def tally(count, now):
            return Counter({u: count[u] + (u in now) for u in now | {u for u in count if unread(u)}})
        self.bad = tally(self.bad, bad - known.keys())
        self.good = tally(self.good, (good & known.keys()) - off)
        self.gone = tally(self.gone, gone - off)
        found = [(u, "failed") for u, n in self.bad.items() if u not in known and n >= SLOW.get(u, FAIL_LOOKS)]
        found += [(u, "recovered") for u, n in self.good.items() if u in known and n >= GOOD_LOOKS]
        found += [(u, "released") for u, n in self.gone.items() if u in known and n >= GOOD_LOOKS]      # unmounted
        found += [(u, "released") for u in known.keys() & off]
        news = [(u, state, *tell(u, state, usage.get(u))) for u, state in sorted(found)]
        with lock, closing(connect_db(self.path)) as db, db:
            now = load(self.path)
            if now and (not self.server or self.server in now["servers"]):      # not switched off meanwhile
                record(db, conf, self.server, name, news)


def record(db, conf, server, name, news):
    for unit, state, detail, logs in news:
        at = now_text()
        if state == "failed":
            db.execute("INSERT OR REPLACE INTO items VALUES(?,?,?,'failed',?)", (server, unit, name, at))
        else:
            # Also for one broken since before this link: a ticket from an
            # earlier link may still wait for it. PIOC ignores the rest.
            # The ticket is under the name the server had then.
            name = db.execute("SELECT host FROM items WHERE server=? AND unit=?", (server, unit)).fetchone()[0]
            db.execute("DELETE FROM items WHERE server=? AND unit=?", (server, unit))
        urgent = conf["servers"].get(server, {}).get("urgent", False) if unit == "server" else unit in conf["urgent"]
        event = {"schema": 1, "source": "PLAC", "id": uuid4().hex, "kind": kind(unit), "host": name, "target": unit,
                 "state": state, "urgent": urgent, "at": at, "detail": detail[:300], "logs": logs}
        db.execute("INSERT INTO events(id, host, unit, state, at, body) VALUES(?,?,?,?,?,?)",
                   (event["id"], name, unit, state, at, json.dumps(event, ensure_ascii=False)))


class Fleet:
    """The other servers. They have a thread of their own: one that does not
    answer must not hold up the looks at this PC."""

    def __init__(self, path):
        self.path, self.trackers = path, {}

    def step(self):
        try:
            conf = load(self.path)
        except (OSError, ValueError, KeyError, TypeError):
            return
        if not conf:
            self.trackers = {}
            return
        try:
            book = remote.book()
        except remote.ListError:      # the page says so; nothing is known about the servers
            return
        # Registered under this id with another address: not the server that was picked.
        there = {i: book[i] for i, v in conf["servers"].items() if i in book and book[i].address == v["at"]}
        if there.keys() != conf["servers"].keys():
            with lock:
                conf = load(self.path)
                if not conf:
                    return
                conf["servers"] = {i: v for i, v in conf["servers"].items() if i in there}
                save(self.path, conf)
        self.release(conf)
        self.trackers = {i: self.trackers.get(i) or Tracker(self.path, i) for i in there}
        if not there:
            return
        with ThreadPoolExecutor(8) as pool:
            seen = dict(zip(there, pool.map(lambda i: glance(self.path, there[i]), there)))
        names = titles(book)
        lost = {i for i, (_, trouble) in seen.items() if trouble}
        for i, server in there.items():
            look, trouble = seen[i]
            if trouble and server.jump and server.jump.id in lost:
                trouble = remote.Unseen(f"경유 서버 {names[server.jump.id]}에 접속할 수 없습니다.", True)
            self.judge(conf, names[i], server, look, trouble)

    def judge(self, conf, name, server, look, trouble):
        failed = failed_units(look.units) if look and look.units else None
        usage, listed = measure_far(look) if look else ({}, False)

        def tell(target, state, reading):
            if target == "server":
                return (trouble.reason if trouble else ""), []
            return tell_far(self.path, server, target, state, reading)
        self.trackers[server.id].judge(conf, name, failed, usage, listed, tell, None if trouble and trouble.ours else not trouble)
        blind = [] if trouble else blind_spots(conf, failed, usage, listed)
        with lock, closing(connect_db(self.path)) as db, db:
            if server.id in (load(self.path) or {"servers": ()})["servers"]:
                fact(db, f"server:{server.id}", json.dumps({"at": now_text(), "problem": trouble.reason if trouble else "",
                                                            "blind": " ".join(blind), "usage": usage}, ensure_ascii=False))

    def release(self, conf):
        """Servers no longer picked, or gone from PTAC."""
        with lock, closing(connect_db(self.path)) as db, db:
            for server, unit, name in db.execute("SELECT server, unit, host FROM items WHERE server!=''").fetchall():
                if server not in conf["servers"]:
                    record(db, conf, server, name, [(unit, "released", "", [])])
            for (name,) in db.execute("SELECT name FROM facts WHERE name LIKE 'server:%'").fetchall():
                if name[7:] not in conf["servers"]:
                    db.execute("DELETE FROM facts WHERE name=?", (name,))


def blind_spots(conf, failed, usage, listed):
    return [f"{what} 읽지 못했습니다." for what, missing in (
        ("서비스 상태를", failed is None), ("메모리 사용량을", usage["memory"] is None),
        ("디스크 사용량을", not listed or any(r is None and bound(conf, u) for u, r in usage.items() if u != "memory"))) if missing]


class Watcher:
    """This PC, and everything that is sent."""

    def __init__(self, path):
        self.path = path
        self.tracker = Tracker(path)
        self.greeted = 0.0

    def step(self):
        try:
            conf = load(self.path)
        except (OSError, ValueError, KeyError, TypeError):
            return
        if conf:
            self.look(conf)
            self.send(conf)

    def look(self, conf):
        failed, (usage, listed) = failing(), measure()
        self.tracker.judge(conf, host(), failed, usage, listed, tell)
        with lock, closing(connect_db(self.path)) as db, db:
            if load(self.path) is None:      # disconnected meanwhile
                return
            fact(db, "looked", " ".join(blind_spots(conf, failed, usage, listed)) or " ")
            db.execute("DELETE FROM events WHERE status!='waiting' AND julianday(at) < julianday('now', ?)", (f"-{KEEP_DAYS} days",))

    def send(self, conf):
        """Oldest first. Stops at the first problem so the order is kept."""
        with closing(connect_db(self.path)) as db:
            rows = db.execute("SELECT seq, body FROM events WHERE status='waiting' ORDER BY seq LIMIT 50").fetchall()
            if not rows and time() - self.greeted < HELLO and not fact(db, "error").strip():
                return
            try:
                for seq, body in rows:
                    status, reply = post(conf, json.loads(body))
                    if status not in (200, 400):
                        raise LinkError(f"PIOC가 처리하지 못했습니다(응답 {status}). 잠시 뒤 다시 보냅니다.")
                    # Log lines are kept here only until PIOC has them.
                    with db:
                        db.execute("UPDATE events SET status=?, ticket=?, sent=?, body='{}' WHERE seq=?",
                                   ("sent" if status == 200 else "refused", reply.get("ticket"), now_text(), seq))
                if not rows:
                    hello(conf)
                self.greeted = time()
                with db:
                    fact(db, "ok", now_text())
                    fact(db, "error", " ")
            except LinkError as exc:
                with db:
                    fact(db, "error", str(exc))


def monitor(path, watcher=None):
    watcher = watcher or Watcher(path)
    while True:
        began = monotonic()
        try:
            watcher.step()
        except Exception:      # keep watching; the next look retries
            logging.exception("PIOC link: this look failed")
        sleep(max(1, INTERVAL - (monotonic() - began)) if isinstance(watcher, Fleet) else INTERVAL)


def monitor_servers(path):
    monitor(path, Fleet(path))
