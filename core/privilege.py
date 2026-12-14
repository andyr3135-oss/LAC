"""Check trusted Ubuntu programs before using the local PolicyKit agent."""
import os
import stat

PKEXEC = "/usr/bin/pkexec"
AUTH_TIMEOUT = 75


def available(program):
    try:
        agent, target = os.stat(PKEXEC), os.stat(program)
    except OSError:
        return False
    return (
        agent.st_uid == target.st_uid == 0
        and bool(agent.st_mode & stat.S_ISUID)
        and not (agent.st_mode | target.st_mode) & (stat.S_IWGRP | stat.S_IWOTH)
        and os.access(PKEXEC, os.X_OK)
        and os.access(program, os.X_OK)
    )


def failure(error):
    if error.returncode == 126:
        return "취소 · 관리자 인증을 취소했습니다."
    if error.returncode == 127:
        return "실패 · 관리자 인증이 거부되었거나 인증 창을 열 수 없습니다."
    if error.state in ("timeout", "limit"):
        return "결과 미확인 · 현재 상태를 직접 확인하세요."
    return f"실패 · {error}"
