# Linux Administration Center 구조

- `web/`의 Flask 라우트와 Jinja는 기존 리디자인 화면, 서버 검증 폼, 정적 JavaScript와 Canvas를 사용한다. `tui/`의 Textual은 같은 조회 기능을 사용한다.
- `core/system.py`에서 명령 argv를 실행한다. `run_result()`는 stdout과 종료 코드를 반환하며 `run()`는 기존 조회용 인터페이스다. `core/activity.py`가 요청의 CLI 작업, 소요 시간, 결과 및 확인 가능한 종료 코드를 기록한다.
- 기존 변경은 `core/management.py`의 작업 정의와 입력 검증을 거친다. 서버가 검토한 대상과 실제 적용 요청을 다시 비교한다. 특권 작업은 설치된 OS PolicyKit을 사용하고 홈 chmod는 검증된 파일 디스크립터를 사용한다.
- 파일 탐색기는 `core/files.py`에서 홈 기준 경로를 검증한다. 파일 생성은 배타적으로 열고 ZIP은 일반 파일만 크기 제한 내에서 읽어 CRC를 확인한다.
- `core/auth.py`는 SQLite에 PBKDF2 해시와 세션 토큰 다이제스트를 저장한다. Flask 쿠키는 Strict SameSite와 HttpOnly를 사용한다. 초기 암호는 `web.setup`의 로컬 프롬프트에서 입력한다.
- 운영 실행기는 Gunicorn에서 루프백만 바인딩한다. 세션과 관리 이력은 소스 밖의 사용자 상태 디렉터리에 저장된다.

관리 작업 정의와 실습 정의는 현재 별개다. 권한 헬퍼와 가이드까지 생성하는 통합 작업 레지스트리, 브라우저 PTY/WebSocket은 후속 범위다. [PROJECT_STATUS.md](PROJECT_STATUS.md)
