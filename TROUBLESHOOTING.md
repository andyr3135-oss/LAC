# 문제 해결

- `sudo -n true`의 `no new privileges`는 실행 세션이 권한 상승을 막고 있음을 뜻한다. 시스템 설정을 수정하지 않고 테스트 클라이언트와 임시 홈에서 일반 계정 작업을 검증했다.
- 패키지 다운로드의 `Could not resolve host` 때문에 브라우저와 실행용 서버를 설치하지 못했다. 이 세션의 검증 결과는 [VERIFICATION.md](VERIFICATION.md)에 있다.
- 웹에서 초기 설정 화면이 보이면 실행 환경에서 `.venv/bin/python -m web.setup`을 실행한 뒤 서버를 다시 시작한다. 권한이 제한된 기존 감사 DB는 읽을 수 있는 경로를 `LAC_AUDIT_DB`로 지정할 수 있다.
