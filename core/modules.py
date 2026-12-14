"""Module descriptions and terminal verification commands."""
from core.system import account_tables, dashboard, group_tables, journal, network, processes, services

MODULES = {
    "dashboard": ("Dashboard", "서버의 부하, 메모리, 디스크 사용량을 확인하세요.", dashboard),
    "accounts": ("Users", "등록된 계정을 찾고 소속 그룹을 확인하세요.", account_tables),
    "groups": ("Groups", "그룹을 선택해 기본·보조 그룹 소속 계정을 확인하세요.", group_tables),
    "network": ("Network", "IP 주소, 라우팅 경로, 수신 대기 포트를 확인하세요.", network),
    "processes": ("Processes", "CPU를 많이 사용하는 프로세스부터 확인하세요.", processes),
    "services": ("Services", "systemd 서비스가 로드되어 실행 중인지 확인하세요.", services),
    "logs": ("Logs", "서비스, 심각도, 키워드로 최근 로그를 검색하세요.", journal),
    "guide": ("Command Guide", "화면에 표시된 결과를 터미널에서 확인하는 방법입니다.", None),
    "firewall": ("Firewall", "포트 허용·차단 규칙을 미리 보고 감사 기록을 확인하세요.", None),
}

GUIDE = (
    ("Dashboard", "호스트 이름, 가동 시간, 1·5·15분 부하, 가용 메모리, 마운트별 용량을 비교합니다.",
     ("hostname", "cat /proc/uptime", "cat /proc/loadavg", "free -m", "df -hP")),
    ("Users", "getent의 기본 GID와 id의 그룹 목록을 확인합니다. USER를 계정 이름으로 바꿉니다.",
     ("getent passwd", "id USER")),
    ("Groups", "GROUP을 그룹 이름으로 바꿉니다. 그룹의 GID를 passwd 레코드의 네 번째 필드와 대조합니다.",
     ("getent group GROUP", "getent passwd")),
    ("Network", "주소의 prefix, IPv4·IPv6 경로와 로컬 수신 대기 포트를 확인합니다.",
     ("ip -j address show", "ip -j -4 route show", "ip -j -6 route show", "ss -H -lntu")),
    ("Processes", "PID와 CPU 사용률을 비교합니다.",
     ("ps -eo pid,user,stat,pcpu,pmem,comm --sort=-pcpu | head -n 151",)),
    ("Services", "Unit의 Load, Active, Sub 열을 확인합니다. 개별 상태를 보려면 ssh.service를 조회할 서비스로 바꿉니다.",
     ("systemctl list-units --type=service --all --no-pager --no-legend --plain --full",
      "systemctl status --no-pager ssh.service")),
    ("Logs", "ssh.service를 조회할 서비스로 바꿉니다. 지정 심각도 이상에서 최근 100개를 확인합니다.",
     ("journalctl --no-pager --lines=100 --output=short-iso --unit=ssh.service --priority=warning",)),
    ("Firewall", "UFW의 실제 규칙을 조회하는 명령입니다. 조회에 관리자 권한이 필요할 수 있습니다.",
     ("ufw status numbered",)),
    ("Audit", "미리보기를 생성한 뒤 SQLite에서 최근 기록의 UTC 시간, 제안 규칙, 시뮬레이션 결과를 확인합니다.",
     ("sqlite3 -readonly instance/audit.sqlite3 'SELECT time, action, outcome FROM audit ORDER BY id DESC LIMIT 10;'",)),
)
