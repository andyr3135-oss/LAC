<p align="center">
  <img src="docs/screenshots/readme/hero.png" alt="LAC 대표 화면: 대시보드와 서비스 재시작 변경 확인 패널">
</p>

LAC · Linux Administration Center
=================================

**명령어 없이 Ubuntu 호스트를 관리하고, 화면 작업이 실제로 어떤 명령으로 실행되는지 배우는 로컬 관리 콘솔**

Flask 웹 콘솔과 Textual 터미널 화면에서 호스트 상태, 사용자·그룹, 네트워크, 프로세스, systemd 서비스, 방화벽, Journal을 다룹니다. 모든 변경은 **작업 선택 → 변경 미리보기(실행할 명령 표시) → 관리자 인증 후 적용 → 운영체제 재조회 검증** 순서로 진행되고 감사 기록에 남습니다.

![Ubuntu](https://img.shields.io/badge/Ubuntu-22.04-e95420)
![Python](https://img.shields.io/badge/Python-3.10+-3776ab)
![Flask](https://img.shields.io/badge/Flask-Gunicorn-0f766e)
![Textual](https://img.shields.io/badge/TUI-Textual%203.7-5b21b6)
![PolicyKit](https://img.shields.io/badge/권한-PolicyKit%20%C2%B7%20root%20helper-b45309)
![systemd](https://img.shields.io/badge/systemd-NetworkManager%20%C2%B7%20UFW-334155)
![theme](https://img.shields.io/badge/Light%20%2F%20Dark-4%20해상도%20검증-475569)

[작업 흐름](#작업-흐름) · [주요 기능](#주요-기능) · [아키텍처](#아키텍처) · [화면 갤러리](#화면-갤러리) · [검증 기록](#검증-기록) · [로드맵](#개발-진행도와-로드맵) · [빠른 시작](#빠른-시작)

> [!WARNING]
> 실제 시스템을 변경하는 도구입니다. 처음에는 [격리 VM](docs/VM_ADMIN.md)에서 `./scripts/lac-lab`으로 실행하고, 운영 호스트에서는 `LAC_ENABLE_ADMIN=0 LAC_ENABLE_FIREWALL=0 ./run.sh`로 미리보기만 켜서 확인하세요.

> [!IMPORTANT]
> 서버는 일반 계정과 루프백 주소로만 실행되며 세션·CSRF·PolicyKit 권한 경계를 유지합니다. Ubuntu 데스크톱의 PolicyKit 인증 창 승인 흐름은 추가 검증이 남아 있습니다.

<p align="center"><img src="docs/screenshots/readme/dashboard.png" alt="대시보드: 교대 점검, CPU·메모리·디스크·네트워크 카드, 실시간 자원 추이, 호스트 정보"></p>

작업 흐름
--------

```mermaid
flowchart LR
    A["작업 선택<br/>서비스 · 계정 · 방화벽 …"] --> B["변경 미리보기<br/>실행할 명령과 위험 표시"]
    B --> C{"확인란 + 관리자 인증<br/>PolicyKit"}
    C --> D["root 권한 도구<br/>인수 재검사 · argv 실행"]
    D --> E["운영체제 재조회<br/>상태 · 포트 · HTTP 응답"]
    E --> F[("감사 기록<br/>명령 · 결과 · 소요 시간")]
    D -. 네트워크 · 방화벽 .-> G["3분 자동 복구 타이머<br/>유지 선택 시 확정"]
```

| 단계 | 화면 | 터미널에서 같은 확인 |
| --- | --- | --- |
| ① 선택 | 서비스·사용자·그룹·패키지·네트워크·방화벽 작업 | — |
| ② 미리보기 | 실행할 명령, 위험 수준, 영향 범위 | 표시된 명령을 복사해 직접 실행 가능 |
| ③ 적용 | 확인란 선택 후 관리자 인증 | `sudo` 대신 PolicyKit |
| ④ 검증 | 실행 상태와 응답 준비를 구분해 재조회 | `systemctl status`, `getent`, `ufw status numbered` |
| ⑤ 기록 | 감사 기록과 CLI 실행 기록 | 결과·종료 코드·소요 시간 |

<table>
  <tr><th>서비스 재시작 · 변경 내용 확인</th><th>시작 직후 종료한 서비스의 원인 로그</th></tr>
  <tr>
    <td><img src="docs/screenshots/readme/service-readiness.png" alt="서비스 재시작 미리보기와 응답 확인 명령"></td>
    <td><img src="docs/screenshots/readme/service-failure.png" alt="실패 판정, 종료 코드와 작업 이후 로그"></td>
  </tr>
</table>

주요 기능
--------

| 영역 | 기능 | 엔진 | 상태 |
| --- | --- | --- | --- |
| 대시보드 | 교대 점검, CPU·RAM·Swap·디스크·네트워크, 실시간 추이, 인수인계 저장 | /proc · psutil 계열 조회 | 구현 |
| 서비스 | 상태 집계·검색, 시작·중지·재시작·다시 읽기·자동 시작, 응답 준비 확인, 실패 원인 로그 | systemd · journalctl | VM 검증 |
| 사용자·그룹 | 생성·삭제·기본 그룹, 잠금·해제, 다음 로그인 때 변경하는 비밀번호 재설정, 그룹 소속 | getent · useradd · usermod · chpasswd | VM 검증 |
| 네트워크 | 주소·라우트·포트, NetworkManager 고정 IPv4·DHCP 전환, 체크포인트 자동 복구 | ip · nmcli · ss | VM 검증 |
| 방화벽 | UFW 허용·차단, 규칙 백업과 3분 복구, nftables·iptables 조회 | ufw · systemd 타이머 | VM 검증 |
| 침해 대응 SOC | SSH 인증 실패 집계, 사건 조사·종결, IP 차단 절차 | journalctl · ufw | 구현 |
| 프로세스·포트 | 정렬·필터, 본인 소유 프로세스 종료 요청 | ps · ss | 구현 |
| 패키지·예약 | 운영 도구 설치·제거, 개별 업데이트, 목록 갱신·다운로드·재부팅 1회·반복 예약 | apt · dpkg · systemd-run · 타이머 | VM 검증 |
| 스토리지 | 블록 장치·마운트, UDisks 읽기 전용 연결·해제 | lsblk · udisksctl | VM 검증 |
| 파일 | 홈 탐색기, 편집·권한·소유권, 암호화(AES-256-GCM·GPG)·압축·백업·무결성 | Python · gpg | 구현 |
| 운영 기록 | 감사 기록, 실행 기록(CLI 대조), Journal 필터 | SQLite · journalctl | 구현 |
| 터미널 화면 | 같은 조회를 Textual TUI로 제공 | Textual | 구현 |

아키텍처
--------

```mermaid
flowchart LR
    U["사용자"] --> W["웹 콘솔<br/>Flask · Jinja · 공통 디자인 토큰"]
    U --> T["터미널 화면<br/>Textual TUI"]
    W -->|"세션 · CSRF · 루프백"| C["core/<br/>공통 조회 · 작업 정의 · 위험 수준"]
    T --> C
    C -->|argv 조회| OS["Ubuntu<br/>systemd · NetworkManager · UFW · UDisks"]
    C -->|"PolicyKit 승인"| H["root 권한 도구<br/>/usr/local/libexec/lac/control"]
    H --> OS
    C --> A[("감사 DB<br/>SQLite")]
```

- 라우트는 시스템 명령을 직접 호출하지 않고 `core/`의 공통 작업 정의만 사용합니다. 명령은 셸 없이 argv로 실행합니다.
- 권한 도구는 허용된 작업과 인수를 다시 검사하며 UID·GID 범위, 콘솔 계정, 관리자 그룹을 보호합니다.
- 비밀번호는 표준 입력으로만 전달하고 감사 기록·세션·실행 기록에 남기지 않습니다.

화면 갤러리
----------

### 서비스와 프로세스

<table>
  <tr><th>서비스</th><th>프로세스·포트</th></tr>
  <tr>
    <td><img src="docs/screenshots/readme/services.png" alt="systemd 서비스 집계, 목록과 상세"></td>
    <td><img src="docs/screenshots/readme/processes.png" alt="수신 포트와 프로세스 목록"></td>
  </tr>
  <tr><th>프로세스 종료 요청 · 변경 확인</th><th>대시보드 다크 테마</th></tr>
  <tr>
    <td><img src="docs/screenshots/readme/term.png" alt="프로세스 종료 요청 미리보기와 CLI 실행 기록"></td>
    <td><img src="docs/screenshots/readme/dashboard-dark.png" alt="다크 테마 대시보드"></td>
  </tr>
</table>

### 계정과 보안

<table>
  <tr><th>사용자</th><th>비밀번호 재설정</th></tr>
  <tr>
    <td><img src="docs/screenshots/readme/accounts.png" alt="사용자 선택과 그룹 소속"></td>
    <td><img src="docs/screenshots/readme/password-form.png" alt="다음 로그인 때 변경을 요구하는 비밀번호 재설정"></td>
  </tr>
  <tr><th>방화벽</th><th>침해 대응 SOC</th></tr>
  <tr>
    <td><img src="docs/screenshots/readme/firewall.png" alt="방화벽 정책 조회와 규칙 작성 단계"></td>
    <td><img src="docs/screenshots/readme/soc.png" alt="SSH 인증 실패 사건 집계와 조사 도구"></td>
  </tr>
</table>

### 파일과 시스템 설정

<table>
  <tr><th>파일 탐색기</th><th>암호화 · 무결성 검사</th></tr>
  <tr>
    <td><img src="docs/screenshots/readme/files.png" alt="홈 폴더 트리, 파일 목록과 항목 상세"></td>
    <td><img src="docs/screenshots/readme/tools-protection.png" alt="AES·GPG 암호화와 SHA-256 비교"></td>
  </tr>
  <tr><th>시스템 설정</th><th>정해진 작업 · 매일/매주 반복 예약</th></tr>
  <tr>
    <td><img src="docs/screenshots/readme/manage.png" alt="전원 관리, 예약 작업, 작업 선택"></td>
    <td><img src="docs/screenshots/readme/job-repeat.png" alt="패키지 목록 갱신 매주 반복 예약 미리보기"></td>
  </tr>
</table>

<table>
  <tr><th>감사 기록</th></tr>
  <tr><td><img src="docs/screenshots/readme/audit.png" alt="관리 요청 이력과 결과"></td></tr>
</table>

화면은 `python -m tests.check_console_browser`가 임시 감사 DB와 시험용 계정·서비스·파일 데이터로 촬영했습니다(1440×900, 실제 적용 차단). 실제 IP·Journal·디스크 구성이 드러나는 네트워크·로그·스토리지 화면은 싣지 않았습니다.

검증 기록
--------

| 날짜 | 범위 | 결과 |
| --- | --- | --- |
| 2026-12-22 | 격리 VM 설치 갱신, 1분 후 재부팅 예약의 실제 실행(부팅 ID 변경) | 통과 |
| 2026-12-22 | 공통 디자인 현대화, 4개 해상도 × 두 테마 | Playwright 통과·육안 검토 |
| 2026-12-22 | 비밀번호 재설정과 정해진 작업 1회·반복 예약 | VM 권한 도구 확인 |
| 2026-12-22 | 서비스 실행 상태와 응답 준비 분리, 시작 직후 종료 판정과 원인 로그 | VM 코어 실측 |
| 2026-12-22 | 격리 VM 네트워크 단절 자동 복구, ext4 읽기 전용 마운트 | 통과 |
| 2026-12-21 | 관리자 작업 16종 권한 검사·실행 후 검증, 격리 VM 실행기 | 통과 |

[전체 검증 기록](VERIFICATION.md) · [현재 범위](PROJECT_STATUS.md) · [요구사항](docs/REQUIREMENTS.md)

개발 진행도와 로드맵
------------------

| 단계 | 내용 | 상태 |
| --- | --- | --- |
| 1 | 조회 콘솔(웹·TUI), 감사 기록 | 완료 |
| 2 | 관리자 작업 16종, 파일 보호·백업, SOC | 완료 |
| 3 | 네트워크·방화벽 자동 복구, 서비스 응답 확인, 정해진 작업 예약 | 격리 VM 검증 |
| 남은 검증 | 데스크톱 PolicyKit 창 승인 흐름, 실제 DHCP 임대, 물리 디스크, 개별 업데이트 실행 | 진행 예정 |
| 다음 | LAC 기반 터미널 제품 TAC(SSH 원격 접속·SFTP 전송) | 계획 |

빠른 시작
--------

### 1. 격리 VM에서 먼저

```bash
./scripts/lac-lab
```

최초 실행 때 VM 관리자 암호와 LAC 로그인 암호를 따로 정합니다. 준비 완료 안내가 나오면 시험 콘솔을 엽니다.

### 2. Ubuntu 호스트

```bash
./install.sh
.venv/bin/python -m web.setup
./run.sh
```

브라우저에서 `http://127.0.0.1:8000/`을 엽니다. 미리보기만 쓰려면 `LAC_ENABLE_ADMIN=0 LAC_ENABLE_FIREWALL=0 ./run.sh`.

### 3. 검증

```bash
python3 -m unittest discover -v
python -m tests.check_console_browser
```

상세 안내
========

## 클라우드 보안 프로젝트와 개인 LLM Wiki

LAC는 인프라 운영을 배우는 첫 번째 프로젝트입니다. 개발하면서 발견한 문제와 판단 근거를 개인 LLM Wiki에 모아 다른 제품의 설계와 검증에 활용합니다.

| 과정 | 프로젝트와 목표 |
| --- | --- |
| 인프라 기초 | Linux, 네트워크, 서버, 클라우드 |
| ① LAC | 호스트 상태와 화면을 대조하고 관리 작업의 실제 결과를 확인합니다. |
| ② TAC | SSH 원격 접속과 SFTP 전송의 성공·중단·복구를 확인할 예정입니다. |
| ③ Data Studio | 개인 자유주제로 데이터 분석과 회선 용량 판정 근거를 추적합니다. |
| ④ ITOC | 기업 IT 요청의 접수, 배정, 처리, 종결과 역할별 접근을 다룰 예정입니다. |
| 개인 LLM Wiki | 현재 LAC와 Data Studio를 비교하고 있습니다. 네 제품의 기록이 모이면 공통 표준을 정하고 기존 제품 한 개 이상을 개선해 같은 조건에서 다시 시험합니다. |
| ⑤ 보안 제품 | 개선 경험으로 개발 지시서를 작성하고 방화벽 관리, 보안 점검, 보안 관제 또는 직접 기획한 주제 중 하나를 구현합니다. |
| 발표와 포트폴리오 | 문제를 발견한 원문, 선택 이유, 수정 전후의 차이와 검증 한계를 공개 가능한 범위에서 설명합니다. 멀티 에이전트는 선택 심화 과정입니다. |

첫 비교 질문은 **화면에 0이 보이면 어떤 근거를 확인해야 할까?** 입니다. LAC의 실패 서비스 수는 목록 조회에 성공했을 때만 해석할 수 있습니다. Data Studio에서는 초과 표본이 0개여도 사용률이 목표에 정확히 도달할 수 있습니다. 두 사례를 바탕으로 관측 범위와 판정 조건을 함께 표시하는 기준을 검토합니다. [LAC의 검증 기록](VERIFICATION.md)

## 격리 VM에서 먼저 실행

시험 VM이 준비된 PC에서는 일반 계정 터미널에서 `./scripts/lac-lab`을 실행합니다. 최초 실행 때 VM 관리자 암호와 LAC 로그인 암호를 따로 정합니다. 터미널이 준비 완료를 알리면 [시험 콘솔](http://127.0.0.1:25439)을 열고 서비스에서 `lac-check.service`를 선택합니다. 관리자 작업은 실행한 터미널에서 승인합니다. VM 디스크·SSH 키·암호는 저장소에 포함하지 않습니다.

[격리 VM 사용법과 시험 범위](docs/VM_ADMIN.md) · [검증 기록](VERIFICATION.md)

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
| 서비스 | systemd 서비스 시작·중지·재시작·설정 다시 읽기·자동 시작 설정과 해제 | `systemctl status UNIT` |
| 패키지 | 허용 목록의 운영 도구 11종 설치·제거 | `dpkg-query -W PACKAGE` |

새 사용자 비밀번호 로그인은 잠긴 상태로 생성됩니다. 관리자가 비밀번호 로그인을 설정하려면 VM 터미널에서 `sudo passwd USER`를 실행합니다. 목록에는 `/etc/login.defs`의 일반 사용자·그룹 범위를 적용하고 권한 도구는 UID와 GID가 1000 이상 60000 미만인지 다시 검사합니다. 콘솔 실행 계정과 관리자 그룹은 계정·그룹 변경에서 제외합니다. NetworkManager가 연결을 관리하는 VM에서 프로필을 변경할 수 있습니다. 프로필 저장과 활성화는 별도 작업이며, 활성화하면 네트워크 연결이 잠시 끊길 수 있습니다.

계정·그룹·서비스·패키지 설치와 제거 16개 작업은 동일한 정의로 명령을 검토하고 권한 도구에서 인수를 재검사합니다. 실행 후 운영체제를 다시 조회해 결과를 기록합니다. 서비스의 실행 상태와 자동 시작 설정을 구분합니다. 포트와 HTTP 응답은 별도로 확인해야 합니다.

## 파일 보호 및 복원

파일 탐색기에서 현재 사용자 소유의 일반 파일을 선택하고 **암호화 · 압축 · 백업**을 누릅니다. 선택 파일은 최대 20개, 합계 16 MiB입니다. SHA-256 비교, ZIP·TAR·TAR.GZ·TAR.XZ 백업과 복원, AES-256-GCM 또는 GPG를 이용한 ZIP 암호화를 제공합니다. LAC에서 만든 .lac 또는 .zip.gpg 파일 하나를 선택하면 복호화할 수 있습니다. 암호를 분실하면 복구할 수 없습니다. 결과는 현재 위치의 새 폴더에 저장됩니다. 하위 폴더와 링크는 복원하지 않습니다.

매일 백업은 서버 현지 시각에 지정한 경로의 최신 일반 파일을 암호화하지 않은 ZIP으로 저장합니다. 같은 저장소에 보관되므로 디스크 장애에 대비한 별도 사본이 필요합니다. LAC 워커가 최대 5개 예약을 처리하며 각 예약은 실패 포함 7회 시도합니다. 서버 중단 중 놓친 일정은 재시작 후 한 번 실행합니다. 예약을 삭제해도 이미 시작한 작업과 기존 파일은 유지됩니다.

## 패키지와 스토리지

**패키지**에서 설치된 패키지 이름·버전·아키텍처를 검색합니다. 운영 도구 목록의 설치 또는 제거를 선택하면 대상과 변경 내용을 미리 볼 수 있습니다. 설치 시 설정된 APT 저장소와 의존성에 따라 결과가 달라집니다.

**스토리지**는 블록 장치와 마운트별 용량을 조회합니다. UDisks 권한 정책에 따라 별도 디스크의 파티션을 읽기 전용으로 연결하고 해제합니다. 격리 VM에서 ext4 가상 디스크를 시험했습니다.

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

방화벽의 실제 적용만 끄려면 `LAC_ENABLE_FIREWALL=0`으로 시작합니다. 방화벽 옵션을 지정하지 않으면 일반 설정 변경과 같은 적용 모드를 사용합니다. 격리 VM에서는 터미널 인증으로 시험 규칙을 적용하고 타이머 만료 후 두 규칙 파일이 원상 복구되는지 확인했습니다. 별도 시험망에서도 NetworkManager의 3분 자동 복구 뒤 기존 주소와 통신이 돌아오는지 확인했습니다. 데스크톱 인증 창은 추가 검증이 필요합니다.

## 운영 기록

상단 **실행 기록**에서 현재 요청에 사용한 명령과 데이터 원본을 확인합니다. 이전 변경 요청과 실행 결과는 **감사 기록**에서 조회합니다. 운영 서버에서는 학습·실습 주소를 제공하지 않습니다.

## 이 세션의 검증

Ubuntu 22.04.5에서 일반 사용자로 Flask 테스트 클라이언트와 호스트 명령을 사용했습니다. 자원, 계정, 프로세스 및 Journal을 실데이터로 확인했고 네트워크와 systemd의 권한 오류가 화면에 표시되는 경로를 실행했습니다. 구조화된 네트워크 정상 응답, 로그 이스케이프와 그룹 소속의 경계 사례에는 테스트 데이터를 사용했습니다. 방화벽 테스트는 임시 SQLite DB에서 감사 기록과 잘못된 포트 처리 및 서브프로세스 호출 부재를 확인합니다.

프로젝트 가상환경에서 Textual 탐색을 포함한 회귀 시험을 실행합니다. `python -m tests.check_console_browser`는 실제 적용을 차단한 브라우저 시험입니다. 격리 VM에서 별도로 확인한 작업은 검증 기록을 참조하세요.

## 기본 제어 권한 도구 설치

프로젝트 루트에서 아래 명령으로 검토한 도구를 설치한다. 서버와 브라우저는 일반 사용자로 유지한다. 운영 서버에서 시험하기 전에 별도 Ubuntu VM에서 정책과 복구를 검증한다. 도구를 변경했다면 설치를 다시 실행한다.

```bash
sudo install -D -o root -g root -m 0755 core/lac_admin.py /usr/local/libexec/lac/control
```

설치 후 화면을 새로고침한다. PolicyKit 인증이 필요하다. 계정·그룹 관리, 서비스 관리, 패키지 설치·제거와 NetworkManager 프로필 변경에는 현재 소스와 일치하는 도구가 필요하다. 이전 버전만 있으면 해당 작업은 미리보기에서 멈춘다. 계정 잠금·비밀번호 재설정, 소유권, 전원, APT 업데이트, 정해진 작업 예약, 네트워크, UFW 변경과 SOC 차단에도 도구가 필요하다. 기존 UFW 직접 실행 경로도 복구 기능을 거치도록 변경했다. UFW는 활성 상태에서만 변경한다. 파일 편집에는 별도 도구가 필요 없으며 마운트는 UDisks 권한 정책을 따른다.

- 사용자 설정에서 비밀번호 로그인을 잠그거나 해제한다. 기존 세션과 키 인증은 유지된다. 콘솔 계정과 시스템 계정은 제외한다.
- 비밀번호 재설정은 적용 단계에서 새 비밀번호를 두 번 입력하고, 사용자가 다음 로그인 때 직접 바꾸도록 요구한다. 비밀번호는 표준 입력으로만 권한 도구에 전달하며 감사 기록·세션·실행 기록에 남기지 않는다. 잠긴 계정은 재설정 후 잠금이 풀린다.
- 파일 탐색기는 홈의 소유 파일을 UTF-8로 읽고 LF 줄바꿈으로 저장한다. 크기는 16 KiB 이하다. 하드 링크, 숨김 경로, 특수 권한, 확장 속성이 있으면 편집을 거부한다. 소유권 변경은 일반 사용자·그룹으로 한정한다.
- 시스템 설정에서 즉시 종료·재부팅, 1~1440분 후 전원 작업, 예약 취소를 선택한다. 취소하면 콘솔 외부에서 만든 전원 예약도 취소할 수 있다. 즉시 전원 작업은 요청 전송 후 연결이 끊길 수 있다.
- 스토리지는 시스템 디스크와 미디어 경로 밖에 마운트된 디스크를 제외한다. 루트 디스크를 식별하지 못하면 실행을 막는다. 별도 디스크의 파일시스템 UUID가 있는 미사용 파티션을 읽기 전용으로 연결하고 미디어 경로의 단일 마운트만 해제한다. 포맷·파티션 삭제 기능은 없다. [시험 VM의 로그인 세션과 UDisks 승인](docs/VM_ADMIN.md#네트워크와-디스크-시험-조건)을 참고한다.
- 네트워크와 방화벽은 한 번에 하나만 변경한다. 정책 백업 또는 NetworkManager 체크포인트를 준비하고 systemd 복구 타이머를 등록한 뒤 적용한다. 연결과 정책을 확인하고 3분 안에 변경 유지를 선택해 인증한다. 즉시 복구도 가능하다. 대기 중에는 다른 도구로 정책을 편집하거나 재부팅하지 않는다. UFW 복구는 백업한 사용자 규칙 두 파일 전체를 되돌린다. /run에 저장한 백업과 임시 타이머는 호스트 재부팅을 견디지 못한다. 복구 실패 시 현장 콘솔에서 정책과 타이머 상태를 확인한다.
- 패키지 목록에서 후보 버전과 변경 예정 패키지를 확인하고 개별 업데이트를 요청한다.
- 시스템 설정의 예약 작업은 패키지 목록 갱신, 설치 전 다운로드, 시스템 재부팅 중 하나를 고르고 시각만 정한다. 몇 분 후 또는 다음 24시간 안의 지정 시각 1회 예약은 재부팅하면 사라진다. 매일·매주 반복 예약은 systemd 타이머로 저장되어 재부팅 후에도 유지되며 해제하면 단위 파일을 삭제한다. 임의 명령은 예약할 수 없다.
