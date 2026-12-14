# Linux Administration Center

Ubuntu에서 실제 Linux 호스트를 관리하고 GUI 작업과 CLI 명령의 관계를 학습하는 로컬 콘솔이다. 기존 Flask·Jinja GUI, Textual TUI 및 콘솔 디자인 시스템을 단계적으로 확장한다.

- 조회와 변경은 공통 `core/`를 통한다. 실행 시 argv를 사용하고 라우트에서 시스템 명령을 직접 호출하지 않는다.
- 관리 작업, 검증, 위험 수준, 권한은 공통 작업 정의를 사용한다. 미리보기, 실제 실행 및 검증은 구분한다.
- 서버는 일반 계정과 루프백으로 실행한다. 세션, CSRF 및 시스템 권한 경계를 유지하고 비밀번호와 비밀을 로그나 Git에 넣지 않는다.
- UI 변경 전 [DESIGN.md](DESIGN.md)를 읽고 공통 토큰, 상태, 반응형 규칙을 적용한다.
- 웹 화면은 DESIGN.md의 공통 사이드바·테이블·버튼·상세 패널 토큰을 사용한다. 신규 운영 화면에 기존 페이지 전용 CSS를 복제하지 않고 학습 과제를 운영 화면과 분리한다.
- UI 작업 시작 전에 Git 체크포인트를 만든다. 네 해상도에서 Playwright로 두 테마와 사용자 동작을 확인하고 시각 검토 결과를 기록한다.
- 테스트는 별도 데이터 디렉터리와 테스트 대상을 사용한다. 운영 네트워크와 기존 계정을 변경하지 않는다.
- 실행은 `./run.sh`, 회귀 테스트는 `python3 -m unittest discover -v`, 브라우저 검증은 `python -m tests.check_console_browser`를 사용한다.

상세 요구사항은 docs/REQUIREMENTS.md를 읽는다. 현재 범위와 검증 결과는 [PROJECT_STATUS.md](PROJECT_STATUS.md)와 [VERIFICATION.md](VERIFICATION.md)를 확인한다.

## LAC와 포트폴리오 동기화
- 이 호스트에서는 `scripts/lac-git`으로 Git 명령을 실행한다. 프로젝트 파일만 경로별로 스테이징한다. 홈 전체를 추가하지 않는다.
- 중간 작업과 체크포인트는 별도 브랜치에 보관한다. 완료 시 main에 squash하여 단일 부모 커밋으로 만들고 끝에 빈 줄 뒤 `Portfolio: 공개 가능한 변경 요약`을 적는다. 계정·IP·비밀·로그를 넣지 않는다. 완료 표시가 없는 커밋이나 병합 커밋은 이후 전송도 보류하므로 main에 올리지 않는다.
- 완료 커밋은 post-commit 훅이 즉시 동기화하고 매일 한국 시간 23시에 누락분을 재확인한다. 변경이 없으면 원격 통신을 생략한다.
- 프로젝트 설명·기술·검증 결과가 달라지면 Portfolio-Data/projects.json도 근거에 맞게 수정하고 별도로 커밋한다. 동기화 상태는 `systemctl --user status lac-portfolio-sync.timer`로 확인한다.
- LAC 또는 M 제품군의 계획·우선순위·완료 조건·검증 상태가 달라질 때마다 같은 작업에서 Portfolio-Data/roadmap.json의 lac 항목과 updated_on을 갱신하고 해당 저장소에 별도 커밋한다. README의 상태 규칙을 적용한다. 완료 전 단계별 검증 근거와 프로젝트 키를 대조하고 양쪽 원격 반영을 확인한다. 계획만 변경해도 로드맵을 갱신한다.
