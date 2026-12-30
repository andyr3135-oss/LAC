<p align="center">
  <img src="docs/screenshots/readme/hero.webp" alt="PLAC 대표 화면: 대시보드와 서비스 재시작 변경 확인 패널">
</p>

PLAC · Linux Administration Center
====================================

**명령어 없이 Ubuntu 호스트를 관리하고, 화면 작업이 실제로 어떤 명령으로 실행되는지 배우는 로컬 관리 콘솔**

Flask 웹 콘솔과 Textual 터미널 화면에서 호스트 상태, 사용자·그룹, 네트워크, 프로세스, systemd 서비스, 방화벽, Journal을 다룹니다. 모든 변경은 **작업 선택 → 변경 미리보기(실행할 명령 표시) → 관리자 인증 후 적용 → 운영체제 재조회 검증** 순서로 진행되고 감사 기록에 남습니다.

`Ubuntu 22.04` `Python 3.10+` `Flask Gunicorn` `TUI Textual 3.7` `권한 PolicyKit · root helper` `systemd NetworkManager · UFW` `Light / Dark 4 해상도 검증`

[작업 흐름](#작업-흐름) · [주요 기능](#주요-기능) · [아키텍처](#아키텍처) · [화면 갤러리](#화면-갤러리) · [검증 기록](#검증-기록) · [로드맵](#개발-진행도와-로드맵) · [빠른 시작](#빠른-시작)

**발표 자료** · [PLAC PPT](docs/presentation/PLAC.pptx) · [PDF](docs/presentation/PLAC.pdf) (10장, 시연 영상은 PPT에 포함, 글꼴은 [Pretendard](https://github.com/orioncactus/pretendard))

**네 제품이 이어지는 흐름** · PLAC 감지 → PIOC 접수 → PTAC 처리 → PDAS 보고서

<p align="center"><a href="https://raw.githubusercontent.com/andyr3135-oss/Portfolio-Data/main/docs/screenshots/four-products-demo.gif"><img src="docs/screenshots/readme/four-products-demo.webp" alt="PLAC가 멈춘 웹 서비스를 찾아 PIOC에 접수하고, 담당자가 PTAC로 고친 뒤 PDAS 월간 보고서에 집계되는 시연 (정지 그림, 누르면 재생)" width="640"></a><br>▶ 그림을 누르면 시연이 재생됩니다 (2.3MB)</p>

격리한 시험 서버와 가상 데이터로 촬영했고 기다리는 시간은 줄였습니다.

> [!WARNING]
> 실제 시스템을 변경하는 도구입니다. 처음에는 [격리 VM](docs/VM_ADMIN.md)에서 `./scripts/lac-lab`으로 실행하고, 운영 호스트에서는 `LAC_ENABLE_ADMIN=0 LAC_ENABLE_FIREWALL=0 ./run.sh`로 미리보기만 켜서 확인하세요.

> [!IMPORTANT]
> 서버는 일반 계정과 루프백 주소로만 실행되며 세션·CSRF·PolicyKit 권한 경계를 유지합니다. Ubuntu 데스크톱의 PolicyKit 인증 창 승인 흐름은 추가 검증이 남아 있습니다.

<p align="center"><img src="docs/screenshots/readme/dashboard.webp" alt="대시보드: 교대 점검, CPU·메모리·디스크·네트워크 카드, 실시간 자원 추이, 호스트 정보"></p>

작업 흐름
--------

방화벽 규칙 하나를 바꿀 때 누가 무엇을 하는지 나타낸 그림입니다. 누르면 크게 보입니다.

<p align="center"><a href="docs/screenshots/readme/swimlane.webp"><img src="docs/screenshots/readme/swimlane.webp" alt="스윔레인: 방화벽 규칙 하나가 관리자, PLAC, Ubuntu 서버를 오가며 선택, 미리보기, 확인, 준비, 적용, 유지·복구 순서로 바뀌고 단계마다 감사 기록이 남는다"></a></p>

서비스와 계정 같은 다른 작업도 미리보기, 관리자 인증, 다시 확인, 기록 순서는 같습니다. 3분 자동 복구는 네트워크와 방화벽 변경에만 있습니다.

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
    <td><img src="docs/screenshots/readme/service-readiness.webp" alt="서비스 재시작 미리보기와 응답 확인 명령"></td>
    <td><img src="docs/screenshots/readme/service-failure.webp" alt="실패 판정, 종료 코드와 작업 이후 로그"></td>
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
| 장애 접수 | 이 PC와 PTAC에 등록한 다른 서버에서 실패한 서비스, 디스크·메모리 부족, 접속 안 됨을 감지해 PIOC에 요청으로 접수, 정상으로 돌아오면 알림, PIOC가 꺼져 있으면 보관 후 전송 | systemctl · journalctl · statvfs · /proc · ssh · PIOC | VM 검증 |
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

화면 13장은 [PLAC 화면 모음](docs/SCREENS.md)에 따로 두었습니다. 서비스·계정·보안·파일·설정과 감사 기록 화면입니다.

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
| 다음 | PLAC 기반 터미널 제품 [PTAC](https://github.com/andyr3135-oss/Terminal-Access-Center-TAC)(SSH 원격 접속·SFTP 전송) | 첫 개발판 공개 |

빠른 시작
--------

### 1. 격리 VM에서 먼저

```bash
./scripts/lac-lab
```

최초 실행 때 VM 관리자 암호와 PLAC 로그인 암호를 따로 정합니다. 준비 완료 안내가 나오면 시험 콘솔을 엽니다.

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

사용 안내
========

### 화면별로 할 수 있는 일

| 화면 | 할 수 있는 일 | 알아 둘 점 |
| --- | --- | --- |
| 대시보드 | CPU·메모리·디스크·네트워크 사용량, 실패한 서비스, 교대 점검과 인수인계 저장 | 숫자를 누르면 관련 화면으로 이동합니다 |
| 서비스 | 서비스 켜기·끄기·다시 시작, 컴퓨터를 켤 때 자동 시작 | 포트를 입력하면 실제로 요청을 받을 수 있는지까지 확인합니다 |
| 프로세스·포트 | 실행 중인 프로그램과 열린 포트 확인, 내 프로그램 종료 | 다른 계정의 프로그램은 종료할 수 없습니다 |
| 사용자·그룹 | 계정 만들기·삭제, 비밀번호 잠금·재설정, 그룹 가입·탈퇴 | 계정을 삭제해도 홈 폴더는 남습니다. 콘솔을 실행한 계정은 바꿀 수 없습니다 |
| 네트워크 | 주소 확인, 고정 IP·자동(DHCP) 전환 | 3분 안에 ‘유지’를 누르지 않으면 원래 설정으로 자동 복구됩니다 |
| 방화벽 | 포트 열기·막기 | 네트워크와 같이 3분 자동 복구가 있습니다 |
| 침해 대응 SOC | 반복된 SSH 로그인 실패를 사건으로 모으고 조사·차단 | 정상 활동이면 담당자가 종결합니다 |
| 장애 접수 | PIOC와 연결해 멈춘 서비스와 디스크·메모리 부족을 자동으로 접수 | PIOC의 설정 → 연결에서 만든 키를 한 번 붙여 넣습니다. 연결 전부터 실패한 서비스는 접수하지 않지만, 이미 부족한 디스크와 메모리는 접수합니다. 서비스는 최근 로그 6줄을 비밀번호 형식은 가리고 함께 보냅니다. 디스크·메모리는 90% 이상이면 부족으로 보며 기준을 바꾸거나 끌 수 있습니다. 네트워크 드라이브와 USB는 보지 않습니다. 다른 서버는 PTAC에 등록하고 호스트 키를 확인한 뒤 ‘다른 서버’에서 고릅니다. 키로 로그인되는 Linux 서버만 되며, PTAC에 등록한 계정으로 정해진 조회 명령만 실행하고 sudo는 쓰지 않습니다 |
| 패키지 | 운영 도구 설치·제거, 업데이트, 목록 갱신·재부팅 예약 | 예약은 정해진 작업 중에서 고르고 시각만 정합니다 |
| 스토리지 | 디스크 사용량, 추가 디스크를 읽기 전용으로 연결·해제 | 포맷이나 삭제 기능은 없습니다 |
| 파일 탐색기 | 홈 폴더 탐색, 편집, 권한 변경, 암호화·압축·백업·무결성 비교 | 암호를 잊으면 암호화한 파일을 되살릴 수 없습니다 |
| 시스템 로그·감사 기록 | 서비스 로그 찾기, PLAC로 한 모든 변경의 결과 | 비밀번호는 어디에도 기록하지 않습니다 |

### 변경 작업은 항상 세 단계입니다

1. **작업 선택** · 무엇을 바꿀지 고릅니다.
2. **변경 내용 확인** · 무엇이 바뀌고 무엇이 그대로인지 읽고, 확인란을 선택한 뒤 **관리자 인증 후 적용**을 누릅니다. 관리자 암호는 Ubuntu 인증 창에 입력합니다.
3. **실행 결과** · PLAC가 다시 조회해 실제로 바뀌었는지 보여 줍니다.

터미널 명령을 배우고 싶다면 2단계의 **실행할 명령과 확인 방법**을 펼치세요. 화면 작업과 똑같은 명령을 복사할 수 있습니다.

### 처음 실행할 때

- 실제 컴퓨터보다 [격리 VM](docs/VM_ADMIN.md)에서 먼저 써 보세요: `./scripts/lac-lab`
- 둘러보기만 하려면 변경을 끈 상태로 실행합니다: `LAC_ENABLE_ADMIN=0 LAC_ENABLE_FIREWALL=0 ./run.sh`
- 터미널 화면을 쓰려면 `.venv/bin/python -m tui.app` (메뉴 `m`, 다음 영역 `Tab`, 새로고침 `r`)

### 더 알아보기

- [운영자·개발자용 상세 안내](docs/ADMIN_GUIDE.md) · 데이터 출처, 권한 도구 설치, 방화벽·네트워크 복구 방식, 검증 범위
- [격리 VM 사용법](docs/VM_ADMIN.md) · [현재 범위](PROJECT_STATUS.md) · [검증 기록](VERIFICATION.md)

### 프로젝트 배경

PLAC는 인프라 학습 과정의 첫 번째 제품입니다(① PLAC → ② [PTAC](https://github.com/andyr3135-oss/Terminal-Access-Center-TAC) → ③ [PDAS](https://github.com/andyr3135-oss/Data-Studio) → ④ PIOC → ⑤ 보안 제품). 개발하며 발견한 문제와 판단 근거를 개인 위키에 모아 다음 제품의 설계와 검증에 씁니다.
