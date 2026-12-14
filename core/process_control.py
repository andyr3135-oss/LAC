"""Graceful termination of local tasks, without elevated privileges."""
import os
from pathlib import Path
import re
import select
import signal

from core.activity import observe


def _stat(pid):
    raw = Path(f"/proc/{pid}/stat").read_bytes()
    name, fields = raw.rsplit(b") ", 1)
    return name.split(b"(", 1)[1].decode(errors="replace"), fields.split()


def target(value):
    if not re.fullmatch(r"[1-9][0-9]{0,6}", value):
        raise ValueError("유효한 PID를 선택하세요.")
    pid = int(value)
    if pid <= 1 or os.geteuid() == 0 or not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        raise ValueError("이 환경 또는 대상에서는 종료를 지원하지 않습니다.")
    try:
        ancestor = os.getpid()
        while ancestor > 1:
            if ancestor == pid:
                raise ValueError("콘솔과 상위 프로세스는 종료할 수 없습니다.")
            ancestor = int(_stat(ancestor)[1][1])
        path = Path(f"/proc/{pid}")
        name, fields = _stat(pid)
        if path.stat().st_uid != os.geteuid() or fields[0] in (b"Z", b"X"):
            raise ValueError("현재 계정 소유의 실행 중인 프로세스만 선택하세요.")
        exe = (path / "exe").stat()
        return (pid, int(fields[19]), exe.st_dev, exe.st_ino, name)
    except OSError as exc:
        raise ValueError("프로세스가 종료되었거나 접근할 수 없습니다.") from exc


def terminate(identity):
    pid = identity[0]
    fd = os.pidfd_open(pid)
    try:
        if target(str(pid)) != identity:
            raise ValueError("프로세스가 변경되었습니다. 다시 선택하세요.")
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        with observe("source", f"pidfd_send_signal({pid}, SIGTERM)"):
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        if any(mask & select.POLLIN for _, mask in poller.poll(1500)):
            return "실제 변경 완료 · 프로세스 종료 확인"
        return "결과 미확인 · 종료 요청 후 1.5초 이내에 종료되지 않았습니다. 목록을 다시 확인하세요."
    finally:
        os.close(fd)


def eligible(rows):
    result = set()
    for row in rows:
        try:
            target(row[0])
        except ValueError:
            continue
        result.add(row[0])
    return result
