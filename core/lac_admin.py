#!/usr/bin/python3 -I
"""Standalone PolicyKit target. Install a root-owned copy, never import project code here."""
import fcntl
import grp
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta
from uuid import UUID

HELPER = "/usr/local/libexec/lac/control"
STATE = Path("/run/lac-control")
NM = "/usr/bin/nmcli"
UFW = "/usr/sbin/ufw"
RULES = (Path("/etc/ufw/user.rules"), Path("/etc/ufw/user6.rules"))
SYSTEMCTL = "/usr/bin/systemctl"
RUN = "/usr/bin/systemd-run"
APT = "/usr/bin/apt-get"
PASSWD = "/usr/bin/passwd"
CHPASSWD = "/usr/sbin/chpasswd"
CHAGE = "/usr/bin/chage"
SHADOW = Path("/etc/shadow")
PASSWORD_LENGTH = (12, 128)
SHUTDOWN = "/usr/sbin/shutdown"
JOBS = {"refresh": (APT, "update"), "download": (APT, "--download-only", "--yes", "--no-remove", "upgrade"),
        "reboot": (SYSTEMCTL, "reboot")}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
UNIT_DIR = Path("/etc/systemd/system")
BUS = ("/usr/bin/busctl", "call", "org.freedesktop.NetworkManager",
       "/org/freedesktop/NetworkManager", "org.freedesktop.NetworkManager")

# Both preview and the isolated root copy use these definitions. Only named
# actions and their operands cross the boundary, never an executable or flags.
MANAGED_PACKAGES = ("btop", "htop", "iotop", "jq", "ncdu", "rsync", "sysstat", "tmux", "tree", "unzip", "zip")
SERVICE_OPS = ("start", "stop", "restart", "reload", "enable", "disable")
MEMBERSHIP = ("member-add", "member-remove", "primary-group")
ADMIN_FIELDS = {
    "user-add": ("user",), "user-delete": ("user",),
    "group-add": ("group",), "group-delete": ("group",), "group-rename": ("group", "new_group"),
    **{action: ("user", "group") for action in MEMBERSHIP},
    **{"service-" + op: ("unit",) for op in SERVICE_OPS},
    "package-install": ("package",), "package-remove": ("package",),
}
PROTECTED_GROUPS = frozenset(("root", "sudo", "admin", "adm", "disk", "shadow", "lxd", "docker", "libvirt"))


def check(condition):
    if not condition:
        raise ValueError("invalid or stale request")


def call(*args, timeout=45):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout,
                          stdin=subprocess.DEVNULL, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                                                        "LC_ALL": "C.UTF-8", "DEBIAN_FRONTEND": "noninteractive"}).stdout.strip()


def minutes(value):
    if not re.fullmatch("[0-9]{1,4}", value) or not 1 <= int(value) <= 1440:
        raise ValueError("1분에서 1440분 사이의 정수를 입력하세요.")
    return str(int(value))


def regular(number):
    return 1000 <= number < 60000


def clock(value):
    if not re.fullmatch("([01][0-9]|2[0-3]):[0-5][0-9]", value):
        raise ValueError("시각을 HH:MM 형식으로 입력하세요.")
    return value


def calendar(day, at):
    if day != "daily" and day not in WEEKDAYS:
        raise ValueError("반복 요일을 선택하세요.")
    return ("" if day == "daily" else day + " ") + "*-*-* " + clock(at) + ":00"


def once(stamp, now=None):
    """Accept only a minute within the next 24 hours, so a stale preview cannot schedule the past."""
    moment = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    now = now or datetime.now()
    if not now < moment <= now + timedelta(days=1):
        raise ValueError("다음 24시간 안의 시각만 예약할 수 있습니다.")
    return stamp


def repeat_units(job):
    """Fixed unit text; only a listed job and a validated calendar enter the files."""
    name = "lac-repeat-" + job
    return name, (UNIT_DIR / (name + ".service"), UNIT_DIR / (name + ".timer"))


def repeat_text(job, cal):
    service = ("[Unit]\nDescription=LAC repeated job " + job + "\n\n[Service]\nType=oneshot\n"
               "Environment=DEBIAN_FRONTEND=noninteractive\nExecStart=" + shlex.join(JOBS[job]) + "\n")
    timer = ("[Unit]\nDescription=LAC repeated schedule " + job + "\n\n[Timer]\nOnCalendar=" + cal +
             "\nAccuracySec=1min\nPersistent=" + ("false" if job == "reboot" else "true") +
             "\n\n[Install]\nWantedBy=timers.target\n")
    return service, timer


class Rejected(Exception):
    """The system password policy refused the new password."""


def password_problem(name, secret):
    """Return a reason the password is unusable, or None. Never echo the password itself."""
    low, high = PASSWORD_LENGTH
    if not low <= len(secret) <= high:
        return f"비밀번호는 {low}~{high}자로 입력하세요."
    if any(ord(char) < 32 or ord(char) == 127 for char in secret):
        return "비밀번호에 줄바꿈이나 제어 문자를 넣을 수 없습니다."
    if name.casefold() in secret.casefold():
        return "비밀번호에 계정 이름을 넣을 수 없습니다."
    if len(set(secret)) < 4:
        return "같은 문자를 반복한 비밀번호는 사용할 수 없습니다."
    return None


def shadow_fields(name):
    for line in SHADOW.read_text(encoding="utf-8").splitlines():
        fields = line.split(":")
        if fields[0] == name:
            return fields
    raise ValueError("missing shadow entry")


def reset_password(uid, name, expected_uid):
    """Set a password read from stdin and force a change at next login. The secret never reaches argv."""
    person = pwd.getpwnam(name)
    check(re.fullmatch("[a-z_][a-z0-9_-]{0,31}", name) and regular(person.pw_uid))
    check(person.pw_uid != uid and person.pw_uid == int(expected_uid))
    secret = sys.stdin.read(PASSWORD_LENGTH[1] * 4 + 2)
    secret = secret[:-1] if secret.endswith("\n") else secret
    check(password_problem(name, secret) is None)
    before = shadow_fields(name)[1]
    try:
        subprocess.run((CHPASSWD,), input=f"{name}:{secret}\n", check=True, capture_output=True, text=True, timeout=45,
                       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"})
    except subprocess.CalledProcessError as exc:
        raise Rejected from exc
    finally:
        secret = None
    call(CHAGE, "-d", "0", name)
    after = shadow_fields(name)
    check(after[1] != before and after[1].startswith("$") and after[2] == "0")


def admin_command(action, operands):
    if action not in ADMIN_FIELDS or len(operands) != len(ADMIN_FIELDS[action]):
        raise ValueError("관리 작업과 입력 항목을 확인하세요.")
    name = operands[0]
    if action.startswith("service-"):
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.@:-]{0,119}\.service", name):
            raise ValueError("서비스 이름을 name.service 형식으로 입력하세요.")
        return (SYSTEMCTL, action.removeprefix("service-"), name)
    if action.startswith("package-"):
        if name not in MANAGED_PACKAGES:
            raise ValueError("목록에서 패키지를 선택하세요.")
        if action == "package-install":
            return (APT, "--yes", "--no-remove", "--no-install-recommends", "install", "--", name)
        return ("/usr/bin/dpkg", "--remove", "--", name)
    for field, value in zip(ADMIN_FIELDS[action], operands):
        if not re.fullmatch("[a-z_][a-z0-9_-]{0,31}", value):
            raise ValueError("일반 사용자와 그룹의 이름을 확인하세요.")
        if value == "root" or (field != "user" and value in PROTECTED_GROUPS):
            raise ValueError("시스템 계정과 관리자 그룹은 변경할 수 없습니다.")
    if action == "user-add":
        return ("/usr/sbin/useradd", "--create-home", "--user-group", "--shell", "/bin/bash", name)
    if action == "user-delete":
        return ("/usr/sbin/userdel", name)
    if action == "group-add":
        return ("/usr/sbin/groupadd", name)
    if action == "group-delete":
        return ("/usr/sbin/groupdel", name)
    if action == "group-rename":
        return ("/usr/sbin/groupmod", "--new-name", operands[1], name)
    team = operands[1]
    return {
        "member-add": ("/usr/sbin/usermod", "--append", "--groups", team, name),
        "member-remove": ("/usr/bin/gpasswd", "--delete", name, team),
        "primary-group": ("/usr/sbin/usermod", "--gid", team, name),
    }[action]


def admin_ids(uid, action, operands, user_lookup=pwd.getpwnam, group_lookup=grp.getgrnam):
    """Bind an existing target at preview, confirmation and after authentication."""
    if action == "user-add":
        if os.path.lexists("/home/" + operands[0]):
            raise ValueError("같은 이름의 홈이 남아 있습니다. 다른 이름을 선택하세요.")
        return ()
    if action in MEMBERSHIP or action == "user-delete":
        person = user_lookup(operands[0])
        if not regular(person.pw_uid) or person.pw_uid == uid:
            raise ValueError("콘솔 실행 계정과 시스템 계정은 변경할 수 없습니다.")
        if action == "user-delete":
            return (person.pw_uid,)
    if action in MEMBERSHIP or action in ("group-delete", "group-rename"):
        team = group_lookup(operands[1] if action in MEMBERSHIP else operands[0])
        if not regular(team.gr_gid):
            raise ValueError("일반 그룹을 선택하세요.")
        if action in MEMBERSHIP:
            if person.pw_gid == team.gr_gid:
                raise ValueError("이미 이 사용자의 기본 그룹입니다.")
            return (person.pw_uid, person.pw_gid, team.gr_gid)
        return (team.gr_gid,)
    return ()


def manage(uid, action, args):
    fields = len(ADMIN_FIELDS[action])
    operands = args[:fields]
    command = admin_command(action, operands)
    expected = admin_ids(uid, action, operands)
    check(tuple(args[fields:]) == tuple(map(str, expected)))
    call(*command, timeout=900 if action.startswith("package-") else 100)


def owner_change(uid, relative, dev, inode, stamp, user, group):
    person = pwd.getpwnam(user)
    team = grp.getgrnam(group)
    check(regular(person.pw_uid) and regular(team.gr_gid))
    parts = relative.split("/")
    check(all(part and not part.startswith(".") for part in parts))
    fd = os.open(pwd.getpwuid(uid).pw_dir, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts:
            current = os.open(part, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = current
            check(os.fstat(fd).st_uid == uid)
        info = os.fstat(fd)
        check((info.st_dev, info.st_ino, info.st_ctime_ns) == (int(dev), int(inode), int(stamp)))
        check(stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1))
        check(not info.st_mode & 0o6000)
        os.chown(f"/proc/self/fd/{fd}", person.pw_uid, team.gr_gid)
        result = os.fstat(fd)
        check((result.st_uid, result.st_gid) == (person.pw_uid, team.gr_gid))
    finally:
        os.close(fd)


def fw_args(args):
    if len(args) == 2:
        action, spec = args
        port, proto = spec.split("/")
    else:
        prefix, rest = args[:-9], args[-8:]
        check(args[-9] == "in" and prefix in (["insert", "1", "deny"], ["allow"]))
        _, proto, _, source, _, _, _, port = rest
        check(rest == ["proto", proto, "from", source, "to", "any", "port", port])
        check(str(ipaddress.ip_address(source)) == source and "%" not in source)
        action = prefix[-1]
    check(proto in ("tcp", "udp") and action in ("allow", "deny"))
    check(re.fullmatch("[0-9]{1,5}", port) and 1 <= int(port) <= 65535)


def static_ipv4(address, gateway):
    """Validate the same ordinary, on-link IPv4 configuration on both sides of pkexec."""
    if "/" not in address:
        raise ValueError("IPv4 주소에 /24와 같은 프리픽스를 포함하세요.")
    try:
        interface = ipaddress.IPv4Interface(address)
        route = ipaddress.IPv4Address(gateway) if gateway else None
    except ValueError as exc:
        raise ValueError("IPv4 주소, 프리픽스, 게이트웨이를 확인하세요.") from exc
    network = interface.network
    if route is not None and (route not in network or route == interface.ip):
        raise ValueError("게이트웨이는 같은 서브넷의 다른 주소여야 합니다.")
    for host in (interface.ip, route):
        if host is None:
            continue
        if (host.is_unspecified or host.is_loopback or host.is_multicast or host.is_reserved
                or (network.prefixlen < 31 and host in (network.network_address, network.broadcast_address))):
            raise ValueError("주소와 게이트웨이에 사용 가능한 호스트 주소를 입력하세요.")
    return str(interface), str(route) if route is not None else ""


def ipv4(profile):
    return [call(NM, "-g", "ipv4." + field, "--escape", "no", "connection", "show", "uuid", profile)
            for field in ("method", "addresses", "gateway")]


def set_ipv4(profile, values):
    call(NM, "connection", "modify", "uuid", profile, "ipv4.method", values[0],
         "ipv4.addresses", values[1], "ipv4.gateway", values[2])


def finish(ticket, keep):
    pending = STATE / "pending"
    if not pending.exists():
        check(not keep and "PKEXEC_UID" not in os.environ)
        return
    data = json.loads(pending.read_text())
    if ticket != data["ticket"]:
        check(not keep and "PKEXEC_UID" not in os.environ)
        return
    check(not keep or time.time() < data["deadline"])
    if data["kind"] == "network-activate":
        method = "CheckpointDestroy" if keep else "CheckpointRollback"
        result = call(*BUS, method, "o", data["checkpoint"])
        if not keep:
            check(all(code == "0" for code in re.findall(r'"\s+(\d+)', result)))
    elif not keep:
        if data["kind"] == "firewall":
            for path in RULES:
                shutil.copyfile(STATE / path.name, path)
            call(UFW, "reload")
            check(call(UFW, "status").startswith("Status: active"))
        else:
            set_ipv4(data["profile"], data["old"])
            check(ipv4(data["profile"]) == data["old"])
    (STATE / "summary").unlink(missing_ok=True)
    pending.unlink()
    for path in RULES:
        (STATE / path.name).unlink(missing_ok=True)


def guarded(kind, args):
    pending = STATE / "pending"
    check(not pending.exists())
    ticket = secrets.token_hex(8)
    data = {"kind": kind, "ticket": ticket}
    if kind == "firewall":
        fw_args(args)
        check(call(UFW, "status").startswith("Status: active"))
        for path in RULES:
            shutil.copyfile(path, STATE / path.name)
            (STATE / path.name).chmod(0o600)
    else:
        check(kind in ("network-static", "network-dhcp", "network-activate"))
        check(len(args) == (3 if kind == "network-static" else 1))
        profile = str(UUID(args[0]))
        check(profile == args[0])
        data["profile"] = profile
        if kind == "network-activate":
            checkpoint = call(*BUS, "CheckpointCreate", "aouu", "0", "240", "0")
            check(re.fullmatch(r'o "/org/freedesktop/NetworkManager/Checkpoint/\d+"', checkpoint))
            data["checkpoint"] = checkpoint.split('"')[1]
        else:
            values = ["auto", "", ""]
            if kind == "network-static":
                values = ["manual", *static_ipv4(*args[1:])]
            data["old"] = ipv4(profile)
            check(data["old"][0] in ("auto", "manual"))
    try:
        call(RUN, "--unit=lac-revert-" + ticket, "--on-active=180s", "--timer-property=AccuracySec=1s",
             HELPER, "restore", ticket)
        data["deadline"] = int(time.time()) + 180
        pending.write_text(json.dumps(data))
        pending.chmod(0o600)
        summary = STATE / "summary"
        summary.write_text(json.dumps({key: data[key] for key in ("kind", "ticket", "deadline")}))
        summary.chmod(0o644)
        if kind == "firewall":
            call(UFW, *args)
            check(call(UFW, "status").startswith("Status: active"))
        elif kind == "network-activate":
            call(NM, "--wait", "25", "connection", "up", "uuid", profile)
            check(profile in call(NM, "-g", "UUID", "connection", "show", "--active").splitlines())
        else:
            set_ipv4(profile, values)
            check(ipv4(profile) == values)
    except Exception:
        if pending.exists():
            finish(ticket, False)
        elif "checkpoint" in data:
            call(*BUS, "CheckpointDestroy", "o", data["checkpoint"])
        else:
            for path in RULES:
                (STATE / path.name).unlink(missing_ok=True)
        raise


def dispatch(uid, action, args):
    if action in ADMIN_FIELDS:
        manage(uid, action, args)
    elif action in ("user-lock", "user-unlock"):
        name, expected_uid = args
        person = pwd.getpwnam(name)
        check(re.fullmatch("[a-z_][a-z0-9_-]{0,31}", name) and regular(person.pw_uid))
        check(person.pw_uid != uid and person.pw_uid == int(expected_uid))
        lock = action == "user-lock"
        check(call(PASSWD, "-S", name).split()[1] == ("P" if lock else "L"))
        call(PASSWD, "-l" if lock else "-u", name)
        check(call(PASSWD, "-S", name).split()[1] == ("L" if lock else "P"))
    elif action == "user-password":
        reset_password(uid, *args)
    elif action == "file-owner":
        owner_change(uid, *args)
    elif action in ("power-now", "reboot-now"):
        check(not args and not (STATE / "pending").exists())
        call(SYSTEMCTL, "--no-block", "poweroff" if action == "power-now" else "reboot")
    elif action in ("power-off", "power-reboot", "power-cancel"):
        path = Path("/run/systemd/shutdown/scheduled")
        if action == "power-cancel":
            check(path.exists())
            call(SHUTDOWN, "-c")
            check(not path.exists())
        else:
            check(not path.exists() and not (STATE / "pending").exists())
            call(SHUTDOWN, "-r" if action == "power-reboot" else "-P", "+" + minutes(args[0]))
            check(("MODE=" + ("reboot" if action == "power-reboot" else "poweroff")) in path.read_text().splitlines())
    elif action == "package-upgrade":
        name, version = args
        check(re.fullmatch("[a-z0-9][a-z0-9+.-]{1,100}", name) and re.fullmatch("[a-zA-Z0-9.:+~-]+", version))
        call(APT, "--only-upgrade", "--no-remove", "--yes", "install", "--", name + "=" + version, timeout=900)
        check(call("/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status} ${Version}", "--", name) == "installed " + version)
    elif action in ("job-add", "job-at"):
        job, when = args
        check(job in JOBS and not (job == "reboot" and (STATE / "pending").exists()))
        unit = "lac-job-" + job
        timing = ("--on-active=" + minutes(when) + "min" if action == "job-add"
                  else "--on-calendar=" + once(when) + ":00")
        call(RUN, "--unit=" + unit, timing, "--timer-property=AccuracySec=1s",
             "--property=Environment=DEBIAN_FRONTEND=noninteractive", *JOBS[job])
        check(call(SYSTEMCTL, "is-active", unit + ".timer") == "active")
    elif action == "job-repeat":
        job, day, at = args
        check(job in JOBS)
        name, paths = repeat_units(job)
        check(not any(path.exists() for path in paths))
        for path, text in zip(paths, repeat_text(job, calendar(day, at))):
            temporary = path.with_name("." + path.name + ".new")
            temporary.write_text(text, encoding="utf-8")
            temporary.chmod(0o644)
            temporary.replace(path)
        call(SYSTEMCTL, "daemon-reload")
        call(SYSTEMCTL, "enable", "--now", name + ".timer")
        check(call(SYSTEMCTL, "is-active", name + ".timer") == "active")
        check(call(SYSTEMCTL, "is-enabled", name + ".timer") == "enabled")
    elif action == "job-repeat-cancel":
        check(args[0] in JOBS)
        name, paths = repeat_units(args[0])
        check(all(path.exists() for path in paths))
        call(SYSTEMCTL, "disable", "--now", name + ".timer")
        for path in paths:
            path.unlink()
        call(SYSTEMCTL, "daemon-reload")
        check(call(SYSTEMCTL, "show", "-p", "LoadState", "--value", name + ".timer") == "not-found")
    elif action == "job-cancel":
        check(args[0] in JOBS)
        unit = "lac-job-" + args[0] + ".timer"
        check(call(SYSTEMCTL, "is-active", unit) == "active")
        call(SYSTEMCTL, "stop", unit)
        check(call(SYSTEMCTL, "show", "-p", "ActiveState", "--value", unit) == "inactive")
    elif action in ("network-static", "network-dhcp", "network-activate", "firewall", "keep", "restore"):
        STATE.mkdir(mode=0o755, exist_ok=True)
        STATE.chmod(0o711)
        with (STATE / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if action in ("keep", "restore"):
                finish(args[0], action == "keep")
            else:
                guarded(action, args)
    else:
        raise ValueError("unknown action")


if __name__ == "__main__":
    try:
        check(os.geteuid() == 0)
        os.umask(0o077)
        uid = int(os.environ.get("PKEXEC_UID", "-1"))
        check(regular(uid) or (uid == -1 and sys.argv[1] == "restore"))
        dispatch(uid, sys.argv[1], sys.argv[2:])
        print("executed" if sys.argv[1] in ADMIN_FIELDS else "verified")
    except Rejected:
        sys.exit(3)
    except Exception:
        sys.exit(1)
