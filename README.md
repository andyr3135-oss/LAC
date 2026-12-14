# Linux Administration Center

Ubuntu VMware 실습용 로컬 관리 콘솔입니다. Flask 웹 화면과 Textual 터미널 화면에서 호스트 상태, 사용자와 그룹, 네트워크, 프로세스, systemd 서비스, Journal을 조회할 수 있습니다.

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

이 VM에서 기존 시스템 Flask를 사용해 실행했다면 `.lac-venv/bin/python`을 사용할 수도 있습니다. 실제 적용은 기본으로 켜집니다. VM 브라우저에서 http://127.0.0.1:8000/manage 를 열고 작업을 고른 뒤 **변경 내용 확인 → 확인란 → 적용** 순서로 진행합니다. 관리자 암호는 Ubuntu의 PolicyKit 창에서 입력합니다. 설정 변경을 미리보기로만 실습하려면 `LAC_ENABLE_ADMIN=0`으로 실행합니다.

| 분야 | 지원 작업 | 터미널에서 확인 |
| --- | --- | --- |
| 사용자 | 홈을 포함한 계정 생성, 홈을 보존하는 계정 제거, 기본 그룹 변경 | `getent passwd USER`, `id USER` |
| 그룹 | 생성, 이름 변경, 제거, 보조 그룹 소속 추가·제거 | `getent group GROUP`, `id USER` |
| 파일 권한 | 현재 계정이 소유한 홈 디렉터리 내 파일·디렉터리 한 항목의 8진수 권한 변경 | `stat -c '%a %n' -- 경로` |
| 네트워크 | NetworkManager 연결 프로필의 고정 IPv4·게이트웨이 저장, DHCP 전환, 프로필 활성화 | `nmcli connection show`, `ip address` |
| 서비스 | systemd 서비스 시작·중지·재시작 | `systemctl status UNIT` |
| 패키지 | cowsay, sl, tree 설치·제거 | `apt-cache policy PACKAGE` |

새 사용자 비밀번호 로그인은 잠긴 상태로 생성됩니다. 관리자가 비밀번호 로그인을 설정하려면 VM 터미널에서 `sudo passwd USER`를 실행합니다. 일반 사용자와 그룹의 판별에는 `/etc/login.defs`의 UID/GID 범위를 사용합니다. NetworkManager가 연결을 관리하는 VM에서 프로필을 변경할 수 있습니다. 프로필 저장과 활성화는 별도 작업이며, 활성화하면 네트워크 연결이 잠시 끊길 수 있습니다.

이 세션에서는 임시 파일을 실제로 `000`에서 `640`으로 변경해 확인했습니다. VM 실행 샌드박스는 PolicyKit의 권한 상승과 NetworkManager 버스 연결을 막으므로 계정·그룹·서비스·네트워크 변경은 명령 구성과 인증 호출을 테스트 대역으로 검증했습니다.

## 웹 실습 실행

파일 권한, 패키지, 예약 작업, 스토리지, 암호화, 압축, 백업, 무결성, 시스템 로그 메뉴에서 **실습 시작**을 누릅니다. 오른쪽 패널에 실행할 작업과 입력값이 나타납니다. 결과에는 실제 출력과 확인 단계가 표시되며, 압축·백업·암호화·무결성 실습에서는 결과 파일을 내려받을 수 있습니다. 브라우저에서 획득한 실습 결과는 24시간 동안 영역별 최근 다섯 건까지 조회할 수 있습니다.

- 파일 권한, ext4 및 LUKS 이미지, 파일 암호화, 압축, 백업과 해시 계산은 각 실행에 생성한 임시 실습 경로를 사용합니다. ext4와 LUKS는 이미지 초기화와 메타데이터 확인을 지원합니다.
- 예약 작업 등록·제거는 서버를 실행한 일반 계정의 crontab에서 앱이 만든 실습 항목을 관리합니다. 로그 확인에는 cron과 Journal이 동작하며 조회 권한이 있는 Ubuntu 환경이 필요합니다.
- 시스템 로그 실습에는 `logger`와 실제 로그 서비스가 필요합니다. 일반적인 Ubuntu 환경에서 GPG는 `gpg-agent`를 사용하고, LUKS 실습에는 `cryptsetup`이 필요합니다. 압축 형식과 백업 방식에 따라 `zip`, `unzip`, `xz-utils`, `rsync`가 필요합니다.
- 패키지 상태·APT 모의 설치는 일반 계정에서 실행할 수 있습니다. 실제 설치·제거에는 Ubuntu PolicyKit 인증이 필요합니다.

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

## 수업 데모

Ubuntu 상태를 점검할 때 여러 명령의 출력을 직접 비교해야 하는 문제를 다룹니다. `core/`는 Linux 데이터를 읽고 공통 표와 상태를 반환합니다. `web/`는 Flask와 Jinja로 HTML을 렌더링하고 `tui/`는 Textual로 같은 데이터를 표시합니다. 공유 조회 함수 덕분에 명령, 해석 기준, 오류 처리가 두 화면에서 일치합니다.

오른쪽 **CLI 실행 기록**에서 현재 화면 요청에 사용한 명령, 직접 읽은 데이터 원본, 처리 결과를 확인할 수 있습니다. 사용자나 그룹을 선택해 조회한 뒤 `getent passwd`와 `getent group`을 웹 결과와 비교합니다. 명령 출력은 본문 표에서 확인하며, 명령어 가이드의 예시와 방화벽 미리보기는 실행 기록에 포함되지 않습니다.

수업 자료 `Linux_Administration_Center.html`의 6절에서 소개하는 18개 관리 분야를 웹 메뉴에서 찾을 수 있습니다. 조회 화면, 실제 작업 및 미리보기, 명령어 가이드, 감사 기록을 영역별로 제공합니다. 마운트별 용량은 대시보드에서 확인합니다. 터미널에서 감사 DB를 직접 조회하려면 Ubuntu의 `sqlite3` 패키지가 필요합니다.

1. Dashboard를 열고 `hostname`, `free -m`, `df -hP` 결과와 비교합니다.
2. 사용자 메뉴에서 본인 계정을 검색하고 그룹 소속을 `id USER`와 비교합니다. 그룹 메뉴의 선택 상자에서 그룹을 고르고 조회를 누르면 기본·보조 소속 계정을 각각 확인할 수 있습니다. 선택지가 많다면 그룹 검색을 펼쳐 이름이나 GID로 좁힙니다. TUI에서는 Groups의 행에서 Enter를 누릅니다.
3. Network의 수신 대기 포트와 Services 상태를 각각 `ss -H -lntu`, `systemctl list-units --type=service`로 확인합니다. Logs에서 서비스와 심각도를 선택하고 키워드로 결과를 좁힙니다.
4. Firewall에서 TCP 443 허용 미리보기를 생성해 **SIMULATION** 문구와 감사 기록을 확인합니다. 범위를 벗어난 포트도 입력해 검증을 확인합니다.
5. TUI에서 `m`으로 모듈을 선택하고 웹과 동일한 시스템 데이터를 확인합니다.

## 이 세션의 검증

Ubuntu 22.04.5에서 일반 사용자로 Flask 테스트 클라이언트와 호스트 명령을 사용했습니다. 자원, 계정, 프로세스 및 Journal을 실데이터로 확인했고 네트워크와 systemd의 권한 오류가 화면에 표시되는 경로를 실행했습니다. 구조화된 네트워크 정상 응답, 로그 이스케이프와 그룹 소속의 경계 사례에는 테스트 데이터를 사용했습니다. 방화벽 테스트는 임시 SQLite DB에서 감사 기록과 잘못된 포트 처리 및 서브프로세스 호출 부재를 확인합니다.

현재 실행 샌드박스에서는 TCP 소켓 생성이 차단되어 브라우저 접속 확인이 보류되었습니다. 패키지 저장소 DNS 해석과 Textual 설치가 불가능하여 TUI 탐색 테스트가 건너뛰어졌습니다. 설치 명령을 실행할 수 있는 Ubuntu VM 터미널에서 위의 실행 및 테스트 명령을 사용합니다.
