"""Runtime configuration shared by initialization and the web server."""
import os
from pathlib import Path


def state_directory():
    default = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return Path(os.environ.get("LAC_DATA_DIR", default / "linux-admin-center")).expanduser()


def port():
    value = int(os.environ.get("LAC_PORT", "8000"))
    if not 1024 <= value <= 65535:
        raise ValueError("LAC_PORT는 1024~65535 사이여야 합니다.")
    return value


def require_unprivileged():
    if os.geteuid() == 0:
        raise SystemExit("Linux Admin Center는 일반 사용자 계정으로 실행하세요.")
