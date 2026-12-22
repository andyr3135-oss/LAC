"""Apply a validated inbound port rule through Ubuntu's PolicyKit agent."""
import ipaddress
import re
from pathlib import Path

from core import privilege, basic_controls
from core.system import ReadError, run

UFW = "/usr/sbin/ufw"


def available():
    return privilege.available(UFW) and basic_controls.installed()


def rule_args(protocol, port, action, source=None):
    if protocol not in ("tcp", "udp") or action not in ("allow", "deny"):
        raise ValueError("TCP 또는 UDP와 허용 또는 차단을 선택하세요.")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("포트는 1~65535 범위의 정수여야 합니다.")
    port = str(int(port))
    if source is None:
        return (action, f"{port}/{protocol}")
    try:
        address = ipaddress.ip_address(source.strip())
    except ValueError:
        raise ValueError("출발지에 단일 IPv4 또는 IPv6 주소를 입력하세요.") from None
    if address.is_unspecified or address.is_multicast or "%" in source:
        raise ValueError("출발지에 단일 호스트 주소를 입력하세요.")
    prefix = ("insert", "1", "deny") if action == "deny" else ("allow",)
    return (*prefix, "in", "proto", protocol, "from", str(address), "to", "any", "port", port)


def apply(rule):
    simple = re.fullmatch(r"ufw (allow|deny) ([0-9]+)/(tcp|udp)", rule)
    scoped = re.fullmatch(r"ufw (insert 1 deny|allow) in proto (tcp|udp) from (\S+) to any port ([0-9]+)", rule)
    if simple:
        args = rule_args(simple[3], simple[2], simple[1])
    elif scoped:
        args = rule_args(scoped[2], scoped[4], scoped[1].split()[-1], scoped[3])
    else:
        raise ValueError("유효한 미리보기 규칙이 필요합니다.")
    if rule != "ufw " + " ".join(args):
        raise ValueError("저장된 미리보기 규칙을 다시 확인하세요.")
    if not available():
        return "실패 · 관리자 인증 도구 또는 방화벽(UFW)을 실행할 수 없습니다."
    try:
        result = run(privilege.PKEXEC, "--disable-internal-agent", basic_controls.HELPER, "firewall", *args,
            timeout=privilege.AUTH_TIMEOUT)
    except ReadError as exc:
        return privilege.failure(exc)
    if result.strip() != "verified":
        return "결과 미확인 · 복구 예약 및 정책을 확인하세요."
    return "실제 UFW 명령 완료 · 3분 내에 변경을 유지하지 않으면 자동 복구합니다."


def backend(program):
    """Report the configured alternatives target without inferring live policy."""
    try:
        return Path("/etc/alternatives", program).readlink().name
    except OSError:
        return None


def inspect_rules():
    commands = (
        ("UFW", (UFW, "status", "verbose")),
        ("nftables", ("/usr/sbin/nft", "list", "ruleset")),
        ("iptables IPv4", ("/usr/sbin/iptables", "-S")),
        ("iptables IPv6", ("/usr/sbin/ip6tables", "-S")),
    )
    for label, argv in commands:
        try:
            data = run(*argv)
        except ReadError as exc:
            requires_root = any(term in exc.diagnostic.lower() for term in ("need to be root", "you must be root"))
            yield label, "denied" if requires_root else exc.state, str(exc)
        else:
            yield label, "ok" if data.strip() else "empty", data[:12000]
