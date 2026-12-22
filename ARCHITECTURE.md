# Linux Administration Center 구조

- `web/`의 Flask 라우트와 Jinja는 기존 리디자인 화면, 서버 검증 폼, 정적 JavaScript와 Canvas를 사용한다. `tui/`의 Textual은 같은 조회 기능을 사용한다.
- `core/system.py`에서 명령 argv를 실행한다. `run_result()`는 stdout과 종료 코드를 반환하며 `run()`는 기존 조회용 인터페이스다. `core/activity.py`가 요청의 CLI 작업, 소요 시간, 결과 및 확인 가능한 종료 코드를 기록한다.
- `core/management.py`는 미리보기와 승인 시 대상을 재검토한다. 홈 chmod는 검증한 파일 디스크립터를 사용한다.
- 계정·그룹·서비스·패키지 설치와 제거의 입력 구조와 고정 명령은 `core/lac_admin.py`에서 공유한다. `core/basic_controls.py`는 설치본과 배포 소스의 일치 여부, 파일과 상위 경로의 소유권·쓰기 권한을 검사한다. 일반 사용자 서버는 PolicyKit을 통해 작업명·피연산자와 해당되는 숫자 식별자를 전달한다. 독립 실행되는 root 소유 설치본은 승인 후 대상을 재검사하고 명령을 구성한다.
- 도구가 실행을 알리면 `verify_admin()`이 OS에 결과를 다시 질의한다. 검증 실패·조회 불가와 실제 완료를 구분해 기록한다. 서비스의 실행 상태, 부팅 설정 및 애플리케이션 응답은 각각 관측한다. [VM 검증 방법](docs/VM_ADMIN.md)
- 파일 탐색기는 `core/files.py`에서 홈 기준 경로를 검증한다. 파일 생성은 배타적으로 열고 ZIP은 일반 파일만 크기 제한 내에서 읽어 CRC를 확인한다.
- `core/auth.py`는 SQLite에 PBKDF2 해시와 세션 토큰 다이제스트를 저장한다. Flask 쿠키는 Strict SameSite와 HttpOnly를 사용한다. 초기 암호는 `web.setup`의 로컬 프롬프트에서 입력한다.
- 운영 실행기는 Gunicorn에서 루프백만 바인딩한다. 세션과 관리 이력은 소스 밖의 사용자 상태 디렉터리에 저장된다.

관리 작업 정의와 실습 정의는 현재 별개다. 권한 헬퍼와 가이드까지 생성하는 통합 작업 레지스트리, 브라우저 PTY/WebSocket은 후속 범위다. [PROJECT_STATUS.md](PROJECT_STATUS.md)

## 네트워크와 디스크의 권한 경계

고정 주소와 게이트웨이는 `core/lac_admin.py`의 `static_ipv4`에서 검증한다. 일반 계정의 미리보기와 독립 설치한 권한 도구가 각각 같은 검사를 수행한다. 프로필 변경과 연결 활성화는 별개다. 작업별로 이전 값 또는 NetworkManager 체크포인트를 준비하고 systemd 타이머를 등록한 뒤 적용한다. 연결이 실제로 복원됐는지는 시험 상대의 응답으로 따로 확인한다.

디스크 연결과 해제는 일반 계정의 `udisksctl`에서 UDisks 정책에 따라 실행한다. `core/basic_controls.py`는 장치 트리에서 시스템 디스크를 제외하고 장치 번호와 파일시스템 UUID, 마운트 경로 및 옵션을 대조한다. 전용 VM 로그인에서는 `scripts/lac-lab-agent.py`가 웹 워커와 같은 일반 계정·로그인 세션을 확인하고 PolicyKit 텍스트 인증을 담당한다. 워커가 끝나면 해당 인증 도구도 종료된다.
