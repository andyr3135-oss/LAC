"""Validate and execute the console's supported system changes."""
import grp
import ipaddress
import os
import pwd
import re
import shlex
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from core import files, privilege, process_control, basic_controls
from core.activity import observe
from core.files import owned_file
from core.system import ACCOUNT_COLUMNS, ReadError, accounts, groups, run, run_result, table

NMCLI = "/usr/bin/nmcli"
SYSTEMCTL = "/usr/bin/systemctl"
MANAGED_PACKAGES = ("btop", "htop", "iotop", "jq", "ncdu", "rsync", "sysstat", "tmux", "tree", "unzip", "zip")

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
    "path": ("홈 디렉터리 기준 상대 경로", "문서/example.txt"),
    "new_name": ("새 이름", "example.txt"),
    "mode": ("권한 (8진수 3자리)", "640"),
    "package": ("패키지", ""),
}

ACTIONS = {
    **basic_controls.ACTIONS,
    "process-term": ("프로세스 종료 요청", ("pid",)),
    "user-add": ("사용자 추가", ("user",)),
    "user-delete": ("사용자 제거", ("user",)),
    "group-add": ("그룹 추가", ("group",)),
    "group-rename": ("그룹 이름 변경", ("group", "new_group")),
    "group-delete": ("그룹 제거", ("group",)),
    "member-add": ("보조 그룹에 사용자 추가", ("user", "group")),
    "member-remove": ("보조 그룹에서 사용자 제거", ("user", "group")),
    "primary-group": ("사용자의 기본 그룹 변경", ("user", "group")),
    "permissions": ("파일·디렉터리 권한 변경", ("path", "mode")),
    "file-rename": ("파일·폴더 이름 변경", ("path", "new_name")),
    "file-delete": ("파일·빈 폴더 삭제", ("path",)),
    "network-static": ("연결 프로필에 고정 IPv4 저장", ("profile", "address", "gateway")),
    "network-dhcp": ("연결 프로필을 DHCP로 변경", ("profile",)),
    "network-activate": ("연결 프로필 활성화", ("profile",)),
    "service-enable": ("부팅 시 자동 시작 설정", ("unit",)),
    "service-disable": ("부팅 시 자동 시작 해제", ("unit",)),
    "service-reload": ("서비스 설정 다시 읽기", ("unit",)),
    "service-start": ("서비스 시작", ("unit",)),
    "service-stop": ("서비스 중지", ("unit",)),
    "service-restart": ("서비스 재시작", ("unit",)),
    "package-install": ("패키지 설치", ("package",)),
    "package-remove": ("패키지 제거", ("package",)),
}
HIGH_RISK = {"power-now", "reboot-now", "power-off", "power-reboot", "user-lock", "user-unlock",
             "file-owner", "file-edit", "network-activate", "network-static", "network-dhcp", "disk-unmount",
             "process-term", "file-delete", "member-remove", "user-delete", "group-delete", "package-remove",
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

    @property
    def command(self):
        return shlex.join(self.args)

    @property
    def verification(self):
        return shlex.join(self.verify)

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
            if int(uid) in uid_range and (action not in ("user-delete", "user-lock", "user-unlock") or int(uid) != os.geteuid())
        )
    if "group" in fields and action != "group-add":
        gid_range = regular_range("GID") if action in ("group-delete", "group-rename", "file-owner") else None
        group_records = groups()
        options["group"] = sorted(
            (name, f"{name} · GID {gid}") for name, gid, _ in group_records
            if gid_range is None or int(gid) in gid_range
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
    if "/" not in values["address"]:
        raise ValueError("IPv4 주소에 /24와 같은 프리픽스를 포함하세요.")
    try:
        address = str(ipaddress.IPv4Interface(values["address"]))
        gateway = str(ipaddress.IPv4Address(values["gateway"])) if values["gateway"] else ""
    except ValueError as exc:
        raise ValueError("IPv4 주소, 프리픽스, 게이트웨이를 확인하세요.") from exc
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
    if action in MODULE_ACTIONS["services"]:
        unit = values["unit"]
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.@:-]{0,119}\.service", unit):
            raise ValueError("서비스 이름을 name.service 형식으로 입력하세요.")
        if action in ("service-enable", "service-disable"):
            current = run(SYSTEMCTL, "show", "--property=UnitFileState", "--value", unit).strip()
            if current not in ("enabled", "disabled"):
                raise ValueError("자동 시작은 enabled 또는 disabled 상태의 서비스만 변경할 수 있습니다.")
            if (current == "enabled") == (action == "service-enable"):
                raise ValueError("이미 요청한 자동 시작 상태입니다.")
            return Plan((SYSTEMCTL, action.removeprefix("service-"), unit),
                        (SYSTEMCTL, "show", "--property=UnitFileState", "--value", unit),
                        "부팅 시 자동 시작 설정을 변경합니다. 현재 실행 상태는 유지됩니다.")
        return Plan((SYSTEMCTL, action.removeprefix("service-"), unit),
                    (SYSTEMCTL, "show", "--property=ActiveState", "--value", unit))
    if action in ("package-install", "package-remove"):
        package = values.get("package")
        if package not in MANAGED_PACKAGES:
            raise ValueError("목록에서 패키지를 선택하세요.")
        verification = ("/usr/bin/apt-cache", "policy", package)
        if action == "package-install":
            return Plan(("/usr/bin/apt-get", "--yes", "--no-remove", "--no-install-recommends",
                         "install", "--", package), verification,
                        "호스트의 APT 저장소에서 패키지와 필수 의존성을 설치합니다.")
        return Plan(("/usr/bin/dpkg", "--remove", "--", package), verification,
                    "선택한 패키지만 제거 요청합니다. 다른 패키지가 사용 중이면 dpkg가 거부할 수 있습니다.")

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

    user = identity_name(values["user"]) if "user" in values else None
    name = identity_name(values["group"]) if "group" in values else None
    if action == "user-add":
        return Plan(("/usr/sbin/useradd", "--create-home", "--user-group", "--shell", "/bin/bash", user),
                    ("getent", "passwd", user), "홈을 생성합니다. 비밀번호 로그인은 초기 상태에서 잠겨 있습니다.")
    person = account(user) if user is not None else None
    if action == "user-delete":
        if person.pw_uid == os.geteuid():
            raise ValueError("현재 콘솔을 실행 중인 계정은 제거할 수 없습니다.")
        return Plan(("/usr/sbin/userdel", user), ("getent", "passwd", user),
                    "계정을 제거합니다. 홈 디렉터리와 파일은 보존합니다.")
    if action == "group-add":
        return Plan(("/usr/sbin/groupadd", name), ("getent", "group", name))

    target_group = group(name)
    if action in ("group-rename", "group-delete"):
        if target_group.gr_gid not in regular_range("GID"):
            raise ValueError("시스템 그룹은 이름을 바꾸거나 제거할 수 없습니다.")
        if action == "group-rename":
            new_name = identity_name(values["new_group"])
            return Plan(("/usr/sbin/groupmod", "--new-name", new_name, name), ("getent", "group", new_name))
        return Plan(("/usr/sbin/groupdel", name), ("getent", "group", name),
                    "다른 사용자의 기본 그룹인 경우 Linux에서 제거를 거부합니다.")

    if action in ("member-add", "member-remove") and person.pw_gid == target_group.gr_gid:
        raise ValueError("이 사용자의 기본 그룹입니다. 기본 그룹 변경 메뉴를 사용하세요.")
    commands = {
        "member-add": ("/usr/sbin/usermod", "--append", "--groups", name, user),
        "member-remove": ("/usr/bin/gpasswd", "--delete", user, name),
        "primary-group": ("/usr/sbin/usermod", "--gid", name, user),
    }
    return Plan(commands[action], ("id", user),
                "그룹 권한이 바뀝니다. 로그인 중인 세션에는 다시 로그인해야 반영될 수 있습니다.")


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
        if not privilege.available(prepared.args[0]):
            return "실패 · 관리자 인증 도구 또는 대상 명령을 실행할 수 없습니다."
        try:
            run(privilege.PKEXEC, "--disable-internal-agent", *prepared.args, timeout=privilege.AUTH_TIMEOUT)
        except ReadError as exc:
            return privilege.failure(exc)
        if prepared.args[0] in ("/usr/bin/apt-get", "/usr/bin/dpkg"):
            try:
                output = run("/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status} ${Version}\n",
                             "--", prepared.args[-1], allowed_codes=(0, 1))
            except ReadError:
                return "결과 미확인 · 패키지 변경 명령은 완료됐지만 설치 상태를 조회하지 못했습니다."
            status, _, version = output.strip().partition(" ")
            if (status == "installed") != (prepared.args[0] == "/usr/bin/apt-get"):
                return "결과 미확인 · 패키지 변경 후 설치 상태가 예상과 다릅니다."
            return f"실제 변경 완료 · {'설치 버전 ' + version if status == 'installed' else '설치되지 않음'}"
    return "실제 변경 완료 · 아래 명령으로 결과를 확인하세요."


def verify_service(prepared):
    expected = {"stop": "inactive", "enable": "enabled", "disable": "disabled"}.get(prepared.args[1], "active")
    try:
        result = run_result(*prepared.verify)
        state = result.output.strip()
        verification = {"output": state, "returncode": result.returncode, "verified": state == expected}
        outcome = (f"실제 변경 완료 · 서비스 상태 {state}" if state == expected
                   else f"결과 미확인 · 기대 상태 {expected}, 관측 상태 {state or '알 수 없음'}")
    except ReadError as exc:
        verification = {"output": str(exc), "returncode": exc.returncode, "verified": False}
        outcome = "결과 미확인 · 서비스 상태를 조회할 수 없습니다."
    return outcome, verification
