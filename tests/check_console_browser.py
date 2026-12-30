"""Capture and exercise the console with an isolated Flask client and Chromium.

Run with python -m tests.check_console_browser after installing Playwright
and its Chromium browser in a development environment.
"""
import argparse
import json
import os
import re
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import patch

from flask import abort, request

from core import files, soc
from core.system import Table
from web.app import MODULES, create_app

ORIGIN = "http://localhost"
VIEWPORTS = ((1920, 1080), (1440, 900), (1280, 720), (1200, 700))
PAGES = ("/soc", "/storage", "/packages", "/services", "/files", "/protection", "/file-backup", "/file-compression", "/processes", "/network", "/accounts", "/groups", "/accounts?user=root", "/groups?group=root", "/firewall",
         "/logs", "/audit", "/link", "/manage")


def check_layout(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator("h1").is_visible()
    assert page.locator(".rail a[aria-current]").is_visible()
    assert page.locator('link[rel="stylesheet"]').get_attribute("href") == "/static/enterprise.css"


def contrast(page, selector, background):
    return page.locator(selector).first.evaluate(
        """(element, surface) => {
            function luminance(css) {
                const channels = css.match(/[\\d.]+/g).slice(0, 3).map(channel => {
                    const value = Number(channel) / 255;
                    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
                });
                return [0.2126, 0.7152, 0.0722].reduce((sum, weight, i) => sum + weight * channels[i], 0);
            }
            const values = [
                luminance(getComputedStyle(element).color),
                luminance(getComputedStyle(document.querySelector(surface)).backgroundColor),
            ].sort((a, b) => a - b);
            return (values[1] + 0.05) / (values[0] + 0.05);
        }""",
        background,
    )


def session(browser, app, theme, width, height):
    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=theme)
    client = app.test_client()

    def handle(route):
        url = urlsplit(route.request.url)
        if f"{url.scheme}://{url.netloc}" != ORIGIN:
            route.abort()
            return
        path = url.path + ("?" + url.query if url.query else "")
        headers = {key: value for key, value in route.request.headers.items() if key != "cookie"}
        response = client.open(path, method=route.request.method, data=route.request.post_data_buffer, headers=headers, follow_redirects=True)
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.get_data())

    context.route("**/*", handle)
    return context


def capture(browser, app, output, expect, themes=("light", "dark")):
    for theme in themes:
        for width, height in VIEWPORTS:
            with session(browser, app, theme, width, height) as context:
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(ORIGIN)
                expect(page.locator("html")).to_have_attribute("data-theme", theme)
                expect(page.locator("[data-monitor-status]")).to_have_attribute("data-state", re.compile("ok|warning"))
                expect(page.locator("[data-metric='cpu']")).to_have_text(re.compile(r"\d+\.\d%"), timeout=8000)
                expect(page.locator(".soc-health")).to_have_attribute("data-active", "no")
                expect(page.locator(".collector-dot")).to_be_visible()
                check_layout(page)
                cards = [card.bounding_box() for card in page.locator(".monitor-metric").all()]
                assert len(cards) == 4 and len({card["y"] for card in cards}) == 1
                assert contrast(page, ".monitor-metric h3", ".monitor-metric") >= 4.5
                assert contrast(page, ".shift-title time", ".shift-panel") >= 4.5
                expect(page.locator("body")).to_have_css("font-size", "16px")
                expect(page.locator(".shift-title time")).to_have_css("font-size", "15px")
                assert contrast(page, ".workspace-path [aria-current]", ".workspace-bar") >= 4.5
                page.screenshot(path=output / f"dashboard-{theme}-{width}x{height}.png")
                page.locator('[data-resource="cpu"] a').click()
                expect(page).to_have_url(ORIGIN + "/processes")
                stop = page.get_by_role("link", name="lac-sample PID 123 종료 요청")
                assert stop.evaluate("el => getComputedStyle(el).color") in ("rgb(176, 38, 42)", "rgb(255, 123, 114)")
                stop.click()
                drawer = page.locator("#work-drawer")
                drawer.get_by_role("button", name="변경 내용 확인").click()
                expect(drawer).to_contain_text("kill -TERM 123")
                page.screenshot(path=output / f"term-{theme}-{width}x{height}.png")
                for path in PAGES:
                    page.goto(ORIGIN + path)
                    check_layout(page)
                    if path == "/logs":
                        page.locator("select[name=boot]").select_option("0")
                        page.locator("select[name=kernel]").select_option("1")
                        page.get_by_role("button", name="조회", exact=True).click()
                        expect(page.locator("select[name=kernel]")).to_have_value("1")
                        expect(page.locator("select[name=boot]")).to_have_value("0")
                    elif path == "/soc":
                        expect(page.locator(".soc-trend rect")).to_have_count(24)
                        expect(page.locator(".soc-coverage [data-poll]")).to_have_count(30)
                        page.get_by_label("조사 범위").select_option("urgent")
                        page.get_by_role("button", name="검색", exact=True).click()
                        expect(page.get_by_label("조사 범위")).to_have_value("urgent")
                        page.get_by_text("지금 분석", exact=True).click()
                        expect(page.get_by_role("status").filter(has_text="최근 분석 결과")).to_be_visible()
                    elif path == "/manage":
                        for label, expected in (("재부팅 예약", "shutdown -r +10"), ("정해진 작업 · 몇 분 후 1회", "systemd-run")):
                            page.get_by_role("link", name=label, exact=True).click()
                            drawer.locator("input[name=delay]").fill("10")
                            drawer.get_by_role("button", name="변경 내용 확인").click()
                            expect(drawer).to_contain_text(expected)
                            page.keyboard.press("Escape")
                    elif path == "/packages":
                        page.get_by_role("link", name="dpkg 업데이트 확인", exact=True).click()
                        expect(drawer.locator("[name=upgrade]")).to_have_value("dpkg")
                        page.keyboard.press("Escape")
                        page.locator("[data-table-query]").fill("dpkg")
                        page.locator('a[aria-label^="tree "][href*="package="]').click()
                        expect(page.locator('#work-drawer select[name="package"]')).to_have_value("tree")
                        page.locator("#work-drawer").get_by_role("button", name="변경 내용 확인").click()
                        expect(page.locator("#work-drawer .change-summary")).to_contain_text("tree")
                    elif path == "/storage":
                        expect(page.locator('table[aria-label="블록 장치"]')).to_be_visible()
                        page.get_by_role("link", name="읽기 전용 마운트").click()
                        expect(drawer.locator("select[name=device]")).to_be_visible()
                        page.keyboard.press("Escape")
                    elif path == "/firewall":
                        page.get_by_text("방화벽 규칙 추가", exact=True).first.click()
                        form = page.locator("#work-drawer form.controls").first
                        form.locator('[name="source"]').fill("192.0.2.8")
                        form.locator('[name="port"]').fill("22")
                        form.locator('[name="action"]').select_option("deny")
                        expect(form.locator('[name="source"]')).to_have_value("192.0.2.8")
                        page.keyboard.press("Escape")
                    elif path == "/services":
                        page.locator("[data-service-select]").first.click()
                        assert 44 <= page.locator("[data-service-item]").first.bounding_box()["height"] <= 49
                        assert page.locator(".state-pill").first.evaluate("el => getComputedStyle(el).whiteSpace") == "nowrap"
                        assert contrast(page, ".stat-label", ".summary-strip") >= 4.5
                    elif path in ("/accounts", "/groups"):
                        expect(page.locator(".identity-scope a").first).to_have_attribute("aria-current", "page")
                        page.locator(".identity-scope a").last.click()
                        expect(page.locator("#account-picker")).to_be_visible()
                        page.go_back()
                    elif path == "/files":
                        expect(page.locator("[data-folder-tree] a").nth(1)).to_be_visible()
                        report = page.locator('[data-name="release-report.txt"]')
                        report.get_by_role("checkbox").check()
                        page.locator(".file-inspector [data-file-action=edit]").click()
                        expect(drawer.locator("textarea[name=content]")).to_have_value("Temporary browser test data\n")
                        drawer.locator("textarea[name=content]").fill("Updated browser text")
                        page.screenshot(path=output / f"editor-{theme}-{width}x{height}.png")
                        drawer.get_by_role("button", name="변경 내용 확인").click()
                        expect(drawer.locator("[data-confirm-command]")).to_be_visible()
                        page.keyboard.press("Escape")
                        assert contrast(page, ".file-workspace .surface-heading h2", ".file-workspace") >= 4.5
                    elif path in ("/protection", "/file-backup", "/file-compression"):
                        title, panel = {"/protection": ("암호화", "암호화 및 복호화"),
                                        "/file-backup": ("백업", "매일 백업"),
                                        "/file-compression": ("압축", "압축 및 해제")}[path]
                        expect(page.locator(".rail-link[aria-current]")).to_have_text(title)
                        page.locator('[name="path"]').fill("")
                        page.locator('[name="file"]').fill("deployment-plan.md")
                        page.get_by_role("button", name="파일 불러오기").click()
                        expect(page.get_by_role("heading", name=panel)).to_be_visible()
                        page.screenshot(path=output / f"tools-{path[1:]}-{theme}-{width}x{height}.png")
                    slug = urlsplit(path).path.strip("/").replace("/", "-")
                    page.screenshot(path=output / f"{slug}-{theme}-{width}x{height}.png")
                assert not errors, errors


def exercise(browser, app, output, expect):
    with session(browser, app, "dark", 1280, 720) as context:
        page = context.new_page()
        page.goto(ORIGIN)
        expect(page.locator("[data-series-value]").nth(2)).to_have_text(re.compile(r"\d+\.\d%"))
        page.locator("[data-chart='network']").click()
        expect(page.locator("[data-series-label]").first).to_have_text("수신")
        page.locator("[data-monitor-toggle]").click()
        expect(page.locator("[data-monitor-status]")).to_have_attribute("data-state", "neutral")
        page.route("**/dashboard/metrics", lambda route: route.abort())
        page.locator("[data-monitor-refresh]").click()
        expect(page.locator("[data-monitor-status]")).to_contain_text("연결 끊김")
        expect(page.locator("[data-monitor-status]")).to_contain_text("마지막 갱신")
        page.unroute("**/dashboard/metrics")
        page.locator("[data-monitor-refresh]").click()
        expect(page.locator("[data-monitor-status]")).to_have_attribute("data-state", "neutral")
        expect(page.locator("[data-metric='cpu']")).to_have_text("—")
        expect(page.locator("[data-metric='network']")).to_have_text("—")
        page.locator("[data-monitor-toggle]").click()
        expect(page.locator("[data-metric='cpu']")).to_have_text(re.compile(r"\d+\.\d%"))
        expect(page.locator("[data-metric='network']")).to_contain_text("/초")
        page.locator("[data-theme-choice='light']").click()
        expect(page.locator("html")).to_have_attribute("data-theme", "light")

        page.keyboard.press("Control+k")
        search = page.locator("#menu-query")
        expect(search).to_be_focused()
        search.fill("프로세스")
        search.press("Enter")
        expect(page).to_have_url(ORIGIN + "/processes")
        expect(page.locator("html")).to_have_attribute("data-theme", "light")
        page.locator("[data-table-query]").last.fill("lac-no-result-8b956")
        expect(page.locator("[data-table-empty]").last).to_be_visible()
        page.locator("[data-table-query]").last.clear()
        expect(page.locator("[data-table-empty]").last).to_be_hidden()

        page.get_by_role("link", name="worker-00.service").click()
        expect(page.locator('[data-service-value="name"]')).to_have_text("worker-00.service")
        page.goto(ORIGIN + "/processes")
        cli = page.locator(".workspace-cli summary")
        cli.focus()
        page.keyboard.press("Enter")
        expect(page.locator("#work-drawer")).to_be_visible()
        expect(page.locator("#work-drawer .cli-panel")).to_contain_text("CLI 실행 기록")
        page.keyboard.press("Escape")
        expect(cli).to_be_focused()

        page.goto(ORIGIN + "/manage?operation=service-stop")
        page.locator("[data-drawer-url] > summary").click()
        drawer = page.locator("#work-drawer")
        drawer.locator("input[name='unit']").fill("systemd-journald.service")
        drawer.get_by_role("button", name="변경 내용 확인").click()
        review = drawer.locator("[data-confirm-command]")
        review.get_by_role("checkbox").check()
        review.get_by_role("button").click()
        confirmation = page.locator("#confirm-dialog")
        expect(confirmation).to_be_visible()
        expect(confirmation.locator("code")).to_contain_text("stop systemd-journald.service")
        expect(confirmation.get_by_role("button", name="취소")).to_be_focused()
        page.screenshot(path=output / "service-confirmation-1280x720.png")
        confirmation.get_by_role("button", name="취소").click()
        expect(confirmation).to_be_hidden()
        expect(review.get_by_role("button")).to_be_focused()
        page.keyboard.press("Enter")
        expect(confirmation).to_be_visible()
        with page.expect_response(lambda response: response.url.endswith("/manage/apply")) as attempt:
            confirmation.get_by_role("button", name="적용 요청").click()
        assert attempt.value.status == 403


def exercise_handover(browser, app, output, expect):
    with session(browser, app, "light", 1200, 700) as context:
        page = context.new_page()
        page.goto(ORIGIN)
        panel = page.locator("[data-shift-panel]")
        clock = panel.locator("time")
        counts = panel.locator("[data-shift]")
        refresh = page.locator("[data-monitor-refresh]")
        endpoint = "**/dashboard/handover.json"
        previous = clock.inner_text()
        values = counts.all_text_contents()
        report = dict(observed_at="2026-12-21T09:25:00+09:00", failed_services=3,
                      open_incidents=None, urgent_incidents=None, unconfirmed_24h=0)
        page.route(endpoint, lambda route: route.fulfill(json={**report, "unconfirmed_24h": -1}))
        refresh.click()
        expect(clock).to_have_text("갱신 실패 · " + previous)
        expect(counts).to_have_text(values)
        check_layout(page)
        page.screenshot(path=output / "handover-error-light-1200x700.png")
        page.unroute(endpoint)
        # Hold only the handover request. The independent telemetry poll must still work.
        held = []
        page.route(endpoint, lambda route: held.append(route))
        refresh.click()
        expect(clock).to_have_text("시간 초과 · " + previous, timeout=11000)
        held.pop().abort()
        expect(counts).to_have_text(values)
        expect(page.locator("[data-monitor-status]")).to_have_attribute("data-state", re.compile("ok|warning"))
        page.unroute(endpoint)
        page.route(endpoint, lambda route: route.fulfill(json=report))
        refresh.click()
        expect(clock).to_have_text("09:25 기준")
        expect(clock).not_to_have_attribute("data-state", "error")
        expect(counts).to_have_text(["3", "조회 불가", "조회 불가", "0"])
        expect(counts.first).to_have_attribute("data-alert", "yes")
        check_layout(page)


def exercise_enterprise(browser, app, output, expect):
    with session(browser, app, "dark", 1200, 700) as context:
        page = context.new_page()
        page.goto(ORIGIN)
        page.locator(".shift-check").first.click()
        expect(page.locator('[data-service-filter="failed"]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator("[data-service-item]:visible")).to_have_count(1)
        page.locator("[data-service-item]:visible").first.click()
        expect(page.locator('[data-service-value="boot"]')).to_have_text("disabled")
        page.locator('[data-service-action="service-enable"]').click()
        expect(page.locator('#work-drawer [name="unit"]')).to_have_value("worker-health.service")
        page.keyboard.press("Escape")
        page.goto(ORIGIN + "/services")
        expect(page.locator(".rail")).to_have_css("width", "256px")
        page.locator("[data-rail-toggle]").click()
        expect(page.locator(".rail")).to_have_css("width", "64px")
        page.locator("[data-rail-toggle]").click()
        page.locator('[data-service-filter="failed"]').click()
        visible = page.locator("[data-service-item]:visible")
        expect(visible).to_have_count(1)
        page.locator("[data-service-search]").fill("no matching systemd service")
        expect(page.locator("[data-service-empty]")).to_be_visible()
        page.locator("[data-service-search]").clear()
        visible.first.click(button="right")
        menu = page.locator("[data-service-context]")
        expect(menu).to_be_visible()
        menu.get_by_role("link", name="재시작").click()
        drawer = page.locator("#work-drawer")
        expect(drawer.locator('[name="unit"]')).to_have_value("worker-health.service")
        drawer.get_by_role("button", name="변경 내용 확인").click()
        expect(drawer.locator("[data-confirm-command]")).to_be_visible()
        page.keyboard.press("Escape")
        page.locator('[data-service-filter="all"]').click()
        page.locator('[data-service-sort="name"]').click()
        expect(page.locator('[data-service-sort="name"]').locator("..")).to_have_attribute("aria-sort", "descending")
        results = page.locator(".results-scroll")
        results.evaluate("el => el.scrollTop = el.scrollHeight")
        assert results.evaluate("el => el.scrollTop") > 0

        page.goto(ORIGIN + "/files")
        tree = page.locator("[data-folder-tree]")
        tree.get_by_role("button", name="Projects 하위 폴더").click()
        expect(tree.get_by_role("link", name="Reports")).to_be_visible()
        page.get_by_role("button", name="그리드 보기").click()
        expect(page.locator("[data-file-table]")).to_have_attribute("data-view", "grid")
        report = page.locator('[data-name="release-report.txt"]')
        report.get_by_role("checkbox").check()
        expect(page.locator("[data-file-value='name']")).to_have_text("release-report.txt")
        page.screenshot(path=output / "files-grid-dark-1200x700.png")
        page.locator(".file-inspector").get_by_role("link", name="권한 변경").click()
        field = drawer.locator('[name="mode"]')
        expect(field).to_have_value("640")
        drawer.get_by_role("checkbox", name="기타 읽기").check()
        expect(field).to_have_value("644")
        field.fill("750")
        expect(drawer.get_by_role("checkbox", name="소유자 실행")).to_be_checked()
        page.screenshot(path=output / "files-permissions-dark-1200x700.png")
        page.keyboard.press("Escape")
        page.get_by_role("button", name="목록 보기").click()
        report.get_by_role("button", name="release-report.txt 작업").click()
        expect(page.locator("[data-file-context]")).to_be_visible()
        page.keyboard.press("Escape")
        page.get_by_role("button", name="새 항목").click()
        expect(page.locator("[data-create-dialog]")).to_be_visible()


def browser_fixture(home):
    home.mkdir(mode=0o700)
    (home / "Projects" / "Reports").mkdir(parents=True)
    (home / "Documents").mkdir()
    (home / "Backups").mkdir()
    for name in ("deployment-plan.md", "release-report.txt", "storage-notes.txt"):
        path = home / name
        path.write_text("Temporary browser test data\n")
        path.chmod(0o640)
    service = MODULES["services"]
    rows = [
        ("network-test.service", "loaded", "inactive", "dead", "Network checks"),
        ("worker-health.service", "loaded", "failed", "failed", "Worker health reporting"),
        *((f"worker-{index:02}.service", "loaded", "active", "running", "Background worker") for index in range(24)),
    ]
    source = Table("systemd 테스트 유닛", ("Unit", "Load", "Active", "Sub", "설명"), rows, "ok")
    processes = MODULES["processes"]
    def sample_processes():
        tables = processes[2]()
        tables[0] = Table(tables[0].title, tables[0].columns,
                          [("123", "test", "S", "1.0", "0.2", "lac-sample")], "ok")
        tables[1] = Table(tables[1].title, tables[1].columns,
                          [("127.0.0.1:8080", "TCP", "LISTEN", "321", "worker", "worker-00.service")], "ok")
        return tables
    return {"services": (*service[:2], lambda: [source]), "processes": (*processes[:2], sample_processes)}


def exercise_network_storage(browser, app, output, expect):
    """Inspect previews with fixed inputs. No host interface or disk is selected."""
    profile = "a1b2c3d4-e5f6-4b1b-8a8a-0123456789ab"
    disk = dict(name="vdb1", fstype="ext4", mountpoints=[None], uuid="sample", **{"maj:min": "8:17"})
    with (patch("core.basic_controls.partitions", return_value={"vdb1": disk}),
          patch("core.management.profiles", return_value=[(profile, "시험 연결")]),
          session(browser, app, "light", *VIEWPORTS[0]) as context):
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        for action in ("disk-mount", "network-static"):
            page.goto(ORIGIN + "/manage?operation=" + action)
            check_layout(page)
            page.locator("details[data-drawer-url] > summary").click()
            drawer = page.locator("#work-drawer")
            if action == "disk-mount":
                expect(drawer).to_contain_text("시스템 디스크", timeout=15000)
                drawer.locator("select[name=device]").select_option("vdb1")
                command = "ro,nosuid,nodev,noexec"
            else:
                drawer.locator("select[name=profile]").select_option(profile)
                drawer.locator("input[name=address]").fill("192.0.2.10/24")
                drawer.locator("input[name=gateway]").fill("192.0.2.1")
                command = "ipv4.addresses 192.0.2.10/24 ipv4.gateway 192.0.2.1"
            drawer.get_by_role("button", name="변경 내용 확인", exact=True).click()
            form = drawer.locator("form[data-drawer-apply]")
            expect(form).to_be_visible(timeout=30000)
            assert command in form.get_attribute("data-confirm-command")
            drawer.get_by_text("실행할 명령과 확인 방법", exact=True).click()
            expect(drawer.locator(".selection-search code").first).to_contain_text(command)
            for theme in ("light", "dark"):
                page.emulate_media(color_scheme=theme)
                expect(page.locator("html")).to_have_attribute("data-theme", theme)
                for width, height in VIEWPORTS:
                    page.set_viewport_size({"width": width, "height": height})
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    expect(form.locator("[name=confirm]")).not_to_be_checked()
                    expect(form.locator("button")).to_be_visible()
                    page.screenshot(path=output / f"{action}-{theme}-{width}x{height}.png", animations="disabled")
        assert not errors, errors


def exercise_service_readiness(browser, app, output, expect):
    """Preview a restart with a readiness port. The apply route stays blocked."""
    with session(browser, app, "light", *VIEWPORTS[0]) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(ORIGIN + "/manage?operation=service-restart")
        page.locator("details[data-drawer-url] > summary").click()
        drawer = page.locator("#work-drawer")
        port = drawer.locator("input[name=ready_port]")
        expect(port).to_have_attribute("type", "number")
        expect(port).not_to_have_attribute("required", re.compile(".*"))
        expect(drawer.locator("#ready-port-help")).to_contain_text("최대 10초")
        drawer.locator("input[name=unit]").fill("worker-health.service")
        port.fill("0")
        assert not port.evaluate("element => element.validity.valid")
        port.fill("18461")
        drawer.get_by_role("button", name="변경 내용 확인", exact=True).click()
        form = drawer.locator("form[data-drawer-apply]")
        expect(form).to_be_visible(timeout=30000)
        expect(drawer.locator(".change-summary")).to_contain_text("18461")
        expect(drawer.locator(".notice").last).to_contain_text("18461번 포트가 연결을 받는지")
        drawer.get_by_text("실행할 명령과 확인 방법", exact=True).click()
        expect(drawer.locator(".selection-search code").nth(1)).to_contain_text("/dev/tcp/127.0.0.1/18461")
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            expect(page.locator("html")).to_have_attribute("data-theme", theme)
            for width, height in VIEWPORTS:
                page.set_viewport_size({"width": width, "height": height})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                expect(form.locator("[name=confirm]")).not_to_be_checked()
                page.screenshot(path=output / f"service-readiness-{theme}-{width}x{height}.png", animations="disabled")
        page.goto(ORIGIN + "/manage?operation=service-restart")
        page.locator("details[data-drawer-url] > summary").click()
        drawer.locator("input[name=unit]").fill("worker-health.service")
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            page.set_viewport_size({"width": 1200, "height": 700})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=output / f"service-readiness-form-{theme}-1200x700.png", animations="disabled")
        seed_readiness_audit(app.config["AUDIT_DB"])
        page.goto(ORIGIN + "/audit")
        details = page.locator(".readiness-checks")
        expect(details).to_have_count(3)
        for summary in page.locator("summary", has_text="실행 상세").all():
            summary.click()
        expect(details.nth(0)).to_contain_text("수락 없음")
        expect(details.nth(1)).to_contain_text("확인 안 함")
        expect(details.nth(2)).to_contain_text("연결 수락")
        expect(page.locator(".execution-event", has_text="연결 확인").first).to_be_visible()
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            for width, height in ((1920, 1080), (1200, 700)):
                page.set_viewport_size({"width": width, "height": height})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=output / f"service-readiness-audit-{theme}-{width}x{height}.png", animations="disabled")

        # Hold the apply request to inspect the waiting message, then let the blocked request finish.
        page.goto(ORIGIN + "/manage?operation=service-restart")
        page.locator("details[data-drawer-url] > summary").click()
        drawer.locator("input[name=unit]").fill("worker-health.service")
        drawer.get_by_role("button", name="변경 내용 확인", exact=True).click()
        form = drawer.locator("form[data-drawer-apply]")
        expect(form).to_be_visible(timeout=30000)
        form.locator("[name=confirm]").check()
        held = []
        page.route("**/manage/apply", lambda route: held.append(route))
        form.locator("button").click()
        page.locator("#confirm-dialog").get_by_role("button", name="적용 요청").click()
        status = drawer.locator(".drawer-status")
        expect(status).to_contain_text("관리자 승인과 실행 결과 확인을 기다리는 중")
        expect(status.locator(".drawer-elapsed")).to_have_text(re.compile(r"[1-9]\d*초 경과"), timeout=4000)
        page.set_viewport_size({"width": 1200, "height": 700})
        page.screenshot(path=output / "service-readiness-waiting-dark-1200x700.png", animations="disabled")
        held[0].fulfill(status=403, body="")
        page.unroute("**/manage/apply")
        expect(status).to_be_hidden(timeout=10000)
        expect(drawer.locator(".notice.error")).to_contain_text("권한이 없거나 실제 적용이 비활성화")
        assert not errors, errors


def exercise_service_failure(browser, output, expect, temporary):
    """Walk preview, confirm, apply and result for a unit that exits after start. Nothing reaches systemd."""
    from core import basic_controls, management, system
    app = create_app({"TESTING": True, "AUDIT_DB": Path(temporary) / "failure-audit.sqlite3",
                      "ADMIN_LIVE": True, "FIREWALL_LIVE": False})
    healthy = {"ActiveState": "active", "SubState": "running", "Result": "success", "ExecMainCode": "0", "ExecMainStatus": "0", "NRestarts": "0"}
    exited = {**healthy, "ActiveState": "failed", "SubState": "failed", "Result": "exit-code", "ExecMainCode": "1", "ExecMainStatus": "3"}
    reads = iter([healthy])
    lines = ["2026-12-22T02:03:28+0000 lab systemd[1]: Started LAC failure diagnosis sample.",
             "2026-12-22T02:03:28+0000 lab sh[3497]: lac-fail: configuration file /etc/lac-fail.conf is missing",
             "2026-12-22T02:03:28+0000 lab systemd[1]: lac-fail.service: Main process exited, code=exited, status=3/NOTIMPLEMENTED"]
    with (patch.object(basic_controls, "run", return_value="executed"),
          patch.object(management, "run_result", return_value=system.CommandResult((), "active\n", 0)),
          patch.object(management, "service_status", side_effect=lambda unit: next(reads, exited)),
          patch("web.app.journal", return_value=[system.Table("Journal", ("로그",), [(line,) for line in lines], "ok")]),
          session(browser, app, "dark", 1200, 700) as context):
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(ORIGIN + "/manage?operation=service-start")
        page.locator("details[data-drawer-url] > summary").click()
        drawer = page.locator("#work-drawer")
        drawer.locator("input[name=unit]").fill("lac-fail.service")
        drawer.get_by_role("button", name="변경 내용 확인", exact=True).click()
        form = drawer.locator("form[data-drawer-apply]")
        expect(form).to_be_visible(timeout=30000)
        form.locator("[name=confirm]").check()
        form.locator("button").click()
        page.locator("#confirm-dialog").get_by_role("button", name="적용 요청").click()
        expect(drawer.locator(".drawer-content p[role=status]").first).to_contain_text("active였던 서비스가", timeout=20000)
        expect(drawer.locator(".failure-log li")).to_have_count(3)
        expect(drawer.locator(".failure-log")).to_contain_text("lac-fail.conf is missing")
        expect(drawer.locator(".readiness-checks")).to_contain_text("종료 코드 3")
        expect(drawer.locator(".execution-event", has_text="상태 관찰")).to_have_attribute("data-state", "error")
        for theme in ("dark", "light"):
            page.emulate_media(color_scheme=theme)
            for width, height in VIEWPORTS:
                page.set_viewport_size({"width": width, "height": height})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                drawer.locator(".failure-log").scroll_into_view_if_needed()
                page.screenshot(path=output / f"service-failure-{theme}-{width}x{height}.png", animations="disabled")
        assert not errors, errors


def exercise_password_schedule(browser, output, expect, temporary):
    """Reset a password and register a preset repeat job. The helper call is mocked; the secret must stay off the page."""
    from core import basic_controls, lac_admin, management
    secret = "Browser-Reset-6614-pine"
    app = create_app({"TESTING": True, "AUDIT_DB": Path(temporary) / "password-audit.sqlite3",
                      "ADMIN_LIVE": True, "FIREWALL_LIVE": False})
    student = SimpleNamespace(pw_uid=2001, pw_name="student01", pw_gid=2001)
    sent = []

    def helper(*args, stdin=None, **kwargs):
        if stdin is not None:
            sent.append(os.read(stdin, 1024).decode())
        return "verified\n"

    units = Path(temporary) / "units"
    units.mkdir(exist_ok=True)
    with (patch.object(basic_controls, "run", side_effect=helper),
          patch.object(management, "account", return_value=student),
          patch.object(management, "accounts", return_value=[("student01", "2001", "2001", "/home/student01", "/bin/bash")]),
          patch.object(lac_admin, "UNIT_DIR", units),
          patch.object(basic_controls, "schedules", return_value=("예약 없음", "패키지 목록 갱신 · 반복 · 12-28 03:30")),
          session(browser, app, "light", 1200, 700) as context):
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(ORIGIN + "/manage?operation=user-password&user=student01&focus=user")
        page.locator("details[data-drawer-url] > summary").click()
        drawer = page.locator("#work-drawer")
        drawer.get_by_role("button", name="변경 내용 확인", exact=True).click()
        form = drawer.locator("form[data-drawer-apply]")
        expect(form).to_be_visible(timeout=30000)
        expect(drawer.locator(".notice").last).to_contain_text("다음 로그인 때 비밀번호를 직접 바꿔야")
        expect(form.locator("input[name=password]")).to_have_attribute("autocomplete", "new-password")
        form.locator("input[name=password]").fill(secret)
        form.locator("input[name=password_confirm]").fill(secret + "x")
        form.locator("[name=confirm]").check()
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            for width, height in VIEWPORTS:
                page.set_viewport_size({"width": width, "height": height})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                form.scroll_into_view_if_needed()
                page.screenshot(path=output / f"password-form-{theme}-{width}x{height}.png", animations="disabled")
        form.locator("button").click()
        page.locator("#confirm-dialog").get_by_role("button", name="적용 요청").click()
        expect(drawer).to_contain_text("두 비밀번호가 다릅니다", timeout=20000)
        assert not sent
        form = drawer.locator("form[data-drawer-apply]")
        form.locator("input[name=password]").fill(secret)
        form.locator("input[name=password_confirm]").fill(secret)
        form.locator("[name=confirm]").check()
        form.locator("button").click()
        page.locator("#confirm-dialog").get_by_role("button", name="적용 요청").click()
        expect(drawer.locator(".drawer-content p[role=status]").first).to_contain_text("다음 로그인 때 변경 요구 확인", timeout=20000)
        assert sent == [secret + "\n"], "helper must receive the secret by stdin only"
        assert secret not in page.content()
        page.screenshot(path=output / "password-result-light-1200x700.png", animations="disabled")
        assert secret.encode() not in (Path(temporary) / "password-audit.sqlite3").read_bytes()

        page.goto(ORIGIN + "/manage?operation=job-repeat")
        page.locator("details[data-drawer-url] > summary").click()
        drawer.locator("select[name=job]").select_option("refresh")
        drawer.locator("select[name=day]").select_option("Mon")
        expect(drawer.locator("input[name=at]")).to_have_attribute("type", "time")
        drawer.locator("input[name=at]").fill("03:30")
        drawer.get_by_role("button", name="변경 내용 확인", exact=True).click()
        form = drawer.locator("form[data-drawer-apply]")
        expect(form).to_be_visible(timeout=30000)
        expect(drawer.locator(".notice").last).to_contain_text("매주 월요일 03:30")
        expect(drawer.locator(".notice").last).to_contain_text("매주 월요일 03:30에 실행합니다")
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            for width, height in VIEWPORTS:
                page.set_viewport_size({"width": width, "height": height})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=output / f"job-repeat-{theme}-{width}x{height}.png", animations="disabled")
        page.goto(ORIGIN + "/manage?operation=job-at")
        page.locator("details[data-drawer-url] > summary").click()
        expect(drawer.locator("input[name=when]")).to_have_attribute("type", "datetime-local")
        expect(drawer.locator("#when-help")).to_contain_text("24시간")
        page.goto(ORIGIN + "/manage")
        expect(page.locator(".schedule-summary")).to_contain_text("패키지 목록 갱신 · 반복")
        for theme in ("light", "dark"):
            page.emulate_media(color_scheme=theme)
            for width, height in ((1920, 1080), (1200, 700)):
                page.set_viewport_size({"width": width, "height": height})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=output / f"job-summary-{theme}-{width}x{height}.png", animations="disabled")
        assert not errors, errors


def exercise_resource_watch(browser, output, expect, temporary):
    """The incident page while linked: servers, usage, limits, a refused limit that stays as typed."""
    from core import link, remote
    database = Path(temporary) / "link" / "audit.sqlite3"
    long = "/srv/" + "backup-archive-" * 5
    usage = {"memory": (93.4, "사용 93.4% · 남은 메모리 0.5 GiB · 스왑 71% 사용"), "disk:/": (69.9, "사용 69.9% · 남은 공간 11.0 GiB"),
             "disk:/var": (95.1, "사용 95.1% · 남은 공간 812 MiB"), f"disk:{long}": (99.0, "사용 99.0% · 남은 공간 40 MiB"), "disk:/data": None}
    link.save(database, {"port": 8800, "key": "ab" * 32, "urgent": [], "exclude": [], "disk": 90, "memory": 90, "skip": [long],
                         "servers": {"1": {"at": "ops@192.0.2.10:22", "urgent": True}, "2": {"at": "ops@192.0.2.11:22", "urgent": False}}})
    servers = {str(i): remote.Server(str(i), name, f"192.0.2.{9 + i}", 22, "ops", "", "", None, "/x")
               for i, name in enumerate(("web-01", "db-01", "build-01", "아주 긴 이름을 붙인 사내 파일 공유 서버 이중화 예비 장비"), 1)}
    with closing(link.connect_db(database)) as db, db:
        at = link.now_text()
        db.executemany("INSERT INTO items VALUES(?,?,?,?,?)", [("", "disk:/var", "this-pc", "failed", at), ("", "memory", "this-pc", "failed", at),
                                                                  ("1", "nginx.service", "web-01", "failed", at), ("2", "server", "db-01", "failed", at)])
        for i, problem in (("1", ""), ("2", "제한 시간 안에 응답이 없습니다.")):
            link.fact(db, f"server:{i}", json.dumps({"at": at, "problem": problem, "blind": "", "usage": {} if problem else {"memory": [41.0, "사용 41.0% · 남은 메모리 9.4 GiB"]}}))
        db.executemany("INSERT INTO events(id, host, unit, state, at, body, status, ticket) VALUES(?,?,?,?,?,'{}','sent',?)",
                       [("1", "web-01", "nginx.service", "failed", at, 11), ("2", "this-pc", "disk:/var", "failed", at, 12), ("3", "db-01", "server", "failed", at, 13)])
        link.fact(db, "ok", at)
    app = create_app({"TESTING": True, "AUDIT_DB": database})
    with (patch("core.link.measure", return_value=(usage, True)), patch("core.link.remote.book", return_value=servers),
          patch("core.link.remote.look", side_effect=remote.Unseen("인증에 실패했습니다. 키 로그인만 쓸 수 있습니다."))):
        for theme in ("light", "dark"):
            for width, height in VIEWPORTS:
                with session(browser, app, theme, width, height) as context:
                    page = context.new_page()
                    page.goto(ORIGIN + "/link")
                    check_layout(page)
                    row = page.get_by_role("region", name="디스크와 메모리").locator("tr", has_text="디스크 /var")
                    expect(row).to_contain_text("부족")
                    expect(row).to_contain_text("90%")
                    expect(page.get_by_role("region", name="지금 실패한 서비스")).not_to_contain_text("디스크")
                    expect(page.get_by_role("region", name="접수 기록")).to_contain_text("디스크 /var")
                    far = page.get_by_role("region", name="다른 서버")
                    expect(far.locator("tr", has_text="web-01")).to_contain_text("정상")
                    expect(far.locator("tr", has_text="db-01")).to_contain_text("접속 안 됨")
                    page.screenshot(path=output / f"link-watch-{theme}-{width}x{height}.png", full_page=True)
        with session(browser, app, "light", 1280, 720) as context:
            page = context.new_page()
            page.goto(ORIGIN + "/link")
            page.get_by_label("디스크 부족 기준(%)").fill("85")
            page.get_by_label("메모리 부족 기준(%)").fill("")
            page.get_by_label("감시하지 않을 디스크").fill("var")
            page.locator("form", has=page.get_by_label("디스크 부족 기준(%)")).get_by_role("button", name="저장").click()
            expect(page.locator("[role=alert]", has_text="디스크 경로를 확인하세요")).to_be_visible()
            expect(page.get_by_label("디스크 부족 기준(%)")).to_have_value("85")
            page.get_by_label("감시하지 않을 디스크").fill("/var")
            page.locator("form", has=page.get_by_label("디스크 부족 기준(%)")).get_by_role("button", name="저장").click()
            expect(page.get_by_text("감시 설정을 저장했습니다.")).to_be_visible()
            saved = link.load(database)
            assert (saved["disk"], saved["memory"], saved["skip"]) == (85, None, ["/var"]), saved
            page.get_by_label("build-01 감시").check()
            page.get_by_label("web-01 긴급").uncheck()
            page.get_by_role("region", name="다른 서버").locator("xpath=..").get_by_role("button", name="저장").click()
            expect(page.locator("[role=alert]", has_text="build-01: 인증에 실패했습니다")).to_be_visible()
            assert {i: v["urgent"] for i, v in link.load(database)["servers"].items()} == {"1": False, "2": False}
            page.screenshot(path=output / "link-refused.png")


def seed_readiness_audit(database):
    from core import audit
    unit = "worker-health.service"
    for readiness, outcome in (
        ({"checked": True, "port": 18461, "accepted": True, "attempts": 5, "refused": 4, "other_errors": 0, "ms": 811, "timeout_s": 10.0},
         "실제 변경 완료 · 서비스 상태 active · 127.0.0.1:18461 연결 수락 · 0.8초 · 거부 4회"),
        ({"checked": False}, "실제 변경 완료 · 서비스 상태 active · 요청 응답 준비는 확인하지 않음"),
        ({"checked": True, "port": 18462, "accepted": False, "attempts": 51, "refused": 51, "other_errors": 0, "ms": 10144, "timeout_s": 10.0},
         "결과 미확인 · 서비스 상태 active, 127.0.0.1:18462 10초 안에 연결 수락 없음 · 거부 51회"),
    ):
        entry = audit.record(database, f"/usr/bin/systemctl restart {unit}")
        events = [{"kind": "command", "label": f"/usr/bin/systemctl show --property=ActiveState --value {unit}", "state": "ok", "ms": 12, "returncode": 0}]
        if readiness["checked"]:
            events.append({"kind": "socket", "label": f"connect() · 127.0.0.1:{readiness['port']}",
                           "state": "ok" if readiness["accepted"] else "error", "ms": readiness["ms"]})
        audit.finish_apply(database, entry, outcome, {
            "events": events, "ms": 900, "action": "service-restart",
            "verification": {"output": outcome.split(" · ", 1)[1], "returncode": 0,
                             "verified": readiness.get("accepted", True), "readiness": readiness}})


def main():
    from playwright.sync_api import expect, sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/lac-browser-check"))
    parser.add_argument("--network-storage", action="store_true", help="네트워크와 스토리지 미리보기만 검사")
    parser.add_argument("--service-readiness", action="store_true", help="서비스 응답 확인 미리보기만 검사")
    parser.add_argument("--password-schedule", action="store_true", help="비밀번호 재설정과 정해진 작업 예약만 검사")
    parser.add_argument("--part", choices=("light", "dark", "flow", "watch"), help="전체 검사의 한 부분만 (네 부분은 서로 독립이라 동시에 돌릴 수 있다)")
    args = parser.parse_args()
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="lac-browser-") as temporary, sync_playwright() as playwright:
        app = create_app({"TESTING": True, "AUDIT_DB": Path(temporary) / "audit.sqlite3",
                          "ADMIN_LIVE": True, "FIREWALL_LIVE": False})

        @app.before_request
        def prevent_system_changes():
            # Management previews write only to the temporary audit database.
            if request.method == "POST" and request.path not in ("/manage", "/soc", "/protection", "/file-backup", "/file-compression"):
                abort(403)

        browser = playwright.chromium.launch()
        try:
            home = Path(temporary) / "home"
            modules = browser_fixture(home)
            with (patch.object(files.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home))),
                  patch("core.process_control.target", return_value=(123, 1, 2, 3, "lac-sample")),
                  patch.dict(MODULES, modules), patch.object(soc, "scan", return_value=(0, 0)),
                  patch("web.app.service_boot_state", side_effect=lambda unit: {"worker-health.service": "disabled"}.get(unit, "enabled")),
                  patch("core.basic_controls.current_helper", return_value=True),
                  patch("core.handover.system.services", modules["services"][2])):
                if args.network_storage:
                    exercise_network_storage(browser, app, output, expect)
                    return
                if args.service_readiness:
                    exercise_service_readiness(browser, app, output, expect)
                    exercise_service_failure(browser, output, expect, temporary)
                    return
                if args.password_schedule:
                    exercise_password_schedule(browser, output, expect, temporary)
                    return
                if args.part in (None, "watch"):
                    exercise_resource_watch(browser, output, expect, temporary)
                for theme in ("light", "dark"):
                    if args.part in (None, theme):
                        capture(browser, app, output, expect, (theme,))
                if args.part not in (None, "flow"):
                    return
                exercise(browser, app, output, expect)
                exercise_handover(browser, app, output, expect)
                exercise_enterprise(browser, app, output, expect)
                exercise_service_readiness(browser, app, output, expect)
                exercise_service_failure(browser, output, expect, temporary)
                exercise_password_schedule(browser, output, expect, temporary)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
