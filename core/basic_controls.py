"""Plans, non-privileged readback and the boundary to the installed helper."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
from datetime import datetime

from core import files, privilege
from core.lac_admin import (ADMIN_FIELDS, HELPER, JOBS, STATE, APT, SHUTDOWN, PASSWD, CHPASSWD, CHAGE, WEEKDAYS,
                            calendar, minutes, once, repeat_units)
from core.system import run, ReadError

UDISKS = "/usr/bin/udisksctl"
FIELDS = {"delay": ("지금부터 몇 분 후 (1~1440)", "10"), "device": ("파티션", "sdb1"),
          "upgrade": ("설치된 패키지 이름", "패키지 이름"), "job": ("예약 작업", ""),
          "revision": ("편집 기준", ""), "content": ("텍스트 내용", ""),
          "when": ("실행 시각 (다음 24시간 안)", ""), "day": ("반복 요일", ""), "at": ("실행 시각", "03:00")}
ACTIONS = {
    "user-lock": ("비밀번호 로그인 잠금", ("user",)),
    "user-unlock": ("비밀번호 로그인 잠금 해제", ("user",)),
    "user-password": ("비밀번호 재설정 · 다음 로그인 때 변경", ("user",)),
    "file-owner": ("파일 소유자·그룹 변경", ("path", "user", "group")),
    "file-edit": ("텍스트 파일 편집", ("path", "revision", "content")),
    "power-now": ("지금 종료", ()),
    "reboot-now": ("지금 재부팅", ()),
    "power-off": ("시스템 종료 예약", ("delay",)),
    "power-reboot": ("재부팅 예약", ("delay",)),
    "power-cancel": ("전원 예약 취소", ()),
    "disk-mount": ("읽기 전용 마운트", ("device",)),
    "disk-unmount": ("마운트 해제", ("device",)),
    "package-upgrade": ("패키지 업데이트", ("upgrade",)),
    "job-add": ("정해진 작업 · 몇 분 후 1회", ("job", "delay")),
    "job-at": ("정해진 작업 · 지정 시각 1회", ("job", "when")),
    "job-cancel": ("1회 예약 취소", ("job",)),
    "job-repeat": ("정해진 작업 · 매일/매주 반복", ("job", "day", "at")),
    "job-repeat-cancel": ("반복 예약 해제", ("job",)),
    "keep": ("변경 유지", ()), "restore": ("즉시 복구", ()),
}
LABELS = {"refresh": "패키지 목록 갱신", "download": "업데이트 파일 다운로드", "reboot": "시스템 재부팅"}
NOTES = {"refresh": "패키지를 설치하지 않습니다.", "download": "파일만 내려받고 설치하지 않습니다.",
         "reboot": "실행 시각에 호스트가 재부팅되어 연결과 저장하지 않은 작업이 사라집니다. 꺼져 있던 동안 놓친 재부팅은 실행하지 않습니다."}
DAYS = {"daily": "매일", **dict(zip(WEEKDAYS, ("매주 월요일", "매주 화요일", "매주 수요일", "매주 목요일",
                                               "매주 금요일", "매주 토요일", "매주 일요일")))}
SHORTCUTS = {"storage": ("disk-mount", "disk-unmount"),
             "packages": ("package-upgrade", "job-at", "job-repeat"),
             "network": ("network-dhcp", "network-activate"),
             "manage": ("power-now", "reboot-now", "power-off", "power-reboot", "power-cancel",
                        "job-add", "job-at", "job-repeat", "job-cancel", "job-repeat-cancel")}
GUARDED = ("network-static", "network-dhcp", "network-activate")
# Actions added after the first helper release; an older installed copy would reject them.
CURRENT_ONLY = {"user-password", "job-at", "job-repeat", "job-repeat-cancel"}
ADMIN = (set(ACTIONS) | set(GUARDED) | set(ADMIN_FIELDS)) - {"disk-mount", "disk-unmount", "file-edit"}


def installed():
    try:
        return privilege.available(HELPER) and all(
            not p.is_symlink() and p.stat().st_uid == 0 and not p.stat().st_mode & 0o022
            for p in (Path(HELPER), *Path(HELPER).parents))
    except OSError:
        return False


def current_helper():
    try:
        return installed() and Path(HELPER).read_bytes() == Path(__file__).with_name("lac_admin.py").read_bytes()
    except OSError:
        return False


def helper_ready(action):
    return current_helper() if action in ADMIN_FIELDS or action in GUARDED or action in CURRENT_ONLY else installed()


def pending():
    try:
        data = json.loads((STATE / "summary").read_text())
        return {"kind": data["kind"], "ticket": data["ticket"],
                "until": datetime.fromtimestamp(data["deadline"]).strftime("%H:%M:%S")}
    except (OSError, ValueError, KeyError):
        return None


def schedules():
    power = Path("/run/systemd/shutdown/scheduled")
    try:
        details = dict(line.split("=", 1) for line in power.read_text().splitlines() if "=" in line)
        label = {"poweroff": "종료", "reboot": "재부팅"}.get(details["MODE"], "전원 작업")
        status = label + " · " + datetime.fromtimestamp(int(details["USEC"]) / 1e6).strftime("%m-%d %H:%M")
    except FileNotFoundError:
        status = "예약 없음"
    except (KeyError, ValueError, OSError):
        status = "조회 불가"
    try:
        jobs = scheduled_jobs()
        jobs = " · ".join(jobs) or "예약 없음"
    except (ReadError, ValueError):
        jobs = "조회 불가"
    return status, jobs


def scheduled_jobs():
    """One readable line per LAC timer: what runs, how often, and the next start."""
    data = json.loads(run("/usr/bin/systemctl", "list-timers", "--all", "--output=json", "--no-pager",
                          "lac-job-*.timer", "lac-repeat-*.timer") or "[]")
    lines = []
    for item in data:
        match = re.fullmatch(r"lac-(job|repeat)-([a-z]+)\.timer", item.get("unit") or "")
        if not match or match[2] not in LABELS:
            continue
        upcoming = item.get("next")
        when = datetime.fromtimestamp(upcoming / 1e6).strftime("%m-%d %H:%M") if upcoming else "다음 실행 없음"
        lines.append(f'{LABELS[match[2]]} · {"반복" if match[1] == "repeat" else "1회"} · {when}')
    return lines


def read_text(path):
    files.validate_path(path)
    with files.owned_file(path) as (fd, info):
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o7000:
            raise ValueError("특수 권한이나 하드 링크가 없는 일반 파일만 편집할 수 있습니다.")
        with open(f"/proc/self/fd/{fd}", "rb") as source:
            raw = source.read(16385)
            if os.listxattr(source.fileno()):
                raise ValueError("확장 속성이 있는 파일은 편집할 수 없습니다.")
        if len(raw) > 16384 or b"\0" in raw:
            raise ValueError("16 KiB 이하의 UTF-8 텍스트를 선택하세요.")
        try:
            text = raw.decode()
        except UnicodeError:
            raise ValueError("UTF-8 텍스트만 편집할 수 있습니다.") from None
        identity = (info.st_dev, info.st_ino, info.st_ctime_ns, hashlib.sha256(raw).hexdigest())
        return text, hashlib.sha256(repr(identity).encode()).hexdigest(), info


def save_text(path, revision, content):
    _, version, info = read_text(path)
    if version != revision:
        raise ValueError("편집 중 파일이 바뀌었습니다. 다시 여세요.")
    parent, _, name = path.rpartition("/")
    temp = ".lac-" + secrets.token_hex(16)
    with files.directory(parent) as folder:
        fd = os.open(temp, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600, dir_fd=folder)
        try:
            with os.fdopen(fd, "wb") as target:
                target.write(content.encode())
                target.flush()
                os.fchown(fd, -1, info.st_gid)
                os.fchmod(fd, stat.S_IMODE(info.st_mode))
                os.fsync(fd)
            current = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if (current.st_dev, current.st_ino, current.st_ctime_ns) != (info.st_dev, info.st_ino, info.st_ctime_ns):
                raise ValueError("편집 중 대상이 바뀌었습니다.")
            os.replace(temp, name, src_dir_fd=folder, dst_dir_fd=folder)
        finally:
            try:
                os.unlink(temp, dir_fd=folder)
            except FileNotFoundError:
                pass
    return read_text(path)[0] == content


def mount_paths(device):
    return [path for path in device["mountpoints"] or [] if path]


def disk_available(device, action):
    paths = mount_paths(device)
    if action == "disk-mount":
        return not paths
    return action == "disk-unmount" and len(paths) == 1 and paths[0].startswith(("/media/", "/run/media/"))


def partitions():
    """Exclude the entire OS disk, including siblings of an LVM or encrypted root."""
    data = run("/usr/bin/lsblk", "--json", "--tree", "-o", "NAME,TYPE,FSTYPE,MOUNTPOINTS,MAJ:MIN,UUID")

    def mounts(node):
        yield from mount_paths(node)
        for child in node.get("children", []):
            yield from mounts(child)

    found_root = False
    available = {}
    for disk in json.loads(data)["blockdevices"]:
        paths = set(mounts(disk))
        if "/" in paths:
            found_root = True
        if disk["type"] != "disk" or any(not p.startswith(("/media/", "/run/media/")) for p in paths):
            continue
        for part in disk.get("children", []):
            if (part["type"] == "part" and not part.get("children") and part["uuid"]
                    and part["fstype"] in ("ext2", "ext3", "ext4", "vfat", "exfat", "ntfs", "xfs", "btrfs")
                    and re.fullmatch("[a-zA-Z0-9_-]+", part["name"])):
                available[part["name"]] = part
    if not found_root:
        raise ValueError("시스템 디스크를 식별할 수 없어 마운트 작업을 중단했습니다.")
    return available


def plan(action, v):
    from core.management import Plan, account, identity_name, group, regular_range
    if action in ("user-lock", "user-unlock"):
        user = account(identity_name(v["user"]))
        if user.pw_uid == os.geteuid():
            raise ValueError("콘솔 실행 계정은 변경할 수 없습니다.")
        args = (PASSWD, "-l" if action == "user-lock" else "-u", user.pw_name)
        return Plan(args, (PASSWD, "-S", user.pw_name), "비밀번호 로그인만 변경합니다. 기존 세션과 SSH 키는 유지됩니다.",
                    (user.pw_uid,), (action, user.pw_name, str(user.pw_uid)))
    if action == "user-password":
        user = account(identity_name(v["user"]))
        if user.pw_uid == os.geteuid():
            raise ValueError("콘솔 실행 계정은 변경할 수 없습니다.")
        if user.pw_uid not in regular_range("UID"):
            raise ValueError("일반 사용자 계정만 선택할 수 있습니다.")
        return Plan((CHPASSWD,), (CHAGE, "-l", user.pw_name),
                    "새 비밀번호는 다음 단계에서 입력합니다. 표준 입력으로 chpasswd에 전달하고 chage -d 0으로 다음 로그인 때 변경을 요구합니다. "
                    "잠긴 계정은 잠금이 풀립니다. 기존 세션과 SSH 키 로그인은 유지됩니다. 비밀번호는 감사 기록과 실행 기록에 남기지 않습니다.",
                    (user.pw_uid,), (action, user.pw_name, str(user.pw_uid)))
    if action == "file-owner":
        user, team = account(identity_name(v["user"])), group(identity_name(v["group"]))
        if team.gr_gid not in regular_range("GID"):
            raise ValueError("일반 그룹을 선택하세요.")
        files.validate_path(v["path"])
        with files.owned_file(v["path"]) as (_, info):
            if info.st_mode & 0o6000 or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1):
                raise ValueError("특수 권한 또는 하드 링크가 있는 대상은 변경할 수 없습니다.")
            key = (info.st_dev, info.st_ino, info.st_ctime_ns)
        return Plan(("chown", user.pw_name + ":" + team.gr_name, "--", v["path"]), ("stat", "--", v["path"]),
                    f"현재 UID {info.st_uid} · GID {info.st_gid}. 소유권을 넘기면 편집 권한을 잃을 수 있습니다.",
                    key, (action, v["path"], *map(str, key), user.pw_name, team.gr_name))
    if action == "file-edit":
        before, version, _ = read_text(v["path"])
        content = v["content"].replace("\r\n", "\n")
        if v["revision"] != version or len(content.encode()) > 16384 or "\0" in content or content == before:
            raise ValueError("변경 내용과 파일 버전을 확인하세요. 최대 16 KiB입니다.")
        return Plan(("tee", "--", v["path"]), ("stat", "--", v["path"]),
                    f"UTF-8 · {len(before.encode())} → {len(content.encode())}바이트. 기존 내용을 교체합니다.",
                    (version, hashlib.sha256(content.encode()).hexdigest()))
    if action in ("power-now", "reboot-now"):
        return Plan(("systemctl", "--no-block", "poweroff" if action == "power-now" else "reboot"),
                    ("uptime", "-s"), "즉시 연결이 끊깁니다. 저장하지 않은 작업은 사라질 수 있습니다.",
                    None, (action,))
    if action.startswith("power-"):
        if action == "power-cancel":
            args = ("-c",)
        else:
            args = ("-P" if action == "power-off" else "-r", "+" + minutes(v["delay"]))
        return Plan((SHUTDOWN, *args), ("shutdown", "--show"), "호스트 전체에 적용됩니다. 작업을 저장하세요. 취소는 기존 전원 예약에도 적용됩니다.",
                    None, (action, *([args[1][1:]] if len(args) > 1 else [])))
    if action.startswith("disk-"):
        name = v["device"]
        d = partitions().get(name)
        if not d:
            raise ValueError("사용 가능한 파티션을 선택하세요.")
        mounts = mount_paths(d)
        mount = action == "disk-mount"
        if not disk_available(d, action):
            raise ValueError("미사용 파티션만 연결하고 미디어 경로의 단일 마운트만 해제할 수 있습니다.")
        args = (UDISKS, "mount" if mount else "unmount", "-b", "/dev/" + name)
        return Plan(args + (("-o", "ro,nosuid,nodev,noexec") if mount else ()),
                    ("lsblk", "-o", "NAME,MOUNTPOINTS", "/dev/" + name), "UDisks 권한 정책을 사용합니다. 포맷하지 않습니다.",
                    (d["maj:min"], d["uuid"], *mounts))
    if action == "package-upgrade":
        name = v["upgrade"]
        if not re.fullmatch("[a-z0-9][a-z0-9+.-]{1,100}", name):
            raise ValueError("설치된 패키지 이름을 확인하세요.")
        policy = run("/usr/bin/apt-cache", "policy", "--", name)
        match = re.search(r"Installed: (\S+)\s+Candidate: (\S+)", policy)
        if not match or "(none)" in match.groups() or match[1] == match[2]:
            raise ValueError("설치된 패키지의 새 후보 버전이 없습니다. 목록을 갱신하세요.")
        run("/usr/bin/dpkg", "--compare-versions", match[2], "gt", match[1])
        args = (APT, "--only-upgrade", "--no-remove", "--yes", "install", "--", name + "=" + match[2])
        simulation = run(APT, "-s", *args[1:], timeout=20)
        changes = [line.split()[1] for line in simulation.splitlines() if line.startswith("Inst ")]
        return Plan(args, ("dpkg-query", "-W", name), f"{match[1]} → {match[2]} · 변경 예정 {len(changes)}개 · " + ", ".join(changes[:15]),
                    (hashlib.sha256(simulation.encode()).hexdigest(),), (action, name, match[2]))
    if action.startswith("job-"):
        job = v["job"]
        if job not in JOBS:
            raise ValueError("예약 작업을 선택하세요.")
        command = " ".join(JOBS[job])
        if action.startswith("job-repeat"):
            name, (service, timer) = repeat_units(job)
            verify = ("systemctl", "list-timers", name + ".timer")
            if action == "job-repeat-cancel":
                if not timer.exists():
                    raise ValueError("해제할 반복 예약이 없습니다.")
                return Plan(("systemctl", "disable", "--now", name + ".timer"), verify,
                            f"반복 예약과 단위 파일 {service.name}, {timer.name}을 삭제합니다.", None, (action, job))
            if timer.exists() or service.exists():
                raise ValueError("이 작업의 반복 예약이 이미 있습니다. 먼저 해제하세요.")
            rule = calendar(v["day"], v["at"])
            return Plan(("systemctl", "enable", "--now", name + ".timer"), verify,
                        f"{DAYS[v['day']]} {v['at']} · OnCalendar={rule} · 실행: {command}. "
                        f"{timer.parent}에 단위 파일 두 개를 만들고 재부팅 후에도 유지됩니다. {NOTES[job]}",
                        None, (action, job, v["day"], v["at"]))
        unit = "lac-job-" + job
        verify = ("systemctl", "list-timers", unit + ".timer")
        if action == "job-cancel":
            return Plan(("systemctl", "stop", unit + ".timer"), verify, "실행 전의 1회 예약만 취소합니다.", None, (action, job))
        if action == "job-at":
            stamp = once(v["when"].replace("T", " "))
            return Plan(("systemd-run", "--unit=" + unit, "--on-calendar=" + stamp + ":00", *JOBS[job]), verify,
                        f"{stamp} 1회 · 실행: {command}. 재부팅 시 사라집니다. {NOTES[job]}", None, (action, job, stamp))
        delay = minutes(v["delay"])
        return Plan(("systemd-run", "--unit=" + unit, "--on-active=" + delay + "min", *JOBS[job]),
                    verify, f"{delay}분 후 1회 · 실행: {command}. 재부팅 시 사라집니다. {NOTES[job]}", None, (action, job, delay))
    if action in ("keep", "restore"):
        item = pending()
        if not item:
            raise ValueError("대기 중인 변경이 없습니다.")
        return Plan((HELPER, action, item["ticket"]), ("systemctl", "list-timers", "lac-revert-*"),
                    f'{item["kind"]} · {item["until"]}까지 유지 또는 복구를 확인하세요.',
                    (item["ticket"], item["kind"]), (action, item["ticket"]))
    raise ValueError("지원하지 않는 작업입니다.")


def execute(prepared, values):
    if prepared.args[0] == "tee":
        if save_text(values["path"], values["revision"], values["content"].replace("\r\n", "\n")):
            return "실제 변경 완료 · 저장한 내용 일치"
    elif prepared.args[0] == UDISKS:
        try:
            run(*prepared.args, timeout=75)
        except ReadError as exc:
            if exc.state in ("timeout", "limit"):
                return "결과 미확인 · UDisks 응답을 확인하지 못했습니다. 마운트 상태를 다시 조회하세요."
            if "org.freedesktop.UDisks2.Error.NotAuthorized" in exc.diagnostic:
                return "실패 · UDisks 승인을 받지 못했습니다. 로그인 세션의 PolicyKit 인증 창을 확인하세요."
            if "org.freedesktop.UDisks2.Error.DeviceBusy" in exc.diagnostic:
                return "실패 · 파티션을 사용 중입니다. 열린 파일과 폴더를 닫은 뒤 다시 시도하세요."
            raise
        try:
            disk = partitions().get(values["device"])
        except (ReadError, ValueError):
            return "결과 미확인 · 변경 후 파티션 상태를 조회할 수 없습니다."
        if disk and (disk["maj:min"], disk["uuid"]) == prepared.target_identity[:2]:
            mounted = mount_paths(disk)
            if prepared.args[1] == "unmount" and not mounted:
                return "실제 변경 완료 · 마운트 해제 확인"
            if (prepared.args[1] == "mount" and len(mounted) == 1
                    and mounted[0].startswith(("/media/", "/run/media/"))):
                try:
                    result = run("/usr/bin/findmnt", "-n", "-o", "MAJ:MIN,OPTIONS", "--mountpoint", mounted[0])
                except ReadError:
                    return "결과 미확인 · 연결 후 마운트 옵션을 조회할 수 없습니다."
                fields = result.split()
                if (len(fields) == 2 and fields[0] == disk["maj:min"]
                        and {"ro", "nosuid", "nodev", "noexec"} <= set(fields[1].split(","))):
                    return "실제 변경 완료 · 읽기 전용 연결 확인"
    else:
        action = prepared.helper[0]
        if not helper_ready(action):
            return "실패 · 전용 권한 도구 설치 상태를 확인하세요."
        secret = None
        if action == "user-password":
            # The password travels through a pipe; argv is visible to every local process.
            secret, writer = os.pipe()
            os.write(writer, (values["password"] + "\n").encode())
            os.close(writer)
        try:
            output = run(privilege.PKEXEC, "--disable-internal-agent", HELPER, *prepared.helper,
                         timeout=980 if action.startswith("package-") else 180 if action in ADMIN_FIELDS else 120,
                         **({} if secret is None else {"stdin": secret}))
        except ReadError as exc:
            if action == "user-password" and exc.returncode == 3:
                return "실패 · 시스템 비밀번호 정책이 새 비밀번호를 거부했습니다. 더 길거나 덜 단순한 비밀번호를 사용하세요."
            return privilege.failure(exc)
        finally:
            if secret is not None:
                os.close(secret)
        if action in ADMIN_FIELDS and output.strip() == "executed":
            return "명령 실행 완료 · 변경 결과 확인 대기"
        if action not in ADMIN_FIELDS and output.strip() == "verified":
            if prepared.helper[0] in ("power-now", "reboot-now"):
                return "결과 미확인 · 전원 작업 요청을 전달했습니다. 호스트에서 확인하세요."
            if prepared.helper[0] in GUARDED:
                return "결과 미확인 · 임시 적용됨. 3분 내에 변경 유지를 확인하세요."
            if prepared.helper[0] == "user-password":
                return "실제 변경 완료 · 새 비밀번호 저장과 다음 로그인 때 변경 요구 확인"
            return "실제 변경 완료 · 대상 상태 확인"
    return "결과 미확인 · 대상을 다시 조회하세요."
