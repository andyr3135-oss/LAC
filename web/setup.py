"""Initialize the local app administrator from a private terminal prompt."""
from getpass import getpass
import sys

from core.auth import initialize
from web.settings import require_unprivileged, state_directory


def main():
    require_unprivileged()
    if not sys.stdin.isatty():
        raise SystemExit("관리자 초기 설정은 로컬 터미널에서 실행하세요.")
    path = state_directory() / "auth.sqlite3"
    if path.exists():
        raise SystemExit("관리자 계정이 이미 설정되어 있습니다.")
    password = getpass("PLAC 관리자 암호 (12자 이상): ")
    if password != getpass("PLAC 관리자 암호 확인: "):
        raise SystemExit("두 암호가 일치하지 않습니다.")
    try:
        initialize(path, password)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error
    print("로컬 관리자 설정을 저장했습니다.")


if __name__ == "__main__":
    main()
