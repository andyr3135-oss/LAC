"""Read-only Linux collectors shared by Flask and Textual."""
import json
import os
import re
import selectors
import shlex
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Thread

from core.activity import observe

MAX_BYTES = 2 * 1024 * 1024
TIMEOUT = 4
STATUS = {
    "empty": "표시할 결과가 없습니다.",
    "missing": "필요한 명령을 찾을 수 없습니다.",
    "denied": "현재 환경 또는 계정에 조회 권한이 없습니다.",
    "unavailable": "현재 환경에서 데이터 원본에 연결할 수 없습니다.",
    "timeout": "조회 시간이 초과되었습니다.",
    "limit": "출력 크기 한도를 초과했습니다.",
    "error": "조회 결과를 읽을 수 없습니다.",
}


class ReadError(Exception):
    def __init__(self, state, source, returncode=None, diagnostic=""):
        self.state = state
        self.source = source
        self.returncode = returncode
        self.diagnostic = diagnostic
        super().__init__(f"{STATUS[state]} ({source})")


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    output: str
    returncode: int


def run_result(*args, timeout=None, cwd=None, stdin=subprocess.DEVNULL, allowed_codes=(0,)):
    with observe("command", shlex.join(args)) as event:
        try:
            output, code = _run(*args, timeout=timeout, cwd=cwd, stdin=stdin, allowed_codes=allowed_codes)
        except ReadError as error:
            if event is not None:
                event["returncode"] = error.returncode
            raise
        if event is not None:
            event["returncode"] = code
    return CommandResult(args, output, code)


def run(*args, timeout=None, cwd=None, stdin=subprocess.DEVNULL, allowed_codes=(0,)):
    return run_result(*args, timeout=timeout, cwd=cwd, stdin=stdin, allowed_codes=allowed_codes).output


def _run(*args, timeout=None, cwd=None, stdin=subprocess.DEVNULL, allowed_codes=(0,)):
    """Read both pipes with a shared byte cap and a monotonic deadline."""
    source = args[0]
    try:
        process = subprocess.Popen(
            args, cwd=cwd, stdin=stdin, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env={**os.environ, "LC_ALL": "C.UTF-8"},
        )
    except FileNotFoundError as exc:
        raise ReadError("missing", source) from exc
    except PermissionError as exc:
        raise ReadError("denied", source) from exc
    except OSError as exc:
        raise ReadError("error", source) from exc

    deadline = time.monotonic() + (TIMEOUT if timeout is None else timeout)
    buffers = {"out": bytearray(), "err": bytearray()}
    total = 0
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, "out")
            selector.register(process.stderr, selectors.EVENT_READ, "err")
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ReadError("timeout", source)
                for key, _ in selector.select(remaining):
                    chunk = os.read(key.fd, min(16384, MAX_BYTES + 1 - total))
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise ReadError("limit", source)
                    buffers[key.data].extend(chunk)
        code = process.wait(timeout=max(0, deadline - time.monotonic()))
        output, stderr = (buf.decode("utf-8", "replace") for buf in buffers.values())
        error = stderr.lower()
        denied = any(term in error for term in
                     ("permission denied", "operation not permitted", "access denied",
                      "insufficient permissions"))
        if denied and (code or not output.strip()):
            raise ReadError("denied", source, code, stderr)
        if source == "journalctl" and "no journal files" in error:
            raise ReadError("unavailable", source)
        if code not in allowed_codes:
            unavailable = ("failed to connect to bus", "not been booted", "no journal files")
            state = "unavailable" if any(term in error for term in unavailable) else "error"
            raise ReadError(state, source, code, stderr)
        return output, code
    except subprocess.TimeoutExpired as exc:
        raise ReadError("timeout", source) from exc
    except OSError as exc:
        raise ReadError("error", source) from exc
    finally:
        try:
            if process.poll() is None:
                process.kill()
        except PermissionError:
            # An authenticated command may already be running as root.
            Thread(target=process.wait, daemon=True).start()
        else:
            process.wait()
        finally:
            process.stdout.close()
            process.stderr.close()


@dataclass
class Table:
    title: str
    columns: tuple
    rows: list
    state: str
    message: str = ""


def table(title, columns, collect):
    try:
        rows = collect()
    except ReadError as exc:
        return Table(title, columns, [], exc.state, str(exc))
    except PermissionError:
        return Table(title, columns, [], "denied", STATUS["denied"])
    except (OSError, ValueError, KeyError, IndexError):
        return Table(title, columns, [], "error", STATUS["error"])
    if not rows:
        return Table(title, columns, [], "empty", STATUS["empty"])
    return Table(title, columns, rows, "ok")


def memory_usage():
    with observe("source", "/proc/meminfo"), Path("/proc/meminfo").open() as stream:
        memory = {line.split(":")[0]: int(line.split()[1])
                  for line in stream if line.startswith(("MemTotal:", "MemAvailable:"))}
    total = memory["MemTotal"]
    if total <= 0:
        raise ValueError("MemTotal을 읽을 수 없습니다.")
    used = total - memory["MemAvailable"]
    return {"used": used, "total": total, "percent": round(100 * used / total, 1)}


def mount_path(text):
    """/proc/mounts writes spaces and the like as octal."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), text)


def uptime_seconds():
    with observe("source", "/proc/uptime"), Path("/proc/uptime").open() as stream:
        return int(float(stream.read(256).split()[0]))


def host_metrics():
    seconds = uptime_seconds()
    memory = memory_usage()
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    uptime = f"{days}일 {hours:02d}:{rest // 60:02d}:{rest % 60:02d}"
    with observe("source", "getloadavg()"):
        loads = tuple(f"{value:.2f}" for value in os.getloadavg())
    with observe("source", "gethostname()"):
        hostname = socket.gethostname()
    return {"hostname": hostname, "uptime": uptime, "loads": loads, **memory}


def metric_rows():
    metrics = host_metrics()
    used = metrics["used"] / 1024
    total = metrics["total"] / 1024
    return [
        ("호스트 이름", metrics["hostname"]), ("가동 시간", metrics["uptime"]),
        ("Load average · 1 / 5 / 15분", " / ".join(metrics["loads"])),
        ("메모리 사용량", f'{used:.0f} / {total:.0f} MiB ({metrics["percent"]}%)'),
    ]


def dashboard():
    summary = table("시스템 상태", ("항목", "값"), metric_rows)
    return [summary, filesystem_usage()]


def filesystem_usage():
    return table("파일시스템", ("장치", "전체", "사용", "가용", "사용률", "마운트"),
                        lambda: [line.split(maxsplit=5)
                                 for line in run("df", "-hP").splitlines()[1:]])


def storage():
    def devices():
        output = run("lsblk", "--json", "--list", "-e", "7", "-o", "NAME,TYPE,SIZE,FSTYPE,MOUNTPOINTS")
        return [(disk["name"], disk["type"], disk["size"], disk["fstype"] or "—",
                 ", ".join(filter(None, disk["mountpoints"] or [])) or "—")
                for disk in json.loads(output)["blockdevices"]]

    return [table("블록 장치", ("장치", "유형", "크기", "파일시스템", "마운트"), devices),
            filesystem_usage()]


def packages(managed):
    def installed():
        output = run("dpkg-query", "-W", "-f=${db:Status-Status}\\t${Package}\\t${Version}\\t${Architecture}\\n")
        return [parts[1:] for line in output.splitlines()
                if len(parts := line.split("\t")) == 4 and parts[0] == "installed"]

    inventory = table("설치된 패키지", ("이름", "버전", "아키텍처"), installed)
    if inventory.state != "ok":
        return [inventory]
    versions = {name: version for name, version, arch in inventory.rows}
    tools = table("운영 도구", ("이름", "설치 버전"),
                  lambda: [(name, versions.get(name, "미설치")) for name in managed])
    return [tools, inventory]


def accounts():
    return [(name, uid, gid, home, shell)
            for name, _, uid, gid, _, home, shell in
            (line.split(":", 6) for line in run("getent", "passwd").splitlines())]


def groups():
    return [(name, gid, members.split(",") if members else [])
            for name, _, gid, members in
            (line.split(":", 3) for line in run("getent", "group").splitlines())]


ACCOUNT_COLUMNS = ("계정", "UID", "기본 GID", "홈", "셸")


def account_tables(query="", selected=None):
    def account_rows():
        return [row for row in accounts() if query.casefold() in row[0].casefold()]

    if selected is None:
        return [table("계정 목록", ACCOUNT_COLUMNS, account_rows)]

    def membership():
        account = next((row for row in accounts() if row[0] == selected), None)
        if account is None:
            return []
        primary_gid = account[2]
        group_records = groups()
        primary = [(name, gid, "기본") for name, gid, _ in group_records if gid == primary_gid]
        supplementary = [(name, gid, "보조") for name, gid, members in group_records
                         if gid != primary_gid and selected in members]
        return (primary or [("이름 미확인", primary_gid, "기본")]) + supplementary

    return [
        table("계정 상세", ACCOUNT_COLUMNS, lambda: [row for row in accounts() if row[0] == selected]),
        table("그룹 소속", ("그룹", "GID", "구분"), membership),
    ]


def group_tables(query="", selected=None):
    if selected is None:
        def group_rows():
            term = query.casefold()
            return [(name, gid) for name, gid, _ in groups() if term in name.casefold() or term == gid]

        return [table("그룹 목록", ("그룹", "GID"), group_rows)]

    def detail_rows():
        return [row for row in groups() if row[0] == selected][:1]

    detail = table("그룹 상세", ("그룹", "GID"), detail_rows)
    if detail.state != "ok":
        return [detail]
    name, gid, listed_members = detail.rows[0]
    detail.rows = [(name, gid)]

    users = table("계정 목록", ACCOUNT_COLUMNS, accounts)
    if users.state not in ("ok", "empty"):
        return [detail, Table("소속 계정", ("계정", "UID"), [], users.state, users.message)]

    primary = {account: uid for account, uid, primary_gid, _, _ in users.rows if primary_gid == gid}
    uid_by_account = {account: uid for account, uid, _, _, _ in users.rows}
    supplementary = {account: uid_by_account.get(account, "—")
                     for account in listed_members if account and account not in primary}
    return [
        detail,
        table("기본 그룹 소속 계정", ("계정", "UID"), lambda: sorted(primary.items())),
        table("보조 그룹 소속 계정", ("계정", "UID"), lambda: sorted(supplementary.items())),
    ]


def interface_rows():
    interfaces = json.loads(run("ip", "-j", "address", "show"))
    return [
        (item["ifname"], item.get("operstate", "—"),
         ", ".join(f'{addr["local"]}/{addr["prefixlen"]}' for addr in item.get("addr_info", [])) or "—")
        for item in interfaces
    ]


def route_rows(family):
    routes = json.loads(run("ip", "-j", family, "route", "show"))
    return [(route.get("dst", "default"), route.get("gateway", "—"),
             route.get("dev", "—"), route.get("metric", "—")) for route in routes]


def listening_rows():
    # Fetch endpoints without asking for privileges to inspect socket owners.
    return [(parts[0], parts[1], parts[4])
            for parts in (line.split() for line in run("ss", "-H", "-lntu").splitlines())]


def network():
    return [
        table("인터페이스", ("이름", "상태", "IP / Prefix"), interface_rows),
        table("IPv4 라우트", ("목적지", "게이트웨이", "장치", "메트릭"), lambda: route_rows("-4")),
        table("IPv6 라우트", ("목적지", "게이트웨이", "장치", "메트릭"), lambda: route_rows("-6")),
        table("수신 대기 포트", ("프로토콜", "상태", "로컬 주소:포트"), listening_rows),
    ]


def socket_owners():
    rows = []
    for line in run("ss", "-H", "-lntup", "--cgroup").splitlines():
        protocol, state, _, _, address, _, *extra = line.split(maxsplit=6)
        details = extra[0] if extra else ""
        group = re.search(r"(?:^|\s)cgroup:/system\.slice/(?:[^/\s]+/)*?([\w][\w.@:-]*\.service)(?:/|\s|$)", details)
        unit = group[1] if group else "—"
        owners = re.findall(r'\("([^"]*)",pid=(\d+),fd=\d+\)', details)
        for name, pid in dict.fromkeys(owners or [("소유자 미확인", "—")]):
            rows.append((address, protocol.upper(), state, pid, name, unit))
    return rows


def processes():
    return [table("프로세스 · CPU 사용량 상위 150개", ("PID", "사용자", "상태", "CPU %", "MEM %", "이름"),
                  lambda: [line.split(maxsplit=5) for line in run(
                      "ps", "-eo", "pid=,user:20=,stat=,pcpu=,pmem=,comm=", "--sort=-pcpu"
                  ).splitlines()[:150]]),
            table("수신 포트와 서비스", ("로컬 주소:포트", "프로토콜", "상태", "PID", "프로세스", "서비스"), socket_owners)]


SERVICE_UNIT = r"[A-Za-z0-9_][A-Za-z0-9_.@:-]{0,119}\.service"


def service_boot_state(unit):
    """Read one unit's boot setting. Listing every unit file took about a second per page view."""
    if not re.fullmatch(SERVICE_UNIT, unit):
        raise ValueError("서비스 이름을 name.service 형식으로 입력하세요.")
    return run("systemctl", "show", "--property=UnitFileState", "--value", "--", unit).strip()


def services():
    return [table("systemd 서비스", ("Unit", "Load", "Active", "Sub", "설명"),
                  lambda: [line.split(maxsplit=4) for line in run(
                      "systemctl", "list-units", "--type=service", "--all", "--no-pager",
                      "--no-legend", "--plain", "--full"
                  ).splitlines() if line.strip()])]


PRIORITIES = ("emerg", "alert", "crit", "err", "warning", "notice", "info", "debug")
JOURNAL_WINDOWS = {"1h": ("1 hour ago", "최근 1시간"), "24h": ("24 hours ago", "최근 24시간"),
                   "7d": ("7 days ago", "최근 7일")}


def journal(unit="", priority="", keyword="", window="", boot="", kernel=False, since_epoch=None):
    if boot not in ("", "0", "-1"):
        raise ValueError("조회할 부팅 범위를 선택하세요.")
    if kernel and unit:
        raise ValueError("커널 로그를 조회하려면 서비스 이름을 비우세요.")
    if unit and not re.fullmatch(SERVICE_UNIT, unit):
        raise ValueError("서비스 이름을 name.service 형식으로 입력하세요.")
    if priority and priority not in PRIORITIES:
        raise ValueError("목록에서 심각도를 선택하세요.")
    if len(keyword) > 120:
        raise ValueError("키워드는 120자 이내로 입력하세요.")
    if window and window not in JOURNAL_WINDOWS:
        raise ValueError("목록에서 조회 시간 범위를 선택하세요.")
    if since_epoch is not None and (window or not isinstance(since_epoch, int) or not 0 <= time.time() - since_epoch <= 7 * 86400):
        raise ValueError("조회 시작 시각이 올바르지 않습니다.")
    args = ["journalctl", "--no-pager", "--lines=100", "--output=short-iso"]
    if since_epoch is not None:
        args.append(f"--since=@{since_epoch}")
    if boot:
        args.append(f"--boot={boot}")
    if kernel:
        args.append("_TRANSPORT=kernel")
    if window:
        args.append(f"--since={JOURNAL_WINDOWS[window][0]}")
    if unit:
        args.append(f"--unit={unit}")
    if priority:
        args.append(f"--priority={priority}")

    def entries():
        output = run(*args).strip()
        if output.lower() == "no journal files were found.":
            raise ReadError("unavailable", "journalctl")
        if output in ("", "-- No entries --"):
            return []
        return [(line[:1000],) for line in output.splitlines() if keyword.casefold() in line.casefold()]

    return [table("Journal · 최근 100개 범위", ("로그",), entries)]
