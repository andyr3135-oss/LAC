"""User-owned file operations. Never replace a source or extract a stored path."""
import hashlib
import io
import json
import os
import secrets
import stat
import struct
import zipfile
import zlib
from contextlib import closing
from datetime import datetime, timedelta

from core import audit, files

ACTIONS = {
    "tar": "TAR 백업", "tar.gz": "TAR.GZ 백업", "tar.xz": "TAR.XZ 백업", "gpg": "GPG 암호화",
    "backup": "ZIP 백업", "restore": "압축 해제·복원", "encrypt": "AES-256 암호화",
    "decrypt": "복호화·복원", "compare": "SHA-256 비교", "schedule": "매일 백업 예약",
}
MAGIC = b"LAC-ZIP-1"
LIMIT = files.MAX_BYTES + 256 * 1024


def read(folder, names):
    if not 1 <= len(names) <= files.MAX_FILES or len(set(names)) != len(names):
        raise ValueError("소유한 일반 파일을 1~20개 선택하세요.")
    data = {}
    remaining = LIMIT if len(names) == 1 else files.MAX_BYTES
    for name in names:
        with files.owned_file(files.entry_path(folder, name)) as (fd, info):
            if not stat.S_ISREG(info.st_mode) or info.st_size > remaining:
                raise ValueError("일반 파일만 선택하세요. 전체 크기는 최대 16 MiB입니다.")
            with open(f"/proc/self/fd/{fd}", "rb") as source:
                content = source.read(remaining + 1)
            if len(content) > remaining:
                raise ValueError("파일 크기 제한을 초과했습니다.")
            data[name] = content
            remaining -= len(content)
    return data


def hashes(data):
    return {name: hashlib.sha256(content).hexdigest() for name, content in data.items()}


def pack(data):
    if sum(map(len, data.values())) > files.MAX_BYTES:
        raise ValueError("압축 전 크기는 최대 16 MiB입니다.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in data.items():
            archive.writestr(name, content)
    return buf.getvalue()


def unpack(blob):
    output = {}
    remaining = files.MAX_BYTES
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            if not 1 <= len(archive.filelist) <= files.MAX_FILES:
                raise ValueError("파일이 1~20개인 ZIP만 복원할 수 있습니다.")
            for item in archive.infolist():
                name = item.filename
                files.entry_path("", name)
                if (item.orig_filename != name or name in output or item.flag_bits & 1
                        or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                        or item.file_size > remaining):
                    raise ValueError("중복·암호화·특수 항목 또는 용량 초과 ZIP입니다.")
                with archive.open(item) as source:
                    content = source.read(remaining + 1)
                if len(content) != item.file_size:
                    raise ValueError("ZIP 항목 크기가 다릅니다.")
                output[name] = content
                remaining -= len(content)
    except (zipfile.BadZipFile, zlib.error, EOFError, struct.error, NotImplementedError, UnicodeError) as exc:
        raise ValueError("ZIP 형식 또는 CRC를 확인하세요.") from exc
    return output


def crypt(blob, password, decrypt=False):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    if not 12 <= len(password) <= 256:
        raise ValueError("암호 길이는 12~256자입니다.")
    if decrypt and (not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 44):
        raise ValueError("PLAC 암호화 파일을 선택하세요.")
    header = blob[:len(MAGIC)+28] if decrypt else MAGIC + secrets.token_bytes(28)
    key = Scrypt(salt=header[-28:-12], length=32, n=2**15, r=8, p=1).derive(password.encode())
    cipher = AESGCM(key)
    try:
        if decrypt:
            return cipher.decrypt(header[-12:], blob[len(header):], header)
        sealed = cipher.encrypt(header[-12:], blob, header)
        if cipher.decrypt(header[-12:], sealed, header) != blob:
            raise ValueError("암호화 검증에 실패했습니다.")
        return header + sealed
    except InvalidTag as exc:
        raise ValueError("암호가 다르거나 파일이 손상되었습니다.") from exc


def save(folder, data, prefix):
    # Publish a complete verified directory only after every write succeeds.
    label = prefix + datetime.now().strftime("-%Y%m%d-%H%M%S-") + secrets.token_hex(4)
    staging = "." + label
    for name in data:
        files.entry_path(files.entry_path(folder, label), name)
    with files.directory(folder) as parent:
        if not files.private_writable(os.fstat(parent)):
            raise ValueError("본인 소유의 안전한 쓰기 가능 폴더를 선택하세요.")
        os.mkdir(staging, 0o700, dir_fd=parent)
        fd = os.open(staging, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            for name, content in data.items():
                target = os.open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600, dir_fd=fd)
                with os.fdopen(target, "w+b") as dest:
                    dest.write(content)
                    dest.seek(0)
                    if dest.read() != content:
                        raise OSError("readback failed")
            files.rename_noreplace(parent, staging, label)
        except Exception:
            for name in os.listdir(fd):
                os.unlink(name, dir_fd=fd)
            os.rmdir(staging, dir_fd=parent)
            raise
        finally:
            os.close(fd)
    return files.entry_path(folder, label)


def gpg(blob, password, decrypt):
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from core.system import run, ReadError

    if not 12 <= len(password) <= 256 or any(c in password for c in "\r\n\0"):
        raise ValueError("줄바꿈 없이 12~256자의 암호를 입력하세요.")
    with TemporaryDirectory(prefix="lac-key-") as tmp:
        source, output = Path(tmp, "input"), Path(tmp, "result")
        source.write_bytes(blob)
        options = ("--decrypt",) if decrypt else ("--symmetric", "--cipher-algo", "AES256", "--compress-algo", "none")
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as stdin:
            with os.fdopen(writer, "wb") as pipe:
                pipe.write(password.encode() + b"\n")
            try:
                run("/usr/bin/gpg", "--no-options", "--homedir", tmp, "--batch", "--no-tty",
                    "--pinentry-mode", "loopback", "--no-symkey-cache", "--passphrase-fd", "0",
                    "--max-output", str(LIMIT), "--output", str(output), *options, str(source),
                    stdin=stdin, timeout=30)
            except ReadError as exc:
                raise ValueError("GPG 실행 실패 · 설치 상태, 암호 및 파일을 확인하세요.") from exc
        result = output.read_bytes()
        if not decrypt and gpg(result, password, True) != blob:
            raise ValueError("GPG 검증 실패")
        return result


def tar_pack(data, kind):
    import tarfile

    if sum(map(len, data.values())) > files.MAX_BYTES:
        raise ValueError("압축 전 크기는 최대 16 MiB입니다.")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:" + kind.partition(".")[2]) as archive:
        for name, content in data.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def tar_unpack(blob, kind):
    import lzma
    import tarfile

    # Limit decompression before parsing TAR metadata, including extended headers.
    limit = files.MAX_BYTES + 128 * 1024
    try:
        if kind == "tar.gz":
            decoder = zlib.decompressobj(31)
            blob = decoder.decompress(blob, limit + 1)
        elif kind == "tar.xz":
            decoder = lzma.LZMADecompressor(memlimit=64 << 20)
            blob = decoder.decompress(blob, max_length=limit + 1)
        if kind != "tar" and (not decoder.eof or decoder.unused_data):
            raise ValueError("압축 크기 또는 파일 형식을 확인하세요.")
        data = {}
        remaining = files.MAX_BYTES
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as archive:
            for item in archive:
                files.entry_path("", item.name)
                if (item.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or item.sparse is not None
                        or item.name in data or not 0 <= item.size <= remaining or len(data) >= files.MAX_FILES):
                    raise ValueError("일반 파일 최대 20개, 합계 16 MiB까지 지원합니다.")
                with archive.extractfile(item) as source:
                    data[item.name] = source.read(item.size)
                remaining -= item.size
        if not data:
            raise ValueError("빈 TAR 파일입니다.")
        return data
    except (lzma.LZMAError, zlib.error, tarfile.TarError, EOFError, RecursionError, OverflowError) as exc:
        raise ValueError("TAR 형식 또는 파일 손상을 확인하세요.") from exc


TAR_TYPES = ("tar", "tar.gz", "tar.xz")


def contents(name, blob):
    for kind in TAR_TYPES:
        if name.lower().endswith("." + kind):
            return tar_unpack(blob, kind)
    return unpack(blob)


def execute(action, folder, data, password=""):
    if action in TAR_TYPES:
        blob = tar_pack(data, action)
        if tar_unpack(blob, action) != data:
            raise ValueError("TAR 검증 실패")
        return save(folder, {"backup." + action: blob}, "Backup")
    if action in ("restore", "decrypt"):
        if len(data) != 1:
            raise ValueError("복원할 파일 하나만 선택하세요.")
        name, blob = next(iter(data.items()))
        if action == "decrypt":
            blob = gpg(blob, password, True) if name.lower().endswith(".gpg") else crypt(blob, password, True)
            return save(folder, unpack(blob), "Restored")
        return save(folder, contents(name, blob), "Restored")
    if action not in ("backup", "encrypt", "gpg"):
        raise ValueError("지원하지 않는 작업입니다.")
    blob = pack(data)
    if unpack(blob) != data:
        raise ValueError("백업 내용이 일치하지 않습니다.")
    if action == "gpg":
        return save(folder, {"archive.zip.gpg": gpg(blob, password, False)}, "Encrypted")
    if action == "encrypt":
        return save(folder, {"archive.lac": crypt(blob, password)}, "Encrypted")
    return save(folder, {"backup.zip": blob}, "Backup")


def jobs(db):
    db.execute("""CREATE TABLE IF NOT EXISTS file_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, folder TEXT, names TEXT, due TEXT,
        remaining INTEGER, result TEXT)""")


def schedules(path):
    with closing(audit.connect(path)) as db, db:
        jobs(db)
        return [(i, folder, json.loads(names), due, left, result)
                for i, folder, names, due, left, result in db.execute("SELECT * FROM file_jobs ORDER BY id DESC")]


def schedule(path, folder, names, clock):
    now = datetime.now()
    try:
        first = datetime.combine(now.date(), datetime.strptime(clock, "%H:%M").time())
    except ValueError:
        raise ValueError("백업 시간을 선택하세요.") from None
    if first <= now:
        first += timedelta(days=1)
    with closing(audit.connect(path)) as db, db:
        jobs(db)
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT count(*) FROM file_jobs WHERE remaining>0").fetchone()[0] >= 5:
            raise ValueError("활성 예약은 최대 5개입니다.")
        db.execute("INSERT INTO file_jobs VALUES(NULL,?,?,?,7,'대기')",
                   (folder, json.dumps(names), first.isoformat(" ", "minutes")))


def cancel(path, job):
    with closing(audit.connect(path)) as db, db:
        jobs(db)
        if not db.execute("DELETE FROM file_jobs WHERE id=?", (job,)).rowcount:
            raise ValueError("이미 삭제된 예약입니다.")


def tick(path):
    now = datetime.now()
    for job, folder, names, due, left, _ in schedules(path):
        if not left or due > now.isoformat(" ", "minutes"):
            continue
        tomorrow = (now + timedelta(days=1)).date().isoformat() + due[10:]
        with closing(audit.connect(path)) as db, db:
            if not db.execute("""UPDATE file_jobs SET due=?,remaining=remaining-1,result='실행 중 · 결과 미확인'
                                WHERE id=? AND due=? AND remaining>0""", (tomorrow, job, due)).rowcount:
                continue
        try:
            result = execute("backup", folder, read(folder, names))
        except (ValueError, OSError):
            result = "실패 · 파일과 폴더 확인 필요"
        with closing(audit.connect(path)) as db, db:
            db.execute("UPDATE file_jobs SET result=? WHERE id=?", (result, job))
        audit.record_outcome(path, f"예약 백업 #{job}", result)


def monitor(path):
    import logging
    import sqlite3
    from time import sleep
    while True:
        try:
            tick(path)
        except (sqlite3.Error, OSError, ValueError):
            logging.warning("예약 백업 상태 확인 실패")
        sleep(30)
