"""Explore visible home entries and build bounded local archives."""
import ctypes
import errno
import os
import pwd
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from core.activity import observe

MAX_FILES = 20
MAX_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 2000


@dataclass(frozen=True)
class Entry:
    name: str
    directory: bool
    regular: bool
    owner: int
    group: int
    mode: str
    size: int | None
    mode_octal: str
    modified: float


def validate_path(relative):
    if relative and any(part.startswith(".") or not part or "\\" in part
                        for part in relative.split("/")):
        raise ValueError("홈 디렉터리의 일반 폴더를 선택하세요. 숨김 경로는 열 수 없습니다.")
    if len(relative) > 240 or any(ord(char) < 32 or ord(char) == 127 for char in relative):
        raise ValueError("파일 경로가 너무 길거나 지원하지 않는 문자가 포함되어 있습니다.")


@contextmanager
def owned_file(relative):
    if not relative or len(relative) > 240 or any(ord(char) < 32 or ord(char) == 127 for char in relative):
        raise ValueError("홈 디렉터리 기준 경로를 입력하세요.")
    parts = relative.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("홈 안의 파일 또는 디렉터리를 상대 경로로 지정하세요.")
    flags = os.O_PATH | os.O_NOFOLLOW
    with ExitStack() as opened:
        directory = os.open(pwd.getpwuid(os.geteuid()).pw_dir, flags | os.O_DIRECTORY)
        opened.callback(os.close, directory)
        for part in parts[:-1]:
            directory = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            opened.callback(os.close, directory)
        target = os.open(parts[-1], flags, dir_fd=directory)
        opened.callback(os.close, target)
        info = os.fstat(target)
        if info.st_uid != os.geteuid() or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError("현재 로그인 사용자가 소유한 일반 파일 또는 디렉터리를 선택하세요.")
        yield target, info


@contextmanager
def directory(relative):
    validate_path(relative)
    if relative:
        with owned_file(relative) as (pinned, info):
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("폴더를 선택하세요.")
            fd = os.open(f"/proc/self/fd/{pinned}", os.O_RDONLY | os.O_DIRECTORY)
            try:
                yield fd
            finally:
                os.close(fd)
    else:
        home = pwd.getpwuid(os.geteuid()).pw_dir
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            yield fd
        finally:
            os.close(fd)


def entry_path(relative, name):
    if not name or "/" in name or not is_selectable(name):
        raise ValueError("현재 폴더의 항목 이름 한 개를 입력하세요.")
    path = f"{relative}/{name}" if relative else name
    validate_path(path)
    return path


def is_selectable(name):
    return (not name.startswith(".") and "\\" not in name and ":" not in name and name.isprintable()
            and not any(0xD800 <= ord(char) <= 0xDFFF for char in name))


def private_writable(info):
    return info.st_uid == os.geteuid() and not info.st_mode & 0o022 and info.st_mode & 0o300 == 0o300


def listing(relative):
    with observe("source", "os.scandir() · 홈 디렉터리"), directory(relative) as fd, os.scandir(fd) as listing:
        editable = private_writable(os.fstat(fd))
        items = []
        for item in listing:
            if not is_selectable(item.name):
                continue
            try:
                info = item.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            folder = stat.S_ISDIR(info.st_mode)
            regular = stat.S_ISREG(info.st_mode)
            items.append(Entry(item.name, folder, regular, info.st_uid, info.st_gid,
                               stat.filemode(info.st_mode), info.st_size if regular else None,
                               f"{stat.S_IMODE(info.st_mode):03o}", info.st_mtime))
            if len(items) > MAX_ENTRIES:
                raise ValueError("한 화면에 최대 2,000개 항목을 표시할 수 있습니다.")
    return sorted(items, key=lambda item: (not item.directory, item.name.casefold())), editable


def entries(relative):
    return listing(relative)[0]


def create(relative, name, folder):
    entry_path(relative, name)
    with observe("source", "os.mkdir()" if folder else "os.open(O_EXCL)"), directory(relative) as fd:
        if folder:
            os.mkdir(name, mode=0o700, dir_fd=fd)
        else:
            created = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            os.close(created)


@contextmanager
def mutation_target(relative):
    validate_path(relative)
    parent, _, name = relative.rpartition("/")
    entry_path(parent, name)
    with directory(parent) as folder:
        parent_info = os.fstat(folder)
        if not private_writable(parent_info):
            raise ValueError("현재 계정만 쓸 수 있는 소유 폴더에서 작업하세요.")
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
        if info.st_uid != os.geteuid() or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError("현재 계정이 소유한 일반 파일 또는 폴더를 선택하세요.")
        identity = (parent_info.st_dev, parent_info.st_ino, info.st_dev, info.st_ino, info.st_ctime_ns)
        yield folder, name, stat.S_ISDIR(info.st_mode), identity


def rename_noreplace(folder, name, new_name):
    try:
        renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError as exc:
        raise OSError(errno.ENOSYS, "이 호스트는 덮어쓰기 방지 이름 변경을 지원하지 않습니다.") from exc
    renameat2.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    renameat2.restype = ctypes.c_int
    if renameat2(folder, os.fsencode(name), folder, os.fsencode(new_name), 1) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def mutate(relative, new_name, expected):
    """Recheck the reviewed target and verify the result in the same directory."""
    with mutation_target(relative) as (folder, name, is_directory, identity):
        if identity != expected:
            raise ValueError("대상 상태가 바뀌었습니다. 미리보기를 다시 생성하세요.")
        if new_name is not None:
            entry_path(relative.rpartition("/")[0], new_name)
            with observe("source", "renameat2(RENAME_NOREPLACE)"):
                rename_noreplace(folder, name, new_name)
        else:
            with observe("source", "os.rmdir()" if is_directory else "os.unlink()"):
                (os.rmdir if is_directory else os.unlink)(name, dir_fd=folder)
        try:
            with observe("source", "os.stat() · 변경 결과 확인"):
                try:
                    os.stat(name, dir_fd=folder, follow_symlinks=False)
                except FileNotFoundError:
                    if new_name is None:
                        return True
                    result = os.stat(new_name, dir_fd=folder, follow_symlinks=False)
                    return (result.st_dev, result.st_ino) == identity[2:4]
        except OSError:
            return False
        return False


def archive(relative, names):
    if not 1 <= len(names) <= MAX_FILES or len(set(names)) != len(names):
        raise ValueError("일반 파일을 1~20개 선택하세요.")
    result = BytesIO()
    remaining = MAX_BYTES
    with observe("source", "zipfile.ZipFile() · 선택 파일 ZIP"), directory(relative) as folder:
        with ZipFile(result, mode="w", compression=ZIP_DEFLATED) as output:
            for name in names:
                if not name or "/" in name or not is_selectable(name):
                    raise ValueError("현재 폴더의 일반 파일만 선택할 수 있습니다.")
                pinned = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=folder)
                try:
                    info = os.fstat(pinned)
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                        raise ValueError("현재 계정이 소유한 일반 파일만 압축할 수 있습니다.")
                    if info.st_size > remaining:
                        raise ValueError("선택 파일의 전체 크기는 최대 16 MiB입니다.")
                    with open(f"/proc/self/fd/{pinned}", "rb") as source:
                        content = source.read(remaining + 1)
                    if len(content) > remaining:
                        raise ValueError("선택 파일의 전체 크기는 최대 16 MiB입니다.")
                    output.writestr(name, content)
                    remaining -= len(content)
                finally:
                    os.close(pinned)
    with observe("source", "zipfile.ZipFile.testzip() · CRC 검증"), ZipFile(result) as verification:
        if verification.testzip() is not None:
            raise OSError("ZIP CRC verification failed")
    result.seek(0)
    return result
