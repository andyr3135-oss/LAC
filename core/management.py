"""Validate and execute the console's supported system changes."""
import grp
import os
import pwd
import re
import shlex
import socket
import stat
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID

from core import files, process_control, basic_controls
from core.activity import observe
from core.lac_admin import ADMIN_FIELDS, MANAGED_PACKAGES, MEMBERSHIP, PROTECTED_GROUPS, admin_command, admin_ids, static_ipv4
from core.files import owned_file
from core.system import ACCOUNT_COLUMNS, ReadError, accounts, groups, run, run_result, table

NMCLI = "/usr/bin/nmcli"
SYSTEMCTL = "/usr/bin/systemctl"
# systemd reports Type=simple/exec units as active once the program starts, before it accepts requests.
READY_ACTIONS = ("service-start", "service-restart")
READY_HOST = "127.0.0.1"
READY_TIMEOUT = 10.0
READY_INTERVAL = 0.2
# A Type=exec unit can report active and exit a moment later; watch it briefly before calling it done.
SETTLE_SECONDS = 1.5
SETTLE_INTERVAL = 0.25
STATUS_PROPERTIES = ("ActiveState", "SubState", "Result", "ExecMainCode", "ExecMainStatus", "NRestarts")
EXIT_CODES = {"1": "종료 코드", "2": "시그널", "3": "시그널(코어 덤프)"}

FIELDS = {
    **basic_controls.FIELDS,
    "pid": ("프로세스 ID", "PID"),
    "user": ("사용자 이름", "student01"),
    "group": ("그룹 이름", "lab"),
    "new_group": ("새 그룹 이름", "lab2"),
    "profile": ("연결 프로필", ""),
    "address": ("IPv4 주소 / 프리픽스", "192.0.2.10/24"),
    "gateway": ("게이트웨이 (선택)", "192.0.2.1"),
    "unit": ("서비스 이름", "ssh.service"),
    "ready_port": ("응답 확인 포트 (선택)", "예: 8080"),
    "path": ("홈 디렉터리 기준 상대 경로", "문서/example.txt"),
    "new_name": ("새 이름", "example.txt"),
    "mode": ("권한 (8진수 3자리)", "640"),
    "package": ("패키지", ""),
}

ACTIONS = {
    **basic_controls.ACTIONS,
    "process-term": ("프로세스 종료 요청", ("pid",)),
    "user-add": ("사용자 추가", ADMIN_FIELDS["user-add"]),
    "user-delete": ("사용자 제거", ADMIN_FIELDS["user-delete"]),
    "group-add": ("그룹 추가", ADMIN_FIELDS["group-add"]),
    "group-rename": ("그룹 이름 변경", ADMIN_FIELDS["group-rename"]),
    "group-delete": ("그룹 제거", ADMIN_FIELDS["group-delete"]),
    "member-add": ("보조 그룹에 사용자 추가", ADMIN_FIELDS["member-add"]),
    "member-remove": ("보조 그룹에서 사용자 제거", ADMIN_FIELDS["member-remove"]),
    "primary-group": ("사용자의 기본 그룹 변경", ADMIN_FIELDS["primary-group"]),
    "permissions": ("파일·디렉터리 권한 변경", ("path", "mode")),
    "file-rename": ("파일·폴더 이름 변경", ("path", "new_name")),
    "file-delete": ("파일·빈 폴더 삭제", ("path",)),
    "network-static": ("연결 프로필에 고정 IPv4 저장", ("profile", "address", "gateway")),
    "network-dhcp": ("연결 프로필을 DHCP로 변경", ("profile",)),
    "network-activate": ("연결 프로필 활성화", ("profile",)),
    "service-enable": ("부팅 시 자동 시작 설정", ADMIN_FIELDS["service-enable"]),
    "service-disable": ("부팅 시 자동 시작 해제", ADMIN_FIELDS["service-disable"]),
    "service-reload": ("서비스 설정 다시 읽기", ADMIN_FIELDS["service-reload"]),
    "service-start": ("서비스 시작", ADMIN_FIELDS["service-start"] + ("ready_port",)),
    "service-stop": ("서비스 중지", ADMIN_FIELDS["service-stop"]),
    "service-restart": ("서비스 재시작", ADMIN_FIELDS["service-restart"] + ("ready_port",)),
    "package-install": ("패키지 설치", ADMIN_FIELDS["package-install"]),
    "package-remove": ("패키지 제거", ADMIN_FIELDS["package-remove"]),
}
HIGH_RISK = {"power-now", "reboot-now", "power-off", "power-reboot", "user-lock", "user-unlock",
             "file-owner", "file-edit", "network-activate", "network-static", "network-dhcp", "disk-unmount",
             "process-term", "file-delete", "user-password", "job-repeat", "member-remove", "user-delete", "group-delete", "package-remove",
             "service-stop", "service-restart", "service-disable", "restore", "keep"}
FILE_MUTATIONS = {"file-rename", "file-delete"}

MODULE_ACTIONS = {
    "accounts": ("user-add", "user-delete", "primary-group", "member-add", "member-remove", "permissions"),
    "groups": ("group-add", "group-rename", "group-delete", "member-add", "member-remove", "primary-group"),
    "network": ("network-static", "network-dhcp", "network-activate"),
    "services": ("service-start", "service-stop", "service-restart", "service-reload", "service-enable", "service-disable"),
}


@dataclass(frozen=True)
class Plan:
    args: tuple
    verify: tuple
    note: str = ""
    target_identity: tuple | None = None
    helper: tuple = ()
    ready_port: int | None = None

    @property
    def command(self):
        return shlex.join(self.args)

    @property
    def verification(self):
        text = shlex.join(self.verify)
        if self.ready_port is not None:
            # Same check as wait_for_port(): repeat a TCP connect until it is accepted or the time runs out.
            text += (f"\ntimeout {READY_TIMEOUT:g} bash -c 'until : </dev/tcp/{READY_HOST}/{self.ready_port}; "
                     f"do sleep {READY_INTERVAL:g}; done'")
        return text

    @property
    def requires_admin(self):
        return bool(self.helper) or self.target_identity is None


def identity_name(raw):
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", raw, re.ASCII):
        raise ValueError("이름은 영문 소문자 또는 밑줄로 시작하고, 소문자·숫자·하이픈·밑줄을 사용하세요.")
    return raw


def regular_range(kind):
    limits = {f"{kind}_MIN": 1000, f"{kind}_MAX": 60000}
    for line in Path("/etc/login.defs").read_text(encoding="utf-8").splitlines():
        parts = line.split("#", 1)[0].split()
        if len(parts) >= 2 and parts[0] in limits:
            limits[parts[0]] = int(parts[1])
    return range(max(1, limits[f"{kind}_MIN"]), limits[f"{kind}_MAX"] + 1)


def login_identity_choices(module):
    def login_accounts():
        uids = regular_range("UID")
        rows = [row for row in accounts() if int(row[1]) in uids
                and row[4].rsplit("/", 1)[-1] not in ("false", "nologin")]
        return sorted(rows, key=lambda row: (int(row[1]) != os.geteuid(), row[0].casefold()))

    if module == "accounts":
        return table("일반 사용자", ACCOUNT_COLUMNS, login_accounts)

    def related_groups():
        users = login_accounts()
        names = {row[0] for row in users}
        primary = {row[2] for row in users}
        rows = [(name, gid, "기본" if gid in primary else "보조")
                for name, gid, members in groups() if gid in primary or names.intersection(members)]
        return sorted(rows, key=lambda row: (int(row[1]) != os.getegid(), row[2] != "기본", row[0].casefold()))

    return table("일반 사용자의 소속 그룹", ("그룹", "GID", "소속"), related_groups)


def account(name):
    try:
        item = pwd.getpwnam(name)
    except KeyError as exc:
        raise ValueError("해당 사용자를 찾을 수 없습니다.") from exc
    if item.pw_uid not in regular_range("UID"):
        raise ValueError("이 작업은 일반 사용자 계정에만 사용할 수 있습니다.")
    return item


def group(name):
    try:
        return grp.getgrnam(name)
    except KeyError as exc:
        raise ValueError("해당 그룹을 찾을 수 없습니다.") from exc


def profiles():
    output = run(NMCLI, "--terse", "--escape", "no", "--fields", "UUID,NAME", "connection", "show")
    return [tuple(line.split(":", 1)) for line in output.splitlines() if ":" in line]


def identity_options(action, focus=None, selected=None):
    options = {}
    fields = ACTIONS[action][1]
    user_records, group_records = [], []
    if "user" in fields and action != "user-add":
        uid_range = regular_range("UID")
        user_records = accounts()
        options["user"] = sorted(
            (name, f"{name} · UID {uid}") for name, uid, _, _, _ in user_records
            if int(uid) in uid_range and (action == "file-owner" or int(uid) != os.geteuid())
        )
    if "group" in fields and action != "group-add":
        gid_range = regular_range("GID")
        group_records = groups()
        options["group"] = sorted(
            (name, f"{name} · GID {gid}") for name, gid, _ in group_records
            if int(gid) in gid_range and name not in PROTECTED_GROUPS
        )
    if focus in options and selected:
        options[focus] = [option for option in options[focus] if option[0] == selected]
    if focus in ("user", "group") and selected and action in ("member-add", "member-remove"):
        if focus == "group":
            group_row = next((row for row in group_records if row[0] == selected), None)
            if group_row:
                _, gid, members = group_row
                primary = {name for name, _, primary_gid, _, _ in user_records if primary_gid == gid}
                options["user"] = [
                    (name, label) for name, label in options["user"]
                    if name not in primary and ((name in members) == (action == "member-remove"))
                ]
        else:
            user_row = next((row for row in user_records if row[0] == selected), None)
            if user_row:
                _, _, primary_gid, _, _ = user_row
                eligible = {
                    name for name, gid, members in group_records
                    if gid != primary_gid and ((selected in members) == (action == "member-remove"))
                }
                options["group"] = [option for option in options["group"] if option[0] in eligible]
    return options


def network_plan(action, values):
    try:
        profile = str(UUID(values["profile"]))
    except ValueError as exc:
        raise ValueError("목록에서 연결 프로필을 선택하세요.") from exc
    if profile not in dict(profiles()):
        raise ValueError("연결 프로필을 찾을 수 없습니다.")
    verify = (NMCLI, "connection", "show", "uuid", profile)
    base = (NMCLI, "connection", "modify", "uuid", profile)
    note = "프로필을 저장합니다. 실제 연결에 반영하려면 별도로 프로필을 활성화하세요."
    if action == "network-activate":
        return Plan((NMCLI, "--wait", "25", "connection", "up", "uuid", profile),
                    (NMCLI, "connection", "show", "--active"), "활성화 중 네트워크 연결이 끊길 수 있습니다.")
    if action == "network-dhcp":
        return Plan(base + ("ipv4.method", "auto", "ipv4.addresses", "", "ipv4.gateway", ""), verify, note)
    address, gateway = static_ipv4(values["address"], values["gateway"])
    return Plan(base + ("ipv4.method", "manual", "ipv4.addresses", address, "ipv4.gateway", gateway), verify, note)


def plan(action, values):
    if action in basic_controls.ACTIONS:
        return basic_controls.plan(action, values)
    if action == "process-term":
        pid = values["pid"]
        identity = process_control.target(pid)
        return Plan(("kill", "-TERM", pid), ("ps", "-p", pid),
                    f"{identity[-1]} · 저장하지 않은 작업이 손실될 수 있습니다. 강제 종료하지 않습니다.",
                    identity)
    if action in MODULE_ACTIONS["network"]:
        request = network_plan(action, values)
        extra = (request.args[-3], request.args[-1]) if action == "network-static" else ()
        return Plan(request.args, request.verify, request.note + " 3분 내에 유지하지 않으면 원래 상태로 복구합니다.",
                    None, (action, str(UUID(values["profile"])), *extra))
    if action in ADMIN_FIELDS:
        return admin_plan(action, values)

    if action in FILE_MUTATIONS:
        path = values["path"]
        parent = path.rpartition("/")[0]
        with files.mutation_target(path) as (folder, name, is_directory, identity):
            if action == "file-rename":
                new_name = values["new_name"]
                target = files.entry_path(parent, new_name)
                if name == new_name or os.path.lexists(f"/proc/self/fd/{folder}/{new_name}"):
                    raise ValueError("같은 이름의 항목이 이미 있습니다.")
                return Plan(("mv", "-T", "--no-clobber", "--", path, target), ("stat", "--", target),
                            "같은 폴더 안에서 이름을 변경합니다.", identity)
            command = "rmdir" if is_directory else "rm"
            return Plan((command, "--", path), ("test", "!", "-e", path),
                        "선택한 항목을 영구 삭제합니다. 폴더는 비어 있어야 합니다.", identity)

    if action == "permissions":
        relative, mode = values["path"], values["mode"]
        if not re.fullmatch(r"[0-7]{3}", mode):
            raise ValueError("640과 같이 8진수 3자리로 입력하세요.")
        with owned_file(relative) as (_, info):
            note = f"현재 권한 {stat.S_IMODE(info.st_mode):03o} · 지정한 항목 한 개의 권한을 변경합니다."
            identity = (info.st_dev, info.st_ino, stat.S_IMODE(info.st_mode))
        absolute = str(Path(pwd.getpwuid(os.geteuid()).pw_dir) / relative)
        return Plan(("/usr/bin/chmod", mode, "--", absolute), ("stat", "-c", "%a %n", "--", absolute),
                    note, identity)

    raise ValueError("지원하지 않는 관리 작업입니다.")


def ready_port(raw):
    if not raw:
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,4}", raw, re.ASCII) or int(raw) > 65535:
        raise ValueError("응답 확인 포트는 1~65535 사이 숫자로 입력하거나 비워 두세요.")
    return int(raw)


def probe_port(port, timeout=1.0):
    """Return accepted, refused or other for one loopback TCP connection attempt."""
    try:
        with socket.create_connection((READY_HOST, port), timeout=timeout):
            return "accepted"
    except ConnectionRefusedError:
        return "refused"
    except OSError:
        return "other"


def wait_for_port(port, timeout=None, interval=None, alive=None):
    """Poll a loopback TCP port; acceptance shows a listener exists, not which process owns it.

    alive() is consulted about once a second so a unit that stops while starting ends the wait early.
    """
    timeout = READY_TIMEOUT if timeout is None else timeout
    interval = READY_INTERVAL if interval is None else interval
    start = last_check = monotonic()
    counts = {"accepted": 0, "refused": 0, "other": 0}
    stopped = False
    with observe("socket", f"connect() · {READY_HOST}:{port}") as event:
        while True:
            reply = probe_port(port)
            counts[reply] += 1
            if reply == "accepted" or monotonic() - start >= timeout:
                break
            if alive is not None and monotonic() - last_check >= 1.0:
                last_check = monotonic()
                if not alive():
                    stopped = True
                    break
            sleep(interval)
        if event is not None and reply != "accepted":
            event["state"] = "error"
    return {"port": port, "accepted": reply == "accepted", "attempts": sum(counts.values()),
            "refused": counts["refused"], "other_errors": counts["other"], "stopped": stopped,
            "ms": round((monotonic() - start) * 1000), "timeout_s": timeout}


def service_status(unit):
    output = run(SYSTEMCTL, "show", "--property=" + ",".join(STATUS_PROPERTIES), "--", unit)
    values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    return {key: values.get(key, "") for key in STATUS_PROPERTIES}


def failure_summary(status):
    """Describe systemd's own verdict; journal text is read separately and never stored."""
    parts = [f"상태 {status['ActiveState'] or '알 수 없음'}/{status['SubState'] or '-'}"]
    if status["Result"] and status["Result"] != "success":
        parts.append(f"결과 {status['Result']}")
    if status["ExecMainCode"] in EXIT_CODES and status["ExecMainStatus"] not in ("", "0"):
        parts.append(f"{EXIT_CODES[status['ExecMainCode']]} {status['ExecMainStatus']}")
    if status["NRestarts"] not in ("", "0"):
        parts.append(f"자동 재시작 {status['NRestarts']}회")
    return " · ".join(parts)


def settle(unit, before):
    """Watch a freshly started unit; return the status that ended the watch and the elapsed time."""
    start = monotonic()
    status = before
    with observe("watch", f"{SYSTEMCTL} show --property={','.join(STATUS_PROPERTIES)} -- {unit}") as event:
        while monotonic() - start < SETTLE_SECONDS:
            sleep(SETTLE_INTERVAL)
            status = service_status(unit)
            if status["ActiveState"] != "active" or status["NRestarts"] != before["NRestarts"]:
                if event is not None:
                    event["state"] = "error"
                break
    return status, round((monotonic() - start) * 1000)


def admin_plan(action, values):
    operands = tuple(values.get(field, "") for field in ADMIN_FIELDS[action])
    args = admin_command(action, operands)
    identity = admin_ids(os.geteuid(), action, operands, account, group)
    helper = (action, *operands, *map(str, identity))
    name = operands[0]
    note = ""
    port = None
    if action in READY_ACTIONS:
        port = ready_port(values.get("ready_port", ""))
        if port is None:
            note = "systemd 실행 상태만 확인합니다. 요청을 받을 준비가 됐는지는 확인하지 않습니다. 확인하려면 서비스가 수신하는 루프백 포트를 입력하세요."
        else:
            current = run(SYSTEMCTL, "show", "--property=ActiveState", "--value", name).strip()
            if current != "active" and probe_port(port, timeout=0.5) == "accepted":
                raise ValueError(f"서비스가 {current or '알 수 없음'} 상태인데 {READY_HOST}:{port}가 이미 연결을 받고 있습니다. "
                                 "다른 프로세스의 응답과 구분할 수 없으니 포트를 확인하세요.")
            note = (f"systemd가 active로 바뀐 뒤 {READY_HOST}:{port} TCP 연결을 최대 {READY_TIMEOUT:g}초 확인합니다. "
                    "연결 수락은 수신 중인 프로세스가 있다는 뜻이며 HTTP 응답 내용이나 포트 소유 서비스는 확인하지 않습니다.")
    if action in MODULE_ACTIONS["services"]:
        prop = "ActiveState"
        if action in ("service-enable", "service-disable"):
            prop = "UnitFileState"
            current = run(SYSTEMCTL, "show", "--property=UnitFileState", "--value", name).strip()
            if current not in ("enabled", "disabled"):
                raise ValueError("자동 시작은 enabled 또는 disabled 상태의 서비스만 변경할 수 있습니다.")
            if (current == "enabled") == (action == "service-enable"):
                raise ValueError("이미 요청한 자동 시작 상태입니다.")
            note = "부팅 시 자동 시작 설정을 변경합니다. 현재 실행 상태는 유지됩니다."
        verify = (SYSTEMCTL, "show", "--property=" + prop, "--value", name)
    elif action.startswith("package-"):
        verify = ("/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status} ${Version}", "--", name)
        note = ("호스트의 APT 저장소에서 패키지와 필수 의존성을 설치합니다." if action == "package-install"
                else "선택한 패키지만 제거 요청합니다. 다른 패키지가 사용 중이면 dpkg가 거부할 수 있습니다.")
    elif action in MEMBERSHIP:
        verify = ("id", "-g" if action == "primary-group" else "-G", name)
        note = "그룹 권한이 바뀝니다. 로그인 중인 세션에는 다시 로그인해야 반영될 수 있습니다."
    else:
        verify = ("getent", "passwd" if action.startswith("user-") else "group", operands[-1])
        note = {
            "user-add": "홈을 생성합니다. 비밀번호 로그인은 초기 상태에서 잠겨 있습니다.",
            "user-delete": "계정을 제거합니다. 홈 디렉터리와 파일은 보존합니다.",
            "group-delete": "다른 사용자의 기본 그룹인 경우 Linux에서 제거를 거부합니다.",
        }.get(action, "")
    return Plan(args, verify, note, identity or None, helper, port)


def execute(prepared, values):
    if prepared.helper or prepared.args[0] in ("tee", basic_controls.UDISKS):
        return basic_controls.execute(prepared, values)
    if prepared.args[0] == "kill":
        return process_control.terminate(prepared.target_identity)
    if prepared.args[0] in ("mv", "rm", "rmdir"):
        if files.mutate(values["path"], values.get("new_name"), prepared.target_identity):
            return "실제 변경 완료 · 변경 결과 확인"
        return "결과 미확인 · 현재 폴더를 다시 확인하세요."
    if not prepared.requires_admin:
        with observe("source", "chmod() · " + prepared.command), owned_file(values["path"]) as (fd, info):
            if (info.st_dev, info.st_ino, stat.S_IMODE(info.st_mode)) != prepared.target_identity:
                raise ValueError("파일이나 권한이 바뀌었습니다. 미리보기를 다시 생성하세요.")
            # An O_PATH descriptor pins the verified file, including files with mode 000.
            os.chmod(f"/proc/self/fd/{fd}", int(values["mode"], 8))
    else:
        raise ValueError("전용 권한 도구에 등록되지 않은 작업입니다.")
    return "실제 변경 완료 · 아래 명령으로 결과를 확인하세요."


def verify_admin(prepared):
    """Check the requested postcondition independently of the helper's exit status."""
    action, name, *_ = prepared.helper
    if action in MODULE_ACTIONS["services"]:
        return verify_service(prepared)
    try:
        if action.startswith("package-"):
            result = run_result(*prepared.verify, allowed_codes=(0, 1))
            status, _, version = result.output.strip().partition(" ")
            installed = result.returncode == 0 and status == "installed" and bool(version)
            absent = ((result.returncode == 1 and not status) or
                      (result.returncode == 0 and status in ("config-files", "not-installed")))
            verified = installed if action == "package-install" else absent
            observed = result.output.strip() or ("설치되지 않음" if absent else "설치 상태 미확인")
        elif action in MEMBERSHIP:
            result = run_result(*prepared.verify)
            gids = [int(value) for value in result.output.split()]
            target_gid = prepared.target_identity[-1]
            verified = bool(gids) and (target_gid in gids) == (action != "member-remove")
            observed = "GID · " + result.output.strip()
        else:
            result = run_result(*prepared.verify, allowed_codes=(0, 2))
            target = prepared.verify[-1]
            if action.endswith("-delete"):
                verified = result.returncode == 2 and not result.output.strip()
                observed = f"{target} · 항목 없음" if verified else f"{target} · 제거 미확인"
            else:
                fields = result.output.strip().split(":")
                verified = (result.returncode == 0 and len(fields) >= 4 and fields[0] == target
                            and fields[2].isdigit() and int(fields[2]) in regular_range("UID" if action == "user-add" else "GID"))
                if action == "group-rename":
                    verified = verified and int(fields[2]) == prepared.target_identity[0]
                    old = run_result("getent", "group", name, allowed_codes=(0, 2))
                    verified = verified and old.returncode == 2 and not old.output.strip()
                # Never put an entire passwd or group entry into an audit record.
                observed = f"{target} · {'UID' if action == 'user-add' else 'GID'} {fields[2]}" if verified else "계정·그룹 확인 불가"
    except (ReadError, ValueError, OSError) as exc:
        outcome = "결과 미확인 · 변경 후 시스템 상태를 조회할 수 없습니다."
        return outcome, {"verified": False, "returncode": getattr(exc, "returncode", None), "output": outcome}
    outcome = "실제 변경 완료 · " + observed if verified else "결과 미확인 · 요청한 상태와 조회 결과가 다릅니다."
    return outcome, {"output": observed[:1024], "returncode": result.returncode, "verified": verified}


def verify_service(prepared):
    expected = {"stop": "inactive", "enable": "enabled", "disable": "disabled"}.get(prepared.args[1], "active")
    unit = prepared.verify[-1]
    try:
        result = run_result(*prepared.verify)
    except ReadError as exc:
        verification = {"output": str(exc), "returncode": exc.returncode, "verified": False}
        return "결과 미확인 · 서비스 상태를 조회할 수 없습니다.", verification
    state = result.output.strip()
    verification = {"output": state, "returncode": result.returncode, "verified": state == expected, "unit": unit}
    if state != expected:
        outcome = f"결과 미확인 · 기대 상태 {expected}, 관측 상태 {state or '알 수 없음'}"
        if prepared.helper[0] in MODULE_ACTIONS["services"] and expected in ("active", "inactive"):
            outcome = attach_failure(verification, unit, outcome)
        return outcome, verification
    if prepared.helper[0] not in READY_ACTIONS:
        return f"실제 변경 완료 · 서비스 상태 {state}", verification
    try:
        before = service_status(unit)
        if prepared.ready_port is None:
            final, elapsed = settle(unit, before)
            ready = None
        else:
            ready = wait_for_port(prepared.ready_port, alive=lambda: service_status(unit)["ActiveState"] == "active")
            final, elapsed = service_status(unit), ready["ms"]
    except ReadError:
        verification["verified"] = False
        return "결과 미확인 · 시작 후 서비스 상태를 다시 조회할 수 없습니다.", verification
    restarted = final["NRestarts"] != before["NRestarts"]
    verification["stability"] = {"observed_ms": elapsed, "final": final["ActiveState"], "restarted": restarted}
    if final["ActiveState"] != "active" or restarted:
        verification["verified"] = False
        if ready is not None:
            verification["readiness"] = dict(ready, checked=True)
        outcome = f"결과 미확인 · active였던 서비스가 {elapsed / 1000:.1f}초 안에 {'자동 재시작됨' if restarted else final['ActiveState'] + '로 바뀜'}"
        return attach_failure(verification, unit, outcome, final), verification
    if ready is None:
        verification["readiness"] = {"checked": False}
        return (f"실제 변경 완료 · 서비스 상태 {state} · {SETTLE_SECONDS:g}초 동안 유지 · 요청 응답 준비는 확인하지 않음",
                verification)
    address = f"{READY_HOST}:{ready['port']}"
    refused = f"거부 {ready['refused']}회" + (f", 기타 오류 {ready['other_errors']}회" if ready["other_errors"] else "")
    verification["readiness"] = dict(ready, checked=True)
    verification["verified"] = ready["accepted"]
    if ready["accepted"]:
        summary = f"{address} 연결 수락 · {ready['ms'] / 1000:.1f}초 · {refused}"
        outcome = f"실제 변경 완료 · 서비스 상태 {state} · {summary}"
    else:
        summary = f"{address} {ready['timeout_s']:g}초 안에 연결 수락 없음 · {refused}"
        outcome = f"결과 미확인 · 서비스 상태 {state}, {summary}"
    verification["output"] = f"{state} · {summary}"
    return outcome, verification


def attach_failure(verification, unit, outcome, status=None):
    try:
        status = status or service_status(unit)
    except ReadError:
        return outcome
    verification["failure"] = {key: status[key] for key in STATUS_PROPERTIES}
    summary = failure_summary(status)
    verification["output"] = summary
    return f"{outcome} · {summary}"
