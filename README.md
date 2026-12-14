# Linux Administration Center

명령어 입력 없이 Ubuntu 호스트를 관리하는 로컬 콘솔입니다. Flask 웹 화면과 Textual 터미널 화면에서 호스트 상태, 사용자와 그룹, 네트워크, 프로세스, systemd 서비스, Journal을 조회할 수 있습니다.

## Ubuntu에서 실행

일반 계정으로 설치하고 최초 1회 관리자 암호를 설정합니다. Git 또는 Python 가상환경 등 기본 패키지가 없는 VM에서는 승인된 Ubuntu 터미널에서 `sudo ./scripts/setup-privileged.sh`를 먼저 실행합니다.

```bash
cd /home/guru
./install.sh
.venv/bin/python -m web.setup
./run.sh
```

VM 브라우저에서 **http://127.0.0.1:8000/** 을 엽니다. 포트는 `LAC_PORT`로 바꿀 수 있습니다. 실행기는 Gunicorn을 사용하며 루프백 주소에 바인딩합니다. 감사 DB와 앱 인증 DB는 기본적으로 `~/.local/state/linux-admin-center/` 아래에 저장됩니다. `LAC_DATA_DIR`로 상태 위치를 바꿀 수 있습니다. 기존 감사 기록을 열려면 `LAC_AUDIT_DB=/home/guru/web/instance/audit.sqlite3`를 지정합니다.

화면 확인용으로 관리자 변경과 방화벽 적용을 끄려면 `LAC_ENABLE_ADMIN=0 LAC_ENABLE_FIREWALL=0 ./run.sh`를 사용합니다. 파일 탐색기의 사용자 계정 작업은 별도로 제공됩니다. 홈의 파일과 디렉터리를 조회하고, 새 항목을 생성하거나 일반 파일을 선택해 ZIP으로 내려받을 수 있습니다.

```bash
.venv/bin/python -m tui.app
LAC_ENABLE_ADMIN=0 LAC_ENABLE_FIREWALL=0 .venv/bin/python -m unittest discover -v
```

TUI에서 `m`은 메뉴, `Tab`은 다음 영역, `r`은 새로고침입니다. 현재 기능과 확인 범위는 [PROJECT_STATUS.md](PROJECT_STATUS.md)와 [VERIFICATION.md](VERIFICATION.md)에 있습니다.

## 데이터와 권한

- Dashboard의 **Load average**는 1·5·15분 동안의 시스템 부하입니다. 메모리는 `MemTotal - MemAvailable`을 사용하여 MiB와 백분율로 표시합니다.
- 계정과 그룹은 `getent passwd`, `getent group`으로 조회합니다. 계정의 기본 GID를 그룹의 GID와 대조합니다. 보조 그룹은 기본 GID를 제외하고 그룹 레코드의 구성원 목록에서 찾습니다. 터미널에서 `id USER`로 확인할 수 있습니다.
- 포트는 `ss -H -lntu`로 조회하여 소켓 소유자 조회 권한과 독립적으로 표시합니다. 라우트는 IPv4와 IPv6의 기본 라우팅 테이블을 각각 표시합니다.
- Journal은 지정한 서비스와 심각도 이상에서 최근 항목을 최대 100개 요청합니다. 키워드는 반환된 텍스트에서 대소문자를 구분하지 않고 검색합니다. 권한 오류, 원본 사용 불가, 빈 결과를 구분합니다. 개별 명령은 실행 시간 4초와 출력 2 MiB로 제한합니다.
- Firewall은 제안하는 UFW 명령과 조회용 `ufw status numbered`를 화면에 표시합니다. 미리보기와 실제 적용 결과는 `instance/audit.sqlite3`에 UTC 시간, 동작, 결과로 기록됩니다. 실제 UFW 상태를 터미널에서 조회하려면 UFW가 설치되어 있어야 하며 관리자 권한이 필요할 수 있습니다.

## 시스템 설정 변경

Ubuntu VM 데스크톱 터미널에서 실행 중인 웹 서버를 `Ctrl+C`로 종료한 뒤 일반 계정으로 다시 시작합니다.

```bash
cd /home/guru
. .venv/bin/activate
./run.sh
```

이 VM에서 기존 시스템 Flask를 사용해 실행했다면 `.lac-venv/bin/python`을 사용할 수도 있습니다. 실제 적용은 기본으로 켜집니다. VM 브라우저에서 http://127.0.0.1:8000/manage 를 열고 작업을 고른 뒤 **변경 내용 확인 → 확인란 → 적용** 순서로 진행합니다. 관리자 암호는 Ubuntu의 PolicyKit 창에서 입력합니다. 설정 변경을 미리보기로 제한하려면 `LAC_ENABLE_ADMIN=0`으로 실행합니다.

| 분야 | 지원 작업 | 터미널에서 확인 |
| --- | --- | --- |
| 사용자 | 홈을 포함한 계정 생성, 홈을 보존하는 계정 제거, 기본 그룹 변경 | `getent passwd USER`, `id USER` |
| 그룹 | 생성, 이름 변경, 제거, 보조 그룹 소속 추가·제거 | `getent group GROUP`, `id USER` |
| 파일 권한 | 현재 계정이 소유한 홈 디렉터리 내 파일·디렉터리 한 항목의 8진수 권한 변경 | `stat -c '%a %n' -- 경로` |
| 네트워크 | NetworkManager 연결 프로필의 고정 IPv4·게이트웨이 저장, DHCP 전환, 프로필 활성화 | `nmcli connection show`, `ip address` |
| 서비스 | systemd 서비스 시작·중지·재시작 | `systemctl status UNIT` |
| 패키지 | 허용 목록의 운영 도구 11종 설치·제거 | `dpkg-query -W PACKAGE` |

새 사용자 비밀번호 로그인은 잠긴 상태로 생성됩니다. 관리자가 비밀번호 로그인을 설정하려면 VM 터미널에서 `sudo passwd USER`를 실행합니다. 일반 사용자와 그룹의 판별에는 `/etc/login.defs`의 UID/GID 범위를 사용합니다. NetworkManager가 연결을 관리하는 VM에서 프로필을 변경할 수 있습니다. 프로필 저장과 활성화는 별도 작업이며, 활성화하면 네트워크 연결이 잠시 끊길 수 있습니다.

이 세션에서는 임시 파일을 실제로 `000`에서 `640`으로 변경해 확인했습니다. VM 실행 샌드박스는 PolicyKit의 권한 상승과 NetworkManager 버스 연결을 막으므로 계정·그룹·서비스·네트워크 변경은 명령 구성과 인증 호출을 테스트 대역으로 검증했습니다.

## 패키지와 스토리지

**패키지**에서 설치된 패키지 이름·버전·아키텍처를 검색합니다. 운영 도구 목록의 설치 또는 제거를 선택하면 대상과 변경 내용을 미리 볼 수 있습니다. 설치 시 설정된 APT 저장소와 의존성에 따라 결과가 달라집니다.

**스토리지**는 블록 장치와 마운트별 용량을 조회합니다. 파티션이나 마운트를 변경하지 않습니다.

## 실제 방화벽 규칙 추가

Ubuntu VM의 그래픽 데스크톱 터미널에서 일반 계정으로 실행합니다. 기존 웹 서버가 실행 중이면 먼저 `Ctrl+C`로 종료합니다. Ubuntu 22.04에서 UFW 또는 PolicyKit 실행 파일이 없다면 `sudo apt install ufw pkexec`로 설치합니다.

```bash
cd /home/guru
. .venv/bin/activate
./run.sh
```

1. VM 브라우저에서 http://127.0.0.1:8000/firewall 을 엽니다.
2. 포트, 프로토콜, 동작을 선택하고 **미리보기 생성**을 누릅니다.
3. 제안 규칙을 확인하고 확인란을 선택한 뒤 **관리자 인증 후 적용**을 누릅니다. 관리자 인증은 Ubuntu의 PolicyKit 창에서 진행합니다.
4. VM 터미널에서 `sudo ufw status numbered`로 활성 상태와 적용된 규칙을 확인합니다. UFW가 비활성이면 `sudo ufw show added`로 등록된 규칙을 확인할 수 있습니다. 이 기능은 UFW의 활성화 상태를 변경하지 않습니다.

방화벽의 실제 적용만 끄려면 `LAC_ENABLE_FIREWALL=0`으로 시작합니다. 방화벽 옵션을 지정하지 않으면 일반 설정 변경과 같은 적용 모드를 사용합니다. 이 세션의 샌드박스에서는 `pkexec`가 관리자 권한으로 시작되지 않아 실제 규칙 변경과 인증 창 확인을 실행하지 못했습니다. 자동 테스트는 실행 함수에 전달되는 고정 인자와 처리 결과를 테스트 대역으로 확인합니다.

## 운영 기록

상단 **실행 기록**에서 현재 요청에 사용한 명령과 데이터 원본을 확인합니다. 이전 변경 요청과 실행 결과는 **감사 기록**에서 조회합니다. 운영 서버에서는 학습·실습 주소를 제공하지 않습니다.

## 이 세션의 검증

Ubuntu 22.04.5에서 일반 사용자로 Flask 테스트 클라이언트와 호스트 명령을 사용했습니다. 자원, 계정, 프로세스 및 Journal을 실데이터로 확인했고 네트워크와 systemd의 권한 오류가 화면에 표시되는 경로를 실행했습니다. 구조화된 네트워크 정상 응답, 로그 이스케이프와 그룹 소속의 경계 사례에는 테스트 데이터를 사용했습니다. 방화벽 테스트는 임시 SQLite DB에서 감사 기록과 잘못된 포트 처리 및 서브프로세스 호출 부재를 확인합니다.

현재 실행 샌드박스에서는 TCP 소켓 생성이 차단되어 브라우저 접속 확인이 보류되었습니다. 패키지 저장소 DNS 해석과 Textual 설치가 불가능하여 TUI 탐색 테스트가 건너뛰어졌습니다. 설치 명령을 실행할 수 있는 Ubuntu VM 터미널에서 위의 실행 및 테스트 명령을 사용합니다.
