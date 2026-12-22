"""Terminal PolicyKit agent for the dedicated VM login, including UDisks clients."""
import os
import select
import sys


def session_agent(worker):
    import gi

    gi.require_version("Polkit", "1.0")
    gi.require_version("PolkitAgent", "1.0")
    from gi.repository import GLib, Polkit, PolkitAgent

    try:
        login = Polkit.UnixSession.new_for_process_sync(os.getpid())
        target = Polkit.UnixSession.new_for_process_sync(worker)
        if not login or not target or not login.get_session_id():
            return False
        if login.get_session_id() != target.get_session_id():
            raise SystemExit("현재 터미널과 웹 워커의 로그인 세션이 다릅니다.")
        listener = PolkitAgent.TextListener.new()
        # UDisks authorizes the client spawned by the worker. Only register
        # for this login, leaving other sessions and system policy untouched.
        handle = listener.register(PolkitAgent.RegisterFlags.RUN_IN_THREAD, login,
                                   "/org/freedesktop/PolicyKit1/AuthenticationAgent")
        return (listener, handle) if handle else False
    except GLib.Error:
        return False


def main():
    worker = int(sys.argv[1])
    if os.geteuid() == 0 or not os.isatty(0) or os.stat(f"/proc/{worker}").st_uid != os.geteuid():
        raise SystemExit("일반 계정의 터미널과 같은 계정의 웹 워커가 필요합니다.")
    with os.fdopen(os.pidfd_open(worker), "rb", buffering=0) as child:
        try:
            agent = session_agent(worker)
        except (ImportError, ValueError):
            agent = False
        if not agent:
            print("로그인 세션 인증을 시작할 수 없습니다. 웹 워커 전용 인증으로 UDisks 승인이 제한됩니다.",
                  file=sys.stderr)
            os.execv("/usr/bin/pkttyagent", ["pkttyagent", "--process", str(worker)])
        print("현재 시험 VM 로그인 세션에서 관리자 작업과 UDisks 요청을 승인할 수 있습니다.", flush=True)
        select.select([child], [], [])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
