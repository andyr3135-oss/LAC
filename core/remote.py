"""Read the state of other servers over SSH, for the PIOC link.

PTAC on the same PC keeps the list: servers.json next to its known_hosts.
Only fixed, read-only scripts are sent, without sudo. Host keys are checked
against the ones the user confirmed in PTAC, and nothing is ever added there.
"""
import hashlib
import ipaddress
import json
import os
import re
import shlex
import stat
from dataclasses import dataclass
from pathlib import Path

from core import management, system

CONNECT = 6           # seconds to wait for the connection
WAIT = 20             # and for a whole answer
KEEP = 60             # one login is shared by the looks that follow within this time
LIMIT = 50
HOSTNAME = re.compile(r"(?=.{1,253}\Z)(?!-)[A-Za-z0-9-]{1,63}(\.(?!-)[A-Za-z0-9-]{1,63})*")
USER = re.compile(r"[a-z_][a-z0-9_.-]{0,31}")
MARK = "#plac:"

LOOK = r"""
LC_ALL=C; export LC_ALL
echo '#plac:id'; cat /etc/machine-id
echo '#plac:units'; systemctl list-units --type=service --all --no-pager --no-legend --plain --full
echo '#plac:mem'; cat /proc/meminfo
echo '#plac:mounts'; cat /proc/mounts
echo '#plac:space'
while read -r source point kind options rest; do
  case $kind in squashfs|iso9660) continue;; zfs) ;; *) case $source in /dev/*) ;; *) continue;; esac;; esac
  path=$(printf '%b' "$(printf '%s' "$point" | sed 's/\\/\\0/g')")
  numbers=$(stat -f -c '%b %f %a %S %c %d' -- "$path") && echo "$point $numbers"
done < /proc/mounts
echo '#plac:end'
"""
PROGRAMS = "grep -E '^(Name|RssAnon):' /proc/[0-9]*/status\nexit 0\n"


class ListError(ValueError):
    """PTAC's list cannot be used; the text is shown to the administrator."""


class Unseen(Exception):
    """No look at the server was possible. `ours` when the reason is on this PC,
    so that it says nothing about the server."""

    def __init__(self, reason, ours=False):
        super().__init__(reason)
        self.reason, self.ours = reason, ours


@dataclass(frozen=True)
class Server:
    id: str
    name: str
    host: str
    port: int
    user: str
    key: str
    alias: str
    jump: "Server | None"
    known_hosts: str

    @property
    def address(self):
        own = f"{self.user}@{self.host}:{self.port}"
        return f"{own} · 경유 {self.jump.address}" if self.jump else own


@dataclass(frozen=True)
class Look:
    machine: str
    units: "list | None"
    memory: "dict | None"
    mounts: "list | None"
    space: dict


# -- PTAC's list -------------------------------------------------------------
def folder():
    return Path(os.environ.get("TAC_DATA_DIR") or Path.home() / ".local/state/tac")


def _host(value):
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        if not HOSTNAME.fullmatch(value):
            raise ValueError("host") from None
        return value


def _server(row, known_hosts, jump=None):
    key, alias, port = row["key"] or "", row["alias"] or "", row["port"]
    if type(row["id"]) is not int or type(port) is not int or not 1 <= port <= 65535 or not USER.fullmatch(row["user"]) \
            or not re.fullmatch(r"[A-Za-z0-9._-]*", alias) or key and not key.startswith("/") or not (key + row["name"]).isprintable():
        raise ValueError("row")
    return Server(str(row["id"]), row["name"][:40], _host(row["host"]), port, row["user"], key, alias, jump, known_hosts)


def book():
    """{id: Server} as registered in PTAC."""
    path = folder() / "servers.json"
    try:
        with path.open(encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise ListError("PTAC 서버 목록 파일의 소유자나 권한이 달라 쓰지 않았습니다. PTAC를 다시 켜세요.")
            data = json.load(stream)
        if data["schema"] != 1:
            raise ValueError("schema")
        rows = {row["id"]: row for row in data["servers"]}
        known = str(path.parent / "known_hosts")
        return {str(i): _server(row, known, _server(rows[row["jump"]], known) if row["jump"] is not None else None) for i, row in rows.items()}
    except FileNotFoundError:
        raise ListError("PTAC의 서버 목록이 없습니다. PTAC를 최신판으로 한 번 켜세요.") from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise exc if isinstance(exc, ListError) else ListError("PTAC의 서버 목록을 읽지 못했습니다. PTAC를 다시 켜세요.") from None


# -- one command -------------------------------------------------------------
def _options(server):
    out = ["-F", "/dev/null", "-o", "BatchMode=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "IdentityAgent=none",
           "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "GlobalKnownHostsFile=/dev/null",
           "-o", f"UserKnownHostsFile={server.known_hosts}",
           "-o", f"ConnectTimeout={CONNECT}", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2"]
    if server.key:
        out += ["-o", "IdentitiesOnly=yes", "-i", server.key]
    if server.jump:
        hop = server.jump
        # -J would not pass these options on. ssh gives the line to /bin/sh after expanding %.
        line = shlex.join(["ssh", *_options(hop), "-p", str(hop.port), "-l", hop.user,
                           "-W", f"[{server.host}]:{server.port}" if ":" in server.host else f"{server.host}:{server.port}", "--", hop.host])
        out += ["-o", f"HostKeyAlias={server.alias}", "-o", "ProxyCommand=" + line.replace("%", "%%")]
    return out


def argv(server, sockets):
    """The script itself goes in through standard input."""
    name = hashlib.sha256(f"{server.address}|{server.key}|{server.jump and server.jump.key}".encode()).hexdigest()[:16]
    shared = Path(sockets) / name
    share = ["-o", "ControlMaster=auto", "-o", f"ControlPath={str(shared).replace('%', '%%')}", "-o", f"ControlPersist={KEEP}"]
    return ["ssh", *_options(server), *(share if len(str(shared)) <= 80 else []),      # a socket path has a short limit
            "-p", str(server.port), "-l", server.user, "--", server.host, "sh -s"]


def why(error):
    """(reason, whether it is on this PC) for a failed ssh call."""
    text = error.diagnostic
    if error.state == "timeout":
        return "제한 시간 안에 응답이 없습니다.", False
    if error.state in ("missing", "limit"):
        return "ssh 명령을 찾을 수 없습니다." if error.state == "missing" else "응답이 너무 큽니다.", True
    for pattern, reason, ours in (
            ("Network is unreachable|Temporary failure in name resolution", "이 PC의 네트워크가 끊겨 있습니다.", True),
            ("HOST IDENTIFICATION HAS CHANGED|has changed", "호스트 키가 PTAC에 등록된 것과 다릅니다. 서버를 다시 설치한 것이 아니라면 접속하지 마세요.", False),
            ("Host key verification failed|host key is known", "호스트 키가 등록되지 않았습니다. PTAC에서 지문을 확인하고 등록하세요.", False),
            ("Load key|Identity file|UNPROTECTED PRIVATE KEY", "이 PC의 SSH 키 파일을 읽지 못했습니다.", True),
            ("Permission denied|Too many authentication", "인증에 실패했습니다. 키 로그인만 쓸 수 있습니다.", False),
            ("Connection refused", "SSH 포트가 연결을 거부합니다.", False),
            ("timed out|not responding", "제한 시간 안에 응답이 없습니다.", False),
            ("Could not resolve|Name or service not known", "서버 이름을 주소로 바꾸지 못했습니다.", False),
            ("No route to host", "서버까지 가는 경로가 없습니다.", False)):
        if re.search(pattern, text):
            return reason, ours
    return "접속이 끊겼습니다.", False


def run(server, script, sockets):
    Path(sockets).mkdir(mode=0o700, parents=True, exist_ok=True)
    read, write = os.pipe()
    try:
        with os.fdopen(write, "w") as stream:
            stream.write(script)      # far below what a pipe holds
        return system.run(*argv(server, sockets), timeout=WAIT, stdin=read)
    except system.ReadError as exc:
        raise Unseen(*why(exc)) from None
    finally:
        os.close(read)


# -- what comes back -----------------------------------------------------------
def look(server, sockets):
    parts, name = {}, None
    for line in run(server, "exec 2>/dev/null\n" + LOOK, sockets).splitlines():
        if line.startswith(MARK):
            name = line[len(MARK):]
            parts[name] = []
        elif name:
            parts[name].append(line)
    if "end" not in parts:
        raise Unseen("서버가 조회 명령을 실행하지 못했습니다. Linux 셸이 필요합니다.")
    units = [line.split(maxsplit=4) for line in parts["units"] if line.strip()]
    try:
        memory = {k: int(v.split()[0]) for k, _, v in (line.partition(":") for line in parts["mem"]) if v.strip()}
    except ValueError:
        memory = None
    space = {}
    for line in parts["space"]:
        point, *numbers = line.split()
        if len(numbers) == 6 and all(re.fullmatch(r"\d{1,20}", n) for n in numbers):
            blocks, free, available, size, files, left = map(int, numbers)
            space[system.mount_path(point)] = os.statvfs_result((size, size, blocks, free, available, files, left, left, 0, 255))
    return Look("".join(parts["id"]).strip(), units or None, memory or None, parts["mounts"] or None, space)


def evidence(server, unit, sockets, lines):
    """(status, log lines) like the readers for this PC."""
    name = shlex.quote(unit)
    out = run(server, f"""exec 2>/dev/null
LC_ALL=C; export LC_ALL
systemctl show --property={','.join(management.STATUS_PROPERTIES)} -- {name}
echo '{MARK}log'
journalctl --no-pager --lines={int(lines)} --output=short-iso --since=-10min --unit={name}
exit 0
""", sockets)
    status, _, logs = out.partition(MARK + "log\n")
    values = dict(line.split("=", 1) for line in status.splitlines() if "=" in line)
    return ({key: values.get(key, "") for key in management.STATUS_PROPERTIES},
            [line[:1000] for line in logs.splitlines() if not line.startswith("-- ")])


def programs(server, sockets):
    """(name, KiB) of every process."""
    out, name = [], ""
    for line in run(server, PROGRAMS, sockets).splitlines():
        _, field, value = (line.split(":", 2) + ["", ""])[:3]
        if field == "Name":
            name = value.strip()
        elif value.split()[:1] and value.split()[0].isdigit():
            out.append((name, int(value.split()[0])))
    return out
