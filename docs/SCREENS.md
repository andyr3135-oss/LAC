# PLAC 화면 모음

[첫 화면으로 돌아가기](../README.md)

첫 화면을 빨리 열기 위해 화면 사진을 이 문서에 모았습니다.

### 서비스와 프로세스

<table>
  <tr><th>서비스</th><th>프로세스·포트</th></tr>
  <tr>
    <td><img src="screenshots/readme/services.png" alt="systemd 서비스 집계, 목록과 상세"></td>
    <td><img src="screenshots/readme/processes.png" alt="수신 포트와 프로세스 목록"></td>
  </tr>
  <tr><th>프로세스 종료 요청 · 변경 확인</th><th>대시보드 다크 테마</th></tr>
  <tr>
    <td><img src="screenshots/readme/term.png" alt="프로세스 종료 요청 미리보기와 CLI 실행 기록"></td>
    <td><img src="screenshots/readme/dashboard-dark.png" alt="다크 테마 대시보드"></td>
  </tr>
</table>

### 계정과 보안

<table>
  <tr><th>사용자</th><th>비밀번호 재설정</th></tr>
  <tr>
    <td><img src="screenshots/readme/accounts.png" alt="사용자 선택과 그룹 소속"></td>
    <td><img src="screenshots/readme/password-form.png" alt="다음 로그인 때 변경을 요구하는 비밀번호 재설정"></td>
  </tr>
  <tr><th>방화벽</th><th>침해 대응 SOC</th></tr>
  <tr>
    <td><img src="screenshots/readme/firewall.png" alt="방화벽 정책 조회와 규칙 작성 단계"></td>
    <td><img src="screenshots/readme/soc.png" alt="SSH 인증 실패 사건 집계와 조사 도구"></td>
  </tr>
</table>

### 파일과 시스템 설정

<table>
  <tr><th>파일 탐색기</th><th>암호화 · 무결성 검사</th></tr>
  <tr>
    <td><img src="screenshots/readme/files.png" alt="홈 폴더 트리, 파일 목록과 항목 상세"></td>
    <td><img src="screenshots/readme/tools-protection.png" alt="AES·GPG 암호화와 SHA-256 비교"></td>
  </tr>
  <tr><th>시스템 설정</th><th>정해진 작업 · 매일/매주 반복 예약</th></tr>
  <tr>
    <td><img src="screenshots/readme/manage.png" alt="전원 관리, 예약 작업, 작업 선택"></td>
    <td><img src="screenshots/readme/job-repeat.png" alt="패키지 목록 갱신 매주 반복 예약 미리보기"></td>
  </tr>
</table>

<table>
  <tr><th>감사 기록</th></tr>
  <tr><td><img src="screenshots/readme/audit.png" alt="관리 요청 이력과 결과"></td></tr>
</table>

화면은 `python -m tests.check_console_browser`가 임시 감사 DB와 시험용 계정·서비스·파일 데이터로 촬영했습니다(1440×900, 실제 적용 차단). 실제 IP·Journal·디스크 구성이 드러나는 네트워크·로그·스토리지 화면은 싣지 않았습니다.
