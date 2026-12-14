"""Run fixed Ubuntu practice tasks against temporary files or explicit local services."""
import fcntl
import os
import re
import secrets
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import Callable, Mapping

from core.system import ReadError, run

TEXT_LIMIT = 240
PASSWORD_LIMIT = 64
OUTPUT_LIMIT = 12_000
ARTIFACT_LIMIT = 256 * 1024
PACKAGE_NAME = re.compile(r"[a-z0-9][a-z0-9+.-]{0,63}", re.ASCII)
CRON = "/usr/bin/crontab"
CRON_TAG = "# LAC_PRACTICE_CRON"
CRON_INTERVALS = ("1", "5", "10", "15", "30")


class VerificationError(Exception):
    """A real operation ran, but the expected readback could not be verified."""


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = "text"
    default: str = ""
    choices: tuple[tuple[str, str], ...] = ()
    limit: int = 0


@dataclass(frozen=True)
class Exercise:
    key: str
    label: str
    instructions: str
    perform: Callable[["Practice", Mapping[str, str]], str]
    fields: tuple[Field, ...] = ()
    confirm: str = ""


@dataclass
class Practice:
    workspace: Path
    state_directory: Path
    steps: list[tuple[str, str]] = field(default_factory=list)
    artifact: tuple[str, bytes] | None = None

    def command(self, *args, **options):
        label = shlex.join(args)
        try:
            output = run(*args, cwd=self.workspace, **options)
        except ReadError as exc:
            # Diagnostics may include host details. Preserve the identified state and exit code.
            self.steps.append((label, str(exc)))
            raise
        self.steps.append((label, output[:OUTPUT_LIMIT].strip() or "명령이 완료됐습니다."))
        return output

    def sample(self, values, name="sample.txt"):
        data = values.get("text", "") or "Linux Administration Center 실습 파일\n"
        if len(data) > TEXT_LIMIT:
            raise ValueError(f"실습 내용은 {TEXT_LIMIT}자 이내로 입력하세요.")
        path = self.workspace / name
        path.write_text(data, encoding="utf-8")
        return path

    def save(self, name):
        path = self.workspace / name
        if path.stat().st_size > ARTIFACT_LIMIT:
            raise ValueError("결과 파일이 이 실습의 다운로드 한도를 초과했습니다.")
        self.artifact = (name, path.read_bytes())


@dataclass(frozen=True)
class Result:
    message: str
    steps: list[tuple[str, str]]
    artifact: tuple[str, bytes] | None = None
    failed: bool = False


def perform(exercise, values, state_directory):
    if exercise.confirm and values.get("confirm") != "yes":
        raise ValueError("변경 대상과 영향을 확인한 뒤 실행하세요.")
    with TemporaryDirectory(prefix="lac-practice-") as workspace:
        practice = Practice(Path(workspace), state_directory)
        try:
            message = exercise.perform(practice, values)
        except (ReadError, OSError, VerificationError) as exc:
            detail = "실습 디렉터리 또는 시스템 데이터에 접근할 수 없습니다." if isinstance(exc, OSError) else str(exc)
            if isinstance(exc, ReadError) and exc.source == "gpg" and "agent" in exc.diagnostic.lower():
                detail = "GPG 에이전트에 연결할 수 없습니다. Ubuntu 로그인 환경에서 GPG 에이전트 상태를 확인하세요."
            return Result(detail, practice.steps, failed=True)
        return Result(message, practice.steps, practice.artifact)


def permissions(practice, values):
    mode = values.get("mode", "")
    if not re.fullmatch(r"[0-7]{3}", mode):
        raise ValueError("권한은 8진수 3자리로 입력하세요. 예: 640")
    practice.sample(values)
    stat_command = ("stat", "-c", "권한 %a (%A) · 소유자 %U · 그룹 %G · %n", "--", "sample.txt")
    practice.command(*stat_command)
    practice.command("chmod", mode, "--", "sample.txt")
    practice.command(*stat_command)
    return "실습 파일의 권한을 변경했습니다. 실행 기록에서 변경 전후를 비교하세요."


def package_status(practice, values):
    package = values.get("package", "").strip()
    if not PACKAGE_NAME.fullmatch(package):
        raise ValueError("소문자 패키지 이름을 입력하세요. 예: bash, tree")
    installed = practice.command("dpkg-query", "-W", "-f=${db:Status-Status} ${Version}\n",
                                 "--", package, allowed_codes=(0, 1))
    candidate = practice.command("apt-cache", "policy", "--", package)
    return ("설치 상태와 APT 후보를 조회했습니다." if installed.strip() or candidate.strip()
            else "설치 DB와 APT 캐시에서 일치하는 패키지를 찾지 못했습니다.")


def package_simulate(practice, values):
    package = values.get("package", "").strip()
    if not PACKAGE_NAME.fullmatch(package):
        raise ValueError("소문자 패키지 이름을 입력하세요. 예: bash, tree")
    practice.command("apt-get", "-s", "--no-install-recommends", "install", "--", package, timeout=15)
    return "APT 모의 설치를 실행했습니다. 설치할 패키지와 의존성이 출력에 표시됩니다."


def read_crontab(practice):
    try:
        return practice.command(CRON, "-l")
    except ReadError as exc:
        if exc.returncode != 1 or "no crontab for " not in exc.diagnostic.lower():
            raise
        practice.steps[-1] = (f"{CRON} -l", "이 사용자에게 등록된 crontab이 없습니다.")
        return ""


def scheduler_status(practice, _):
    read_crontab(practice)
    try:
        practice.command("journalctl", "-t", "lac-scheduler", "-n", "10", "--no-pager")
    except ReadError:
        return "crontab을 조회했습니다. 예약 실행 이력은 Journal 권한이나 서비스 상태를 확인하세요."
    return "사용자 crontab과 최근 예약 실습 로그를 조회했습니다."


def update_crontab(practice, interval):
    if interval is not None and interval not in CRON_INTERVALS:
        raise ValueError("지원되는 예약 간격을 선택하세요.")
    practice.state_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = practice.state_directory / "scheduler.lock"
    with lock.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        current = read_crontab(practice)
        managed = {
            f"*/{number} * * * * /usr/bin/logger -t lac-scheduler -- 'LAC cron exercise' {CRON_TAG}"
            for number in CRON_INTERVALS
        }
        other = [line for line in current.splitlines(keepends=True) if line.rstrip("\n") not in managed]
        replacement = "".join(other)
        if interval is not None:
            if replacement and not replacement.endswith("\n"):
                replacement += "\n"
            replacement += (
                f"*/{interval} * * * * /usr/bin/logger -t lac-scheduler -- 'LAC cron exercise' {CRON_TAG}\n"
            )
        if replacement == current:
            return "현재 실습 예약이 이미 요청한 상태입니다."
        if read_crontab(practice) != current:
            raise ValueError("crontab이 바뀌었습니다. 현재 예약을 확인한 뒤 다시 시도하세요.")
        (practice.workspace / "crontab.lab").write_text(replacement, encoding="utf-8")
        practice.command(CRON, "crontab.lab")
        installed = read_crontab(practice)
        if installed != replacement:
            raise VerificationError("crontab을 다시 읽었지만 예상한 내용과 다릅니다. 현재 예약을 확인하세요.")
    return ("실습 예약을 제거했습니다." if interval is None
            else f"{interval}분 간격으로 실습 로그를 쓰는 예약을 등록했습니다. 실행 후 예약 상태 조회에서 확인하세요.")


def schedule(practice, values):
    return update_crontab(practice, values.get("interval", ""))


def unschedule(practice, _):
    return update_crontab(practice, None)


def storage_status(practice, _):
    practice.command("lsblk", "-o", "NAME,TYPE,SIZE,FSTYPE,MOUNTPOINTS")
    practice.command("findmnt", "-n", "-o", "SOURCE,FSTYPE,TARGET", "--target", "/")
    practice.command("df", "-hP", "/")
    return "이 Ubuntu 환경의 장치, 루트 마운트, 파일시스템 사용량을 조회했습니다."


def create_image(practice, name, mebibytes):
    with (practice.workspace / name).open("xb") as stream:
        stream.truncate(mebibytes * 1024 * 1024)


def storage_image(practice, _):
    create_image(practice, "lab.ext4", 8)
    practice.command("/usr/sbin/mkfs.ext4", "-q", "-F", "-L", "LAC-LAB", "lab.ext4", timeout=12)
    header = practice.command("/usr/sbin/dumpe2fs", "-h", "lab.ext4")
    if "LAC-LAB" not in header:
        raise VerificationError("파일시스템 레이블을 다시 확인할 수 없습니다.")
    return "8 MiB 실습 이미지에 ext4 파일시스템을 만들고 슈퍼블록을 읽었습니다."


def password_bytes(values):
    password = values.get("password", "")
    if not 8 <= len(password) <= PASSWORD_LIMIT or any(ord(char) < 32 for char in password):
        raise ValueError(f"실습 암구호를 제어문자 없이 8~{PASSWORD_LIMIT}자로 입력하세요.")
    return password.encode("utf-8")


def aes_gcm(practice, values):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    except ImportError as exc:
        raise ReadError("missing", "Python cryptography") from exc

    password = password_bytes(values)
    plaintext = practice.sample(values).read_bytes()
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    header = b"LAC-GCM1" + salt + nonce
    key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(password)
    cipher = AESGCM(key)
    target = practice.workspace / "sample.lac"
    target.write_bytes(header + cipher.encrypt(nonce, plaintext, header))
    saved = target.read_bytes()
    if AESGCM(key).decrypt(saved[24:36], saved[36:], saved[:36]) != plaintext:
        raise VerificationError("복호화 결과가 원본과 다릅니다.")
    practice.steps.extend([
        ("Python · AES-256-GCM 암호화", f"원본 {len(plaintext)}바이트 → 인증된 암호문 {len(saved)}바이트"),
        ("Python · 암호문 복호화 및 원본 대조", "인증 태그 검증 및 전체 바이트 일치"),
    ])
    practice.save(target.name)
    return "실제 암호화 파일을 만들고 복호화한 내용이 원본과 일치하는지 검증했습니다."


def with_passphrase(practice, password, *args, newline=False):
    with TemporaryFile(dir=practice.workspace) as source:
        source.write(password + (b"\n" if newline else b""))
        source.seek(0)
        return practice.command(*args, stdin=source, timeout=30)


def gpg(practice, values):
    secret = password_bytes(values)
    original = practice.sample(values)
    (practice.workspace / "gnupg").mkdir(mode=0o700)
    base = ("gpg", "--homedir", str(practice.workspace / "gnupg"), "--batch", "--pinentry-mode", "loopback",
            "--no-symkey-cache", "--passphrase-fd", "0")
    with_passphrase(practice, secret, *base, "--output", "sample.gpg", "--symmetric", "--cipher-algo",
                    "AES256", "sample.txt", newline=True)
    with_passphrase(practice, secret, *base, "--output", "restored.txt", "--decrypt", "sample.gpg", newline=True)
    if original.read_bytes() != (practice.workspace / "restored.txt").read_bytes():
        raise VerificationError("GPG 복호화 결과가 원본과 다릅니다.")
    practice.save("sample.gpg")
    return "GPG 암호문을 생성했고 복호화한 내용이 원본과 일치합니다."


def luks(practice, values):
    secret = password_bytes(values)
    create_image(practice, "practice.luks", 32)
    with_passphrase(practice, secret, "/usr/sbin/cryptsetup", "--batch-mode", "--type", "luks2",
                    "--pbkdf", "pbkdf2", "--iter-time", "200", "--key-file", "-", "luksFormat", "practice.luks")
    metadata = practice.command("/usr/sbin/cryptsetup", "luksDump", "practice.luks", timeout=10)
    if "Version:" not in metadata:
        raise VerificationError("LUKS 헤더를 읽을 수 없습니다.")
    return "32 MiB 실습 이미지에 LUKS 헤더를 생성하고 읽었습니다."


def archive(practice, values):
    source = practice.sample(values)
    restored = practice.workspace / "restored"
    restored.mkdir()
    kind = values.get("format", "")
    if kind == "zip":
        name = "sample.zip"
        practice.command("zip", "-q", name, source.name)
        practice.command("unzip", "-l", name)
        practice.command("unzip", "-q", name, "-d", restored.name)
    elif kind in ("tar.gz", "tar.xz"):
        name = f"sample.{kind}"
        option = "-czf" if kind == "tar.gz" else "-cJf"
        practice.command("tar", option, name, source.name)
        practice.command("tar", "-tf", name)
        practice.command("tar", "-xf", name, "-C", restored.name)
    else:
        raise ValueError("지원되는 압축 형식을 선택하세요.")
    if (restored / source.name).read_bytes() != source.read_bytes():
        raise VerificationError("압축 해제 파일이 원본과 다릅니다.")
    practice.save(name)
    return f"{name}을 생성했습니다. 압축 해제 결과가 원본과 일치합니다."


def backup(practice, values):
    for name in ("source", "backup", "restored"):
        (practice.workspace / name).mkdir()
    original = practice.sample(values, "source/sample.txt")
    if values.get("method") == "rsync":
        practice.command("rsync", "-avhn", "--", "source/", "backup/")
        practice.command("rsync", "-avh", "--", "source/", "backup/")
        practice.command("rsync", "-avh", "--", "backup/", "restored/")
        practice.command("tar", "-czf", "backup.tar.gz", "-C", "backup", "sample.txt")
    elif values.get("method") == "tar":
        practice.command("tar", "-czf", "backup.tar.gz", "-C", "source", "sample.txt")
        practice.command("tar", "-tf", "backup.tar.gz")
        practice.command("tar", "-xf", "backup.tar.gz", "-C", "restored")
    else:
        raise ValueError("백업 방식을 선택하세요.")
    if original.read_bytes() != (practice.workspace / "restored" / "sample.txt").read_bytes():
        raise VerificationError("복원 결과가 원본과 다릅니다.")
    practice.save("backup.tar.gz")
    return "테스트 파일 백업과 별도 폴더 복원을 완료했습니다. 전체 바이트가 원본과 일치합니다."


def integrity(practice, values):
    source = practice.sample(values)
    checksum = practice.command("sha256sum", "--", source.name)
    (practice.workspace / "SHA256SUMS").write_text(checksum, encoding="utf-8")
    practice.command("sha256sum", "-c", "SHA256SUMS")
    with source.open("ab") as stream:
        stream.write(b"\nLAC integrity test change\n")
    failure = practice.command("sha256sum", "-c", "SHA256SUMS", allowed_codes=(0, 1))
    if f"{source.name}: FAILED" not in failure:
        raise VerificationError("변경한 파일의 해시 불일치 결과를 확인할 수 없습니다.")
    practice.steps.append(("원본 SHA-256", checksum.split()[0]))
    practice.save("SHA256SUMS")
    return "원본은 검증을 통과했고, 내용을 바꾼 실습 파일은 불일치로 탐지됐습니다."


def journal_sample(practice, values):
    message = " ".join(values.get("text", "").split())
    if len(message) > TEXT_LIMIT:
        raise ValueError(f"테스트 메시지는 {TEXT_LIMIT}자 이내로 입력하세요.")
    message = message or "Linux Administration Center 실습 로그"
    stamp = secrets.token_hex(3)
    practice.command("logger", "--socket-errors=on", "-t", "lac-lab", "--", f"[{stamp}] {message}")
    try:
        output = practice.command("journalctl", "-t", "lac-lab", "-n", "20", "--no-pager")
    except ReadError:
        return f"시스템 로거에 [{stamp}] 메시지를 전달했습니다. Journal 조회 상태를 실행 결과에서 확인하세요."
    if f"[{stamp}]" in output:
        return f"실습 메시지 [{stamp}]를 Journal에서 확인했습니다."
    return f"시스템 로거에 [{stamp}] 메시지를 전달했습니다. Journal에 기록되기까지 시간이 걸릴 수 있습니다."


SAMPLE = Field("text", "실습 파일 내용", "textarea", "Linux Administration Center 실습 파일", limit=TEXT_LIMIT)
PASSWORD = Field("password", "실습용 암구호", "password", limit=PASSWORD_LIMIT)
PACKAGE = Field("package", "패키지 이름", default="bash", limit=64)
ACTIONS = {
    "permissions": (
        Exercise("chmod", "파일 권한 변경", "새 실습 파일의 권한을 바꾸고 stat으로 비교합니다.", permissions,
                 (SAMPLE, Field("mode", "8진수 권한", default="640", limit=3))),
    ),
    "packages": (
        Exercise("query", "설치 상태와 후보 조회", "현재 Ubuntu의 dpkg와 APT 데이터를 읽습니다.",
                 package_status, (PACKAGE,)),
        Exercise("simulate", "APT 모의 설치", "APT의 실제 의존성 계산과 설치 계획을 확인합니다.",
                 package_simulate, (PACKAGE,)),
    ),
    "scheduler": (
        Exercise("inspect", "예약과 실행 이력 확인", "현재 서버 계정의 crontab과 실습 로그를 읽습니다.", scheduler_status),
        Exercise("install", "테스트 예약 등록", "정해진 간격에 실습 로그를 남기는 cron 작업을 한 개 등록합니다.", schedule,
                 (Field("interval", "실행 간격", "select", "1", tuple((n, f"{n}분") for n in CRON_INTERVALS)),),
                 "이 서버 계정의 crontab에 실습 항목을 등록하는 것을 확인했습니다."),
        Exercise("remove", "테스트 예약 제거", "이 화면에서 등록한 실습 항목을 제거합니다.", unschedule,
                 confirm="실습 예약 항목을 제거하는 것을 확인했습니다."),
    ),
    "storage": (
        Exercise("inspect", "장치와 마운트 조회", "lsblk, findmnt, df로 VM의 실제 상태를 조회합니다.", storage_status),
        Exercise("ext4", "ext4 이미지 생성", "8 MiB 임시 이미지에 파일시스템을 만들고 헤더를 확인합니다.", storage_image),
    ),
    "encryption": (
        Exercise("aes", "AES-GCM 파일 암호화", "실습 텍스트를 암호화한 뒤 인증과 복호화를 확인합니다.",
                 aes_gcm, (SAMPLE, PASSWORD)),
        Exercise("gpg", "GPG 파일 암호화", "GPG AES-256 암호문을 만들고 GPG로 복호화합니다.",
                 gpg, (SAMPLE, PASSWORD)),
        Exercise("luks", "LUKS 이미지 초기화", "새 32 MiB 임시 이미지에 LUKS 헤더를 만들고 확인합니다.", luks, (PASSWORD,)),
    ),
    "compression": (
        Exercise("archive", "압축과 해제", "선택한 형식으로 실습 파일을 압축하고 별도 폴더에 해제합니다.", archive,
                 (SAMPLE, Field("format", "형식", "select", "tar.gz",
                                (("tar.gz", "TAR.GZ"), ("tar.xz", "TAR.XZ"), ("zip", "ZIP"))))),
    ),
    "backup": (
        Exercise("restore", "백업 생성 및 복원", "실습 원본을 백업한 뒤 다른 디렉터리에 복원하고 내용을 비교합니다.", backup,
                 (SAMPLE, Field("method", "백업 방식", "select", "tar", (("tar", "TAR"), ("rsync", "rsync"))))),
    ),
    "integrity": (
        Exercise("checksum", "SHA-256 검증", "해시를 만든 뒤 원본의 일치와 변경한 파일의 불일치를 확인합니다.",
                 integrity, (SAMPLE,)),
    ),
    "logs": (
        Exercise("message", "테스트 로그 생성", "Ubuntu 시스템 로거에 메시지를 전달하고 Journal에서 대조합니다.",
                 journal_sample, (Field("text", "테스트 로그 메시지", default="Linux Administration Center 실습 로그",
                                        limit=TEXT_LIMIT),)),
    ),
}
