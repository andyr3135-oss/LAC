"""Local Flask administration console."""
import os
import json
from tempfile import TemporaryDirectory
from hashlib import sha256
import secrets
import sqlite3
from datetime import datetime, timezone
from hmac import compare_digest
from http.client import HTTPException
from io import BytesIO
from itertools import accumulate
from pathlib import Path
from time import monotonic, time as wall_clock

from flask import Flask, abort, g, jsonify, redirect, render_template, request, send_file, session, url_for

from core import activity, audit, auth, files, file_tools, firewall, handover, link, management, practical, soc, soc_monitor, soc_response, telemetry
from core.modules import GUIDE, MODULES
from core import system
from core import process_control, basic_controls as controls, lac_admin
from core.system import service_boot_state, JOURNAL_WINDOWS, PRIORITIES, ReadError, journal, run_result
from web.settings import port, require_unprivileged, state_directory
from web.learning import CATEGORIES, LABS, LESSONS, LESSON_COMMANDS, WORK_RECORD


WEB_LABELS = {
    **{key: lab.label for key, lab in LABS.items()},
    **{key: lesson.label for key, lesson in LESSONS.items()},
    "manage": "시스템 설정",
    "soc": "침해 대응 SOC",
    "link": "장애 접수",
    "files": "파일 탐색기",
    "protection": "암호화",
    "file-backup": "백업",
    "file-compression": "압축",
    "learn": "학습 모드",
}


def menu_name(key):
    return WEB_LABELS[key].casefold()


WEB_NAVIGATION = (
    ("인프라", ("dashboard", "services", "processes", "network", "storage", "packages")),
    ("접근 및 보안", ("accounts", "groups", "firewall", "soc", "files", "protection", "file-backup", "file-compression", "manage")),
    ("운영 기록", ("logs", "audit", "link")),
)
PRIMARY_MODULES = frozenset(key for _, keys in WEB_NAVIGATION for key in keys)
MENU_SEARCH_KEYS = sorted(PRIMARY_MODULES, key=menu_name)
MODULE_CARDS = sorted(
    ((key, category) for category, _, keys in CATEGORIES for key in keys),
    key=lambda item: menu_name(item[0]),
)
GUIDE_LABELS = {item[0]: WEB_LABELS[key] for key, item in MODULES.items()}
GUIDE_LABELS["Audit"] = WEB_LABELS["audit"]
TERMINAL_LABS = tuple(key for key in LABS if key not in MODULES and key != "audit")
WEB_GUIDE = sorted(
    [(GUIDE_LABELS.get(label, label), explanation, commands, None)
     for label, explanation, commands in GUIDE]
    + [(lab.label, lab.evidence, ("\n".join(lab.checks),), key)
       for key, lab in LABS.items() if key in TERMINAL_LABS],
    key=lambda item: item[0].casefold(),
)
CLI_STATES = {
    "ok": "완료", "denied": "권한 부족", "missing": "명령 없음",
    "unavailable": "사용 불가", "timeout": "시간 초과",
    "limit": "출력 한도 초과", "error": "오류",
}


def create_app(config=None):
    app = Flask(__name__)
    data = state_directory()
    app.config.update(
        SECRET_KEY=secrets.token_hex(32),
        MAX_CONTENT_LENGTH=110000,
        AUDIT_DB=Path(os.environ.get("LAC_AUDIT_DB", data / "audit.sqlite3")),
        AUTH_DB=data / "auth.sqlite3",
        AUTH_ENABLED=None,
        SESSION_COOKIE_NAME="lac_session",
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_HTTPONLY=True,
        ADMIN_LIVE=os.environ.get("LAC_ENABLE_ADMIN", "1") == "1",
        FIREWALL_LIVE=None,
    )
    if config:
        app.config.update(config)
    if app.config["AUTH_ENABLED"] is None:
        app.config["AUTH_ENABLED"] = not app.testing
    credential_key = auth.signing_key(app.config["AUTH_DB"]) if app.config["AUTH_ENABLED"] else None
    if credential_key:
        app.secret_key = credential_key
    if app.config["FIREWALL_LIVE"] is None:
        setting = os.environ.get("LAC_ENABLE_FIREWALL")
        app.config["FIREWALL_LIVE"] = app.config["ADMIN_LIVE"] if setting is None else setting == "1"

    @app.template_filter()
    def by_menu_name(keys):
        return sorted(keys, key=menu_name)

    @app.template_filter()
    def soc_time(value):
        return datetime.fromtimestamp(value).astimezone().strftime("%Y-%m-%d %H:%M:%S")

    @app.template_filter()
    def link_time(value):
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S") if value else "—"

    app.add_template_filter(link.label, "link_label")
    app.add_template_test(link.is_resource, "resource")

    @app.template_filter()
    def file_date(value):
        return datetime.fromtimestamp(value).astimezone().strftime("%Y-%m-%d %H:%M")

    @app.template_filter()
    def file_size(value):
        if value < 1024:
            return f"{value} B"
        for scale, unit in ((1024**3, "GiB"), (1024**2, "MiB"), (1024, "KiB")):
            if value >= scale:
                return f"{value / scale:.1f} {unit}"

    @app.context_processor
    def navigation_context():
        return {
            "high_risk": management.HIGH_RISK,
            "settle_seconds": management.SETTLE_SECONDS,
            "shortcuts": controls.SHORTCUTS, "control_labels": management.ACTIONS,
            "pending_change": controls.pending() if getattr(g, "lac_authenticated", False) or app.testing else None,
            "helper_ready": controls.installed(),
            "labels": WEB_LABELS, "navigation": WEB_NAVIGATION,
            "labs": LABS, "categories": CATEGORIES, "lessons": LESSONS,
            "menu_search_keys": MENU_SEARCH_KEYS, "module_cards": MODULE_CARDS,
            "navigation_icons": PRIMARY_MODULES | {"learn"},
            "practical_modules": practical.ACTIONS.keys(),
            "cli_events": activity.events.get() or [], "cli_states": CLI_STATES,
            "drawer_request": request.headers.get("X-LAC-Drawer") == "1",
        }

    @app.before_request
    def local_host_only():
        if request.endpoint not in ("preview_management", "apply_management") and (request.content_length or 0) > 4096:
            abort(413)
        if request.host.partition(":")[0].lower() not in ("localhost", "127.0.0.1"):
            abort(400)
        if not (app.testing and app.config.get("ARCHIVE_TESTS")):
            if request.endpoint in {"learning_mode", "learning_module", "soc_example", "soc_response_example",
                                    "practice", "download_practice"}:
                abort(404)
            if request.endpoint == "page" and request.view_args.get("module", "dashboard") not in PRIMARY_MODULES:
                abort(404)
        g.activity_token = activity.events.set([])
        if request.endpoint in {"login", "static"} or not app.config["AUTH_ENABLED"]:
            return None
        try:
            authenticated = credential_key and auth.active(app.config["AUTH_DB"], session.get("auth"))
        except sqlite3.Error:
            abort(503)
        if not authenticated:
            if (request.endpoint in {"handover_export", "dashboard_metrics", "soc_health", "download_practice", "file_tree", "service_log"}
                    or request.method != "GET" or request.headers.get("X-LAC-Drawer") == "1"):
                abort(401)
            return redirect(url_for("login"))
        g.lac_authenticated = True
        return None

    @app.teardown_request
    def end_activity(_error):
        token = g.pop("activity_token", None)
        if token is not None:
            activity.events.reset(token)

    @app.after_request
    def response_headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        )
        return response

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not app.config["AUTH_ENABLED"]:
            return redirect(url_for("page"))
        if not credential_key:
            return render_template("login.html", setup_required=True), 503
        if request.method == "POST":
            if not valid_csrf():
                abort(403)
            try:
                token, status = auth.login(app.config["AUTH_DB"], request.form.get("password", ""))
            except sqlite3.Error:
                abort(503)
            if token:
                if auth.active(app.config["AUTH_DB"], session.get("auth")):
                    auth.logout(app.config["AUTH_DB"], session["auth"])
                session.clear()
                session.update(auth=token, csrf=secrets.token_hex(24))
                return redirect(url_for("page"), code=303)
            error = ("로그인 시도가 많습니다. 1분 뒤 다시 시도하세요." if status == 429
                     else "관리자 암호를 확인하세요.")
            return render_template("login.html", token=session["csrf"], error=error), status
        return render_template("login.html", token=session.setdefault("csrf", secrets.token_hex(24)))

    @app.post("/logout")
    def logout():
        if not g.get("lac_authenticated") or not valid_csrf():
            abort(403)
        try:
            auth.logout(app.config["AUTH_DB"], session["auth"])
        except sqlite3.Error:
            abort(503)
        session.clear()
        return redirect(url_for("login"), code=303)

    @app.get("/soc/health")
    def soc_health():
        return jsonify(soc_monitor.health(app.config["AUDIT_DB"]))

    @app.get("/dashboard/handover.json")
    def handover_export():
        report = jsonify(handover.snapshot(app.config["AUDIT_DB"]))
        report.headers["Content-Disposition"] = 'attachment; filename="lac-handover.json"'
        report.headers["Cache-Control"] = "no-store"
        return report

    @app.get("/dashboard/metrics")
    def dashboard_metrics():
        return jsonify(telemetry.snapshot())

    @app.get("/services/log")
    def service_log():
        unit = request.args.get("unit", "")
        if not unit:
            abort(400)
        try:
            result, = journal(unit)
        except ValueError:
            abort(400)
        return jsonify(state=result.state, message=result.message, lines=[row[0] for row in result.rows[-8:]])

    @app.get("/services/boot")
    def service_boot():
        try:
            value = service_boot_state(request.args.get("unit", ""))
        except ValueError:
            abort(400)
        except ReadError:
            return jsonify(state="error", value="", message="부팅 설정을 조회할 수 없습니다.")
        return jsonify(state="ok", value=value or "알 수 없음")

    @app.get("/learn")
    def learning_mode():
        return render_template("learning.html", module="learn")

    def render_learning_module(module):
        lab = LABS[module]
        return render_template(
            "lab.html", module=module, description=lab.description, lab=lab, learning_view=True,
            open_lab=True, management_url=url_for("manage", operation="permissions") if module == "permissions" else None,
            management_label="권한 변경 미리보기",
        )

    @app.get("/learn/<module>")
    def learning_module(module):
        if module not in LABS:
            abort(404)
        return render_learning_module(module)

    app.add_template_global(soc.priority, "case_priority")

    @app.get("/learn/soc")
    def soc_example():
        step = request.args.get("step", 2, type=int)
        if step not in (1, 2, 3):
            abort(400)
        return render_template("soc_example.html", module="soc", learning_view=True, step=step)

    @app.get("/learn/soc/response")
    def soc_response_example():
        step = request.args.get("step", 0, type=int)
        if step not in range(5):
            abort(400)
        with TemporaryDirectory(prefix="lac-soc-example-") as directory:
            path = Path(directory) / "example.sqlite3"
            source = "192.0.2.8"
            entries = [json.dumps({"_COMM": "sshd", "__REALTIME_TIMESTAMP": str(600000000 + i * 1000000),
                                   "MESSAGE": f"{result} password for demo from {source} port 2022 ssh2"})
                       for i, result in enumerate(["Failed"] * 5 + ["Accepted"])]
            soc.ingest(path, "\n".join(entries))
            rules = []

            def simulated_ufw(*args):
                if args == ("status", "numbered"):
                    return "Status: active\n" + "\n".join(rules)
                if args == soc_response.rule(source):
                    rules.append(f"[ 1] 22/tcp DENY IN {source}")
                    return ""
                raise ValueError("Invalid simulation action")

            for action in ("preview", "approve", "execute", "verify")[:step]:
                soc_response.act(path, 1, action, "example", True, simulated_ufw)
            case, plan, history, evidence = soc_response.read(path, 1)
        return render_template("soc_response.html", module="soc", learning_view=True, demo=True, step=step,
                               case=case, plan=plan, history=history, evidence=evidence)

    @app.route("/soc/cases/<int:case_id>", methods=["GET", "POST"])
    def soc_case(case_id):
        if not 0 < case_id < 2**63:
            abort(404)
        database = app.config["AUDIT_DB"]
        enabled = app.config["FIREWALL_LIVE"]
        error = None
        try:
            if request.method == "POST":
                if not valid_csrf() or request.remote_addr not in ("127.0.0.1", "::1"):
                    abort(403)
                owner = sha256(session["csrf"].encode()).hexdigest()
                try:
                    soc_response.act(database, case_id, request.form.get("action"), owner, enabled)
                except soc_response.Conflict as exc:
                    error = str(exc)
                else:
                    return redirect(url_for("soc_case", case_id=case_id), code=303)
            case, plan, history, evidence = soc_response.read(database, case_id)
            if not case:
                abort(404)
            return render_template("soc_response.html", module="soc", case=case, plan=plan, history=history,
                                   evidence=evidence, enabled=enabled, error=error,
                                   token=session.setdefault("csrf", secrets.token_hex(24))), 409 if error else 200
        except sqlite3.Error:
            abort(503)

    @app.route("/soc", methods=["GET", "POST"])
    def security_operations():
        model = os.environ.get("LAC_SOC_MODEL")
        database = app.config["AUDIT_DB"]
        scope = request.args.get("scope", "all")
        if scope not in ("all", "urgent", "open", "closed"):
            abort(400)
        query = request.args.get("q", "").strip()[:120]

        def render_queue(**extra):
            data = soc.workbench(database, query, scope, request.args.get("p", 1, type=int))
            return render_template("soc.html", module="soc", model=model, stages=soc.STAGES,
                                   monitor=soc_monitor.latest(database), health=soc_monitor.health(database),
                                   coverage=soc_monitor.coverage(database), token=session.setdefault("csrf", secrets.token_hex(24)),
                                   **data, **extra)

        try:
            if request.method == "POST":
                if not valid_csrf():
                    abort(400)
                if request.form.get("action") == "scan":
                    try:
                        count, rows = soc.scan(database)
                        session["soc_result"] = f"SSH 저널 {rows}건 조회 · 탐지 조건에 일치한 사건 {count}건." + (
                            " 최근 1,000건만 분석했습니다." if rows >= 1000 else "")
                    except ReadError as exc:
                        session["soc_result"] = str(exc)
                    except ValueError:
                        session["soc_result"] = "저널 형식을 읽을 수 없어 분석을 중단했습니다."
                elif request.form.get("action") == "explain":
                    case_id = request.form.get("case", type=int)
                    if not case_id or not 0 < case_id < 2**63:
                        abort(400)
                    case = soc_response.read(database, case_id)[0]
                    if not model or case is None:
                        abort(400)
                    try:
                        advice = soc.explain(case, model)
                    except (OSError, ValueError, HTTPException):
                        advice = "모델 응답을 읽을 수 없습니다. 로컬 Ollama 서비스와 모델 이름을 확인하세요."
                    return render_queue(explained=case["id"], advice=advice)
                elif not soc.advance(database, request.form.get("case", type=int), request.form.get("stage")):
                    abort(409)
                return redirect(url_for("security_operations"), code=303)
            return render_queue()
        except sqlite3.Error:
            abort(503)

    @app.get("/")
    @app.get("/<module>")
    def page(module="dashboard"):
        if module in LESSONS:
            lesson = LESSONS[module]
            return render_template("project.html" if module == "project-lab" else "lesson.html",
                                   module=module, lesson=lesson, learning_view=True,
                                   description=lesson.description, commands=LESSON_COMMANDS.get(module, ()),
                                   work_record=WORK_RECORD)
        if module not in LABS:
            abort(404)
        lab = LABS[module]
        if module == "services":
            services, = MODULES[module][2]()
            counts = {"all": len(services.rows), "running": 0, "inactive": 0, "failed": 0}
            units = []
            for name, load, active, sub, *description in sorted(services.rows, key=lambda row: row[0].casefold()):
                state = "running" if active == "active" and sub == "running" else active
                if state in counts:
                    counts[state] += 1
                units.append((name, load, active, sub, description[0] if description else "", state))
            return render_template("services.html", module=module, source=services, units=units, counts=counts)
        if module == "firewall":
            return render_firewall()
        if module == "audit":
            try:
                shift_only = request.args.get("scope") == "shift"
                history = (audit.shift_review(app.config["AUDIT_DB"], datetime.now(timezone.utc))
                           if shift_only else audit.history(app.config["AUDIT_DB"]))
                audit_details = audit.details(app.config["AUDIT_DB"], [row[0] for row in history])
            except (OSError, sqlite3.Error):
                return render_template("audit.html", module=module, description=lab.description,
                                       error="감사 기록을 읽을 수 없습니다."), 503
            return render_template("audit.html", module=module, description=lab.description, history=history, audit_details=audit_details, shift_only=shift_only)
        if module in ("storage", "packages"):
            is_storage = module == "storage"
            return render_template(
                "page.html", module=module,
                description="장치와 마운트별 용량을 확인합니다." if is_storage else
                            "운영 도구를 설치하거나 제거하고 전체 설치 목록을 검색합니다.",
                tables=system.storage() if is_storage else system.packages(management.MANAGED_PACKAGES),
                refresh_url=url_for("page", module=module))
        if module in TERMINAL_LABS:
            return render_learning_module(module)
        _, _, collect = MODULES[module]
        query = request.args.get("q", "")[:120]
        selection_key = "group" if module == "groups" else "user"
        selected = request.args.get(selection_key) or None
        unit = request.args.get("unit", "")
        priority = request.args.get("priority", "")
        keyword = request.args.get("keyword", "")
        window = request.args.get("window", "")
        error = None
        tables = []
        overview = None
        choices = None
        all_identities = request.args.get("scope") == "all" or bool(query)
        try:
            if module in ("accounts", "groups"):
                choices = collect(query)[0] if all_identities else management.login_identity_choices(module)
                if selected is not None:
                    tables = collect(selected=selected)
                    if (not all_identities and tables[0].state == "ok"
                            and selected not in {row[0] for row in choices.rows}):
                        all_identities = True
                        choices = collect()[0]
            elif module == "logs":
                tables = journal(unit, priority, keyword, window, request.args.get("boot", ""), request.args.get("kernel") == "1")
            elif collect:
                tables = collect()
        except ValueError as exc:
            error = str(exc)
        if module == "dashboard" and tables:
            overview, *tables = tables
        regular_uids = regular_gids = ()
        if selected and module in ("accounts", "groups") and tables and tables[0].state == "ok":
            try:
                regular_uids = management.regular_range("UID")
                if module == "groups":
                    regular_gids = management.regular_range("GID")
            except (OSError, ValueError):
                error = "계정 변경 범위를 확인할 수 없습니다."
        return render_template(
            "dashboard.html" if module == "dashboard" else "page.html",
            module=module, description=lab.description, overview=overview,
            root_volume=next((row for row in tables[0].rows if len(row) >= 6 and row[-1] == "/"), None)
            if module == "dashboard" and tables else None,
            eligible_pids=process_control.eligible(tables[0].rows) if module == "processes" and tables else (),
            tables=tables, query=query, selected=selected, choices=choices,
            all_identities=all_identities, selection_key=selection_key, unit=unit, priority=priority,
            management_url=(url_for("manage", operation=management.MODULE_ACTIONS[module][0])
                            if module in management.MODULE_ACTIONS else None),
            management_label={"accounts": "사용자 추가", "groups": "그룹 만들기"}.get(module, "설정 변경"),
            regular_uids=regular_uids, regular_gids=regular_gids, console_uid=os.geteuid(),
            host=telemetry.host_identity() if module == "dashboard" else None,
            updated_at=datetime.now().astimezone().strftime("%H:%M:%S") if module == "dashboard" else None,
            keyword=keyword, priorities=PRIORITIES, window=window, journal_windows=JOURNAL_WINDOWS,
            shift=handover.snapshot(app.config["AUDIT_DB"]) if module == "dashboard" else None,
            collector=soc_monitor.health(app.config["AUDIT_DB"]) if module == "dashboard" else None,
            guide=WEB_GUIDE, error=error,
            refresh_url=url_for("page", module=module, **{
                key: request.args[key] for key in ("q", "user", "group", "unit", "priority", "keyword", "window", "scope", "boot", "kernel")
                if key in request.args
            }) if module != "guide" else None,
        ), 400 if error else 200

    @app.route("/files", methods=["GET", "POST"])
    def browse_files():
        relative = request.form.get("path", "") if request.method == "POST" else request.args.get("path", "")
        error = None
        status = 200
        if request.method == "POST":
            if request.remote_addr not in ("127.0.0.1", "::1") or not valid_csrf():
                abort(403)
            intent = request.form.get("intent", "archive")
            if intent == "create":
                try:
                    kind = request.form.get("kind")
                    if kind not in {"file", "directory"}:
                        raise ValueError("파일 또는 폴더를 선택하세요.")
                    created = request.form.get("name", "")
                    files.create(relative, created, folder=kind == "directory")
                except ValueError as exc:
                    error, status = str(exc), 400
                except FileExistsError:
                    error, status = "같은 이름의 항목이 이미 있습니다.", 409
                except OSError:
                    error, status = "현재 폴더에 새 항목을 만들 수 없습니다.", 403
                else:
                    try:
                        audit.record_outcome(app.config["AUDIT_DB"], "내부 API · 파일 탐색기",
                                             "새 폴더 생성" if kind == "directory" else "새 파일 생성")
                    except (OSError, sqlite3.Error):
                        error, status = "항목은 생성됐지만 감사 기록을 저장할 수 없습니다.", 503
                    else:
                        session["files_created"] = relative
                        return redirect(url_for("browse_files", path=relative), code=303)
            elif intent != "archive":
                abort(400)
            else:
                return archive_files(relative)
        return render_files(relative, error, status)

    def render_files(relative, error=None, status=200):
        items, parents = [], []
        file_controls = False
        file_mutations = False
        try:
            items, file_mutations = files.listing(relative)
            file_controls = True
            if relative:
                parts = relative.split("/")
                parents = list(zip(parts, accumulate(parts, lambda parent, part: f"{parent}/{part}")))
        except ValueError as exc:
            error, status = str(exc), 400
        except OSError:
            error, status = "폴더가 없거나 현재 계정에 조회 권한이 없습니다.", 404
        return render_template(
            "files.html", module="files", folder=relative, parents=parents, entries=items, uid=os.geteuid(),
            file_controls=file_controls, file_mutations=file_mutations,
            token=session.setdefault("csrf", secrets.token_hex(24)), error=error,
            created=request.method == "GET" and session.pop("files_created", None) == relative,
        ), status

    @app.route("/protection", defaults={"module": "protection"}, methods=["GET", "POST"])
    @app.route("/file-backup", defaults={"module": "file-backup"}, methods=["GET", "POST"])
    @app.route("/file-compression", defaults={"module": "file-compression"}, methods=["GET", "POST"])
    def file_operations(module="protection"):
        db = app.config["AUDIT_DB"]
        folder = request.form.get("path", request.args.get("path", ""))
        names = request.form.getlist("file") or request.args.getlist("file")
        action = request.form.get("action", "")
        token = session.setdefault("csrf", secrets.token_hex(24))
        if request.method == "POST" and (not valid_csrf() or request.remote_addr not in ("127.0.0.1", "::1")):
            abort(403)
        message = error = None
        digest = {}
        members = []
        status = 200
        jobs = []
        try:
            files.validate_path(folder)
            if action == "cancel":
                if request.form.get("confirm") != "yes":
                    abort(400)
                file_tools.cancel(db, request.form.get("job", type=int))
                audit.record_outcome(db, "예약 백업", "예약 삭제 · 기존 백업 보존")
                return redirect(url_for("file_operations", module="file-backup", path=folder), code=303)
            if module == "file-backup":
                jobs = file_tools.schedules(db)
            if names:
                data = file_tools.read(folder, names)
                digest = file_tools.hashes(data)
                fingerprint = sha256(json.dumps([folder, digest]).encode()).hexdigest()
                if request.method == "POST" and not action:
                    session["file_preview"] = fingerprint
                elif request.method == "POST" and (action not in file_tools.ACTIONS or request.form.get("confirm") != "yes"
                      or fingerprint != session.get("file_preview")):
                    digest = {}
                    raise ValueError("선택이나 내용이 바뀌었습니다. 파일 탐색기에서 다시 선택하세요.")
                elif request.method == "POST" and action == "compare":
                    expected = request.form.get("expected", "").strip().lower()
                    message = "SHA-256 일치" if expected in digest.values() else "SHA-256 불일치"
                    audit.record_outcome(db, file_tools.ACTIONS[action], message)
                elif request.method == "POST":
                    if action == "schedule":
                        file_tools.schedule(db, folder, names, request.form.get("clock", ""))
                        destination = url_for("file_operations", module="file-backup", path=folder)
                    else:
                        password = request.form.get("password", "")
                        if action in ("encrypt", "gpg") and password != request.form.get("repeat"):
                            raise ValueError("두 암호가 일치하지 않습니다.")
                        result = file_tools.execute(action, folder, data, password)
                        destination = url_for("browse_files", path=result)
                    session.pop("file_preview", None)
                    audit.record_outcome(db, file_tools.ACTIONS[action], f"완료 · 파일 {len(names)}개")
                    return redirect(destination, code=303)
                if module != "protection" and not action and len(names) == 1 and names[0].lower().endswith((".zip", ".tar", ".tar.gz", ".tar.xz")):
                    members = list(file_tools.contents(names[0], data[names[0]]))
        except (OSError, ValueError, sqlite3.Error) as exc:
            error = str(exc) if isinstance(exc, ValueError) else "파일 접근 또는 기록 저장 실패 · 결과 폴더와 예약을 확인하세요."
            status = 400 if isinstance(exc, ValueError) else 503
            if action in file_tools.ACTIONS and status == 400:
                audit.record_outcome(db, file_tools.ACTIONS[action], "실패 · 입력 또는 파일 확인 필요")
        return render_template("file_tools.html", module=module, folder=folder, digest=digest,
                               members=members, jobs=jobs, token=token, message=message, error=error), status

    @app.get("/files/tree")
    def file_tree():
        relative = request.args.get("path", "")
        try:
            folders = [(entry.name, files.entry_path(relative, entry.name)) for entry in files.entries(relative)
                       if entry.directory and entry.owner == os.geteuid()
                       and len(relative) + bool(relative) + len(entry.name) <= 240]
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except OSError:
            return jsonify(error="폴더를 열 수 없습니다."), 404
        return jsonify(folders=folders)

    def archive_files(relative):
        selected = request.form.getlist("file")
        try:
            output = files.archive(relative, selected)
            audit.record_outcome(app.config["AUDIT_DB"], "내부 API · zipfile.ZipFile",
                                 f"ZIP 생성 · 파일 {len(selected)}개 · CRC 검증 통과")
        except ValueError as exc:
            return render_files(relative, str(exc), 400)
        except (OSError, sqlite3.Error):
            return render_files(relative, "선택한 파일을 읽거나 ZIP 실행 결과를 저장할 수 없습니다.", 503)
        return send_file(output, mimetype="application/zip", as_attachment=True, download_name="lac-selection.zip")

    def render_firewall(error=None, status=200):
        token = session.setdefault("csrf", secrets.token_hex(24))
        database = app.config["AUDIT_DB"]
        entry_id = request.args.get("entry", type=int)
        try:
            history = audit.history(database, firewall_only=True)
            entry = audit.lookup(database, entry_id) if entry_id and 0 < entry_id < 2**63 else None
        except (OSError, sqlite3.Error):
            history, entry = [], None
            error = error or "감사 기록을 읽을 수 없습니다."
            status = 503
        is_preview = entry is not None and entry[3] == audit.OUTCOME
        recent = session.get("firewall_cli", {})
        if entry is not None and entry[0] == recent.get("entry"):
            activity.events.get().extend(recent.get("events", []))
        return render_template(
            "firewall.html", module="firewall", description="방화벽 정책을 조회하고 포트별 접근 규칙을 관리합니다.",
            drawer_title="방화벽 규칙",
            token=token, entry=entry, history=history,
            backends={"IPv4": firewall.backend("iptables"), "IPv6": firewall.backend("ip6tables")},
            rulesets=list(firewall.inspect_rules()) if request.args.get("inspect") == "1" else (),
            verification=audit.VERIFY, error=error, values=request.form if request.method == "POST" else request.args,
            live=app.config["FIREWALL_LIVE"],
            can_apply=app.config["FIREWALL_LIVE"] and firewall.available(),
            is_preview=is_preview,
            cli_note="미리보기를 생성했습니다. 방화벽 명령은 실행되지 않았습니다." if is_preview else None,
            owned_preview=entry is not None and entry[0] == session.get("firewall_preview"),
        ), status

    def valid_csrf():
        expected = session.get("csrf")
        supplied = request.form.get("csrf", "")
        return expected and compare_digest(supplied.encode(), expected.encode())

    @app.route("/link", methods=["GET", "POST"])
    def service_link():
        """Send failed services and short disks or memory to PIOC. Nothing on this host is changed."""
        database, error = app.config["AUDIT_DB"], None
        form = request.form
        try:
            if request.method == "POST":
                if not valid_csrf():
                    abort(403)
                action = form.get("action")
                try:
                    if action == "connect":
                        link.connect(database, form.get("port", ""), form.get("key", ""))
                        done = "PIOC와 연결했습니다."
                    elif action == "change":
                        link.change(database, form.get("urgent", ""), form.get("exclude", ""), form.get("disk"), form.get("memory"), form.get("skip"))
                        done = "감시 설정을 저장했습니다."
                    elif action == "servers":
                        refused = link.choose(database, {i: i in form.getlist("urgent") for i in form.getlist("watch")})
                        done = "감시할 서버를 저장했습니다."
                        if refused:
                            session["link_refused"] = [[name[:60], reason[:120]] for name, reason in list(refused.items())[:10]]
                            done = "접속하지 못한 서버를 빼고 저장했습니다."
                    elif action == "disconnect":
                        link.disconnect(database)
                        done = "PIOC 연결을 해제했습니다."
                    else:
                        abort(400)
                except link.LinkError as exc:
                    error = str(exc)
                else:
                    audit.record_outcome(database, f"PIOC 장애 접수 · {action}", done)
                    session["link_saved"] = done
                    return redirect(url_for("service_link"), code=303)
            view = link.overview(database)
        except (sqlite3.Error, OSError):
            abort(503)
        if error and form.get("action") == "change":      # keep what was typed
            view.update({name: form.get(name, "") for name in ("urgent", "exclude", "disk", "memory", "skip")})
        return render_template("link.html", module="link", view=view, error=error, saved=session.pop("link_saved", None),
                               refused=session.pop("link_refused", []),
                               token=session.setdefault("csrf", secrets.token_hex(24))), 400 if error else 200

    @app.route("/practice/<module>", methods=["GET", "POST"])
    def practice(module):
        exercises = practical.ACTIONS.get(module)
        if exercises is None:
            abort(404)
        lab = LABS[module]
        database = app.config["AUDIT_DB"]
        owner = session.setdefault("practice_owner", secrets.token_hex(24))
        token = session.setdefault("csrf", secrets.token_hex(24))
        error = None
        status = 200
        entry = request.args.get("run", type=int)
        if entry is not None and not 0 < entry < 2**63:
            abort(404)
        if request.method == "POST":
            if request.remote_addr not in ("127.0.0.1", "::1") or not valid_csrf():
                abort(403)
            selected = request.form.get("exercise")
            exercise = next((item for item in exercises if item.key == selected), None)
            if exercise is None:
                abort(400)
            try:
                result = practical.perform(exercise, request.form, Path(database).parent)
            except ValueError as exc:
                error, status = str(exc), 400
            except (OSError, RuntimeError):
                error, status = "실습 작업 디렉터리를 준비할 수 없습니다.", 503
            else:
                try:
                    entry = audit.save_practice(database, owner, module, f"{lab.label} · {exercise.label}", result)
                except (OSError, sqlite3.Error):
                    error, status = f"{result.message} 결과를 감사 기록에 저장하지 못했습니다.", 503
                else:
                    return redirect(url_for("practice", module=module, run=entry), code=303)
        try:
            previous = audit.read_practice(database, owner, module, entry)
        except (OSError, sqlite3.Error):
            previous = None
            error, status = error or "저장된 실습 결과를 읽을 수 없습니다.", 503
        if entry is not None and previous is None and not error:
            abort(404)
        return render_template(
            "practice.html", module=module, description=lab.description,
            drawer_title=f"{lab.label} 실습", exercises=exercises, token=token, learning_view=True,
            result=previous, error=error,
        ), status

    @app.get("/practice/<module>/download/<int:entry>")
    def download_practice(module, entry):
        if module not in practical.ACTIONS or not 0 < entry < 2**63:
            abort(404)
        try:
            artifact = audit.read_practice(app.config["AUDIT_DB"], session.get("practice_owner"),
                                           module, entry, download=True)
        except (OSError, sqlite3.Error):
            abort(503)
        if artifact is None:
            abort(404)
        name, data = artifact
        return send_file(BytesIO(data), mimetype="application/octet-stream", as_attachment=True, download_name=name)

    def failure_log(detail):
        """Read the unit's journal since the change started. Shown on the page, never written to the audit DB."""
        verification = detail.get("verification") or {}
        if not verification.get("failure") or not detail.get("started_at"):
            return None
        try:
            entries, = journal(verification["unit"], since_epoch=max(0, int(detail["started_at"]) - 1))
        except (KeyError, ValueError):
            return None
        return {"state": entries.state, "message": entries.message, "lines": [row[0] for row in entries.rows[-12:]],
                "unit": verification["unit"]}

    def render_management(action, error=None, status=200, prepared=None, review=None, values=None):
        fields = management.ACTIONS[action][1]
        devices = []
        if "device" in fields and prepared is None:
            try:
                devices = [d for d in controls.partitions().values() if controls.disk_available(d, action)]
            except (ReadError, ValueError):
                error = "파티션을 조회할 수 없습니다."
        if values is None:
            values = request.form if request.method == "POST" else request.args
        if action == "file-edit" and request.method == "GET" and values.get("path"):
            try:
                text, revision, _ = controls.read_text(values["path"])
                values = dict(values, content=text, revision=revision)
            except (ValueError, OSError) as exc:
                error = str(exc)
        focus = values.get("focus")
        if focus not in ("user", "group"):
            focus = None
        profiles = []
        profile_error = None
        identity_options = {}
        identity_error = None
        if prepared is None:
            try:
                identity_options = management.identity_options(action, focus, values.get(focus))
                if any(not options for options in identity_options.values()):
                    identity_error = "선택 가능한 사용자 또는 그룹이 없습니다."
            except (OSError, ValueError, ReadError) as exc:
                identity_error = f"사용자 또는 그룹 목록을 읽을 수 없습니다. {exc}"
        if "profile" in fields and prepared is None:
            try:
                profiles = management.profiles()
                if not profiles:
                    profile_error = "등록된 NetworkManager 연결 프로필이 없습니다."
            except ReadError as exc:
                profile_error = str(exc)
        try:
            history = audit.history(app.config["AUDIT_DB"])
        except (OSError, sqlite3.Error):
            history = []
            error = error or "감사 기록을 읽을 수 없습니다."
            status = 503
        result = request.args.get("result", type=int)
        recent = session.get("system_result", {})
        if result is not None and result == recent.get("entry"):
            activity.events.get().extend(recent.get("events", []))
            values = recent.get("values", values)
            focus = values.get("focus")
        else:
            recent = {}
        if recent:
            try:
                recent = {**recent, "detail": audit.details(app.config["AUDIT_DB"], [result]).get(result, {})}
            except (OSError, sqlite3.Error):
                error = error or "감사 상세를 읽을 수 없습니다."
            recent = {**recent, "failure_log": failure_log(recent.get("detail") or {})}
        back = None
        if focus in ("user", "group"):
            query_key = focus
            target = values.get(focus)
            if recent.get("outcome", "").startswith("실제 변경 완료"):
                if action in ("user-delete", "group-delete"):
                    target = None
                elif action == "group-rename":
                    target = values.get("new_group")
            module_key = "accounts" if focus == "user" else "groups"
            back = (url_for("page", module=module_key, **({query_key: target} if target else {})),
                    "사용자" if focus == "user" else "그룹")
        return render_template(
            "manage.html", module="manage", description="현재 호스트의 설정을 조회하고 변경합니다.",
            drawer_title=management.ACTIONS[action][0],
            action=action, actions=management.ACTIONS, service_actions=management.MODULE_ACTIONS["services"], field_labels=management.FIELDS, fields=fields,
            managed_packages=management.MANAGED_PACKAGES,
            helper_ready=controls.helper_ready(action),
            devices=devices, jobs=controls.LABELS, schedule_days=controls.DAYS, needs_helper=action in controls.ADMIN,
            schedules=controls.schedules() if not request.headers.get("X-LAC-Drawer") else None,
            values=values, focus=focus, back=back,
            profiles=profiles, profile_error=profile_error,
            identity_options=identity_options, identity_error=identity_error, error=error,
            enabled=app.config["ADMIN_LIVE"], prepared=prepared, review=review, history=history,
            result=recent, token=session.setdefault("csrf", secrets.token_hex(24)),
            cli_note="실제 적용을 선택하면 이 요청의 실행 결과가 여기에 표시됩니다."
            if prepared and app.config["ADMIN_LIVE"] else None,
        ), status

    @app.get("/manage")
    def manage():
        action = request.args.get("operation", "user-add")
        if action not in management.ACTIONS:
            abort(404)
        return render_management(action)

    @app.post("/manage")
    def preview_management():
        action = request.form.get("operation")
        if action not in management.ACTIONS or not valid_csrf():
            abort(400)
        values = {field: request.form.get(field, "") for field in management.ACTIONS[action][1]}
        values = {field: value if field in {"path", "new_name", "content"} else value.strip() for field, value in values.items()}
        if request.form.get("focus") in ("user", "group"):
            values["focus"] = request.form["focus"]
        try:
            prepared = management.plan(action, values)
            entry = audit.record(app.config["AUDIT_DB"], prepared.command)
        except (ValueError, ReadError) as exc:
            return render_management(action, str(exc), 400)
        except PermissionError:
            return render_management(action, "현재 사용자에게 경로 또는 시스템 원본 읽기 권한이 없습니다.", 403)
        except OSError as exc:
            return render_management(action, f"경로 또는 시스템 원본을 읽을 수 없습니다. ({exc.strerror})", 400)
        except sqlite3.Error:
            return render_management(action, "감사 기록을 저장할 수 없습니다.", 503)
        session["system_preview"] = {
            "entry": entry, "action": action, "values": {k: v for k, v in values.items() if k != "content"},
            "identity": list(prepared.target_identity) if prepared.target_identity is not None else None,
        }
        return render_management(action, prepared=prepared, review=entry, values=values)

    @app.post("/manage/apply")
    def apply_management():
        if not app.config["ADMIN_LIVE"] or request.remote_addr not in ("127.0.0.1", "::1"):
            abort(403)
        review = session.get("system_preview")
        if (not valid_csrf() or not review or request.form.get("confirm") != "yes"
                or request.form.get("entry", type=int) != review["entry"]):
            abort(400)
        action, values, entry = review["action"], review["values"], review["entry"]
        if action == "file-edit":
            if "content" not in request.form:
                abort(400)
            values = dict(values, content=request.form["content"])
        if action == "user-password":
            secret = request.form.get("password", "")
            problem = ("두 비밀번호가 다릅니다." if secret != request.form.get("password_confirm", "")
                       else lac_admin.password_problem(values["user"], secret))
            if problem:
                try:
                    prepared = management.plan(action, values)
                except (ValueError, OSError, ReadError) as exc:
                    return render_management(action, str(exc), 400, values=values)
                return render_management(action, problem, 400, prepared=prepared, review=entry, values=values)
            values = dict(values, password=secret)
        if action in ("keep", "restore") and review["identity"][-1] == "firewall" and not app.config["FIREWALL_LIVE"]:
            abort(403)
        database = app.config["AUDIT_DB"]
        try:
            prepared = management.plan(action, values)
            expected_identity = tuple(review["identity"]) if review["identity"] is not None else None
            saved = audit.lookup(database, entry)
            if not saved or saved[2] != prepared.command or expected_identity != prepared.target_identity:
                return render_management(action, "대상 상태가 바뀌었습니다. 미리보기를 다시 생성하세요.", 409,
                                         values=values)
            attempt = audit.begin_apply(database, entry)
        except (ValueError, OSError, ReadError) as exc:
            return render_management(action, str(exc), 400, values=values)
        except sqlite3.Error:
            return render_management(action, "감사 기록을 시작할 수 없습니다.", 503)
        if attempt is None:
            return render_management(action, "이미 처리한 요청입니다.", 409, values=values)
        _, audit_id = attempt
        start = monotonic()
        started_at = int(wall_clock())
        trail = activity.events.get()
        first_event = len(trail)
        try:
            outcome = management.execute(prepared, values)
        except (OSError, ValueError, ReadError) as exc:
            outcome = f"실패 · {exc}"
        verification = None
        if (action in management.FILE_MUTATIONS or action == "process-term" or action in controls.ACTIONS or action in controls.GUARDED) and not outcome.startswith("실패"):
            verification = {"output": outcome, "returncode": None,
                            "verified": outcome.startswith("실제 변경 완료")}
        if action in management.ADMIN_FIELDS and outcome.startswith("명령 실행 완료"):
            outcome, verification = management.verify_admin(prepared)
        if action == "permissions" and outcome.startswith("실제 변경 완료"):
            try:
                result = run_result(*prepared.verify)
                verified = result.output.split(maxsplit=1)[0] == format(int(values["mode"], 8), "o")
                verification = {"output": result.output[:1024], "returncode": result.returncode, "verified": verified}
            except (ReadError, IndexError) as exc:
                verification = {"output": str(exc), "returncode": getattr(exc, "returncode", None), "verified": False}
            if not verification["verified"]:
                outcome = "결과 미확인 · 권한 변경 후 stat 조회 결과를 확인하세요."
        details = {"events": trail[first_event:], "verification": verification,
                   "ms": round((monotonic() - start) * 1000), "action": action, "started_at": started_at}
        try:
            audit.finish_apply(database, audit_id, outcome, details)
        except (OSError, sqlite3.Error):
            return render_management(action, "감사 기록을 갱신할 수 없습니다. 현재 설정을 확인하세요.", 503)
        session["system_result"] = {
            "entry": audit_id, "command": prepared.command, "verify": prepared.verification,
            "outcome": outcome, "events": activity.events.get(), "values": review["values"],
        }
        return redirect(url_for("manage", operation=action, result=audit_id), code=303)

    @app.post("/firewall")
    def simulate():
        if not valid_csrf():
            return render_firewall("페이지를 다시 열고 미리보기를 요청하세요.", 400)
        try:
            source = request.form.get("source", "").strip()
            scope = request.form.get("scope", "host" if "source" in request.form else "all")
            if scope not in ("host", "all") or (scope == "all" and source):
                raise ValueError("출발지 IP를 지정하거나, 주소를 비우고 모든 출발지를 선택하세요.")
            rule = audit.preview(request.form.get("protocol", ""), request.form.get("port", ""),
                                 request.form.get("action", ""), source if scope == "host" else None)
            entry_id = audit.record(app.config["AUDIT_DB"], rule)
        except ValueError as exc:
            return render_firewall(str(exc), 400)
        except (OSError, sqlite3.Error):
            return render_firewall("감사 기록을 저장할 수 없습니다.", 503)
        session["firewall_preview"] = entry_id
        return redirect(url_for("page", module="firewall", entry=entry_id), code=303)

    @app.post("/firewall/apply")
    def apply_firewall():
        if not app.config["FIREWALL_LIVE"] or request.remote_addr not in ("127.0.0.1", "::1"):
            abort(403)
        entry = request.form.get("preview_id", type=int)
        if not valid_csrf() or entry is None or entry != session.get("firewall_preview"):
            return render_firewall("이 브라우저에서 미리보기를 다시 생성하세요.", 400)
        if request.form.get("confirm") != "yes":
            return render_firewall("실제 규칙 추가에 동의한 뒤 요청하세요.", 400)
        database = app.config["AUDIT_DB"]
        try:
            attempt = audit.begin_apply(database, entry)
        except ValueError as exc:
            return render_firewall(str(exc), 400)
        except (OSError, sqlite3.Error):
            return render_firewall("감사 기록을 시작할 수 없습니다.", 503)
        if attempt is None:
            return render_firewall("이 미리보기의 실제 적용을 이미 요청했습니다.", 409)
        rule, audit_id = attempt
        try:
            outcome = firewall.apply(rule)
        except ValueError as exc:
            outcome = f"실패 · {exc}"
        try:
            audit.finish_apply(database, audit_id, outcome)
        except (OSError, sqlite3.Error):
            return render_firewall("요청 결과를 저장할 수 없습니다. 터미널에서 UFW 상태를 확인하세요.", 503)
        session["firewall_cli"] = {"entry": audit_id, "events": activity.events.get()}
        return redirect(url_for("page", module="firewall", entry=audit_id), code=303)

    return app


def main():
    require_unprivileged()
    create_app().run(host="127.0.0.1", port=port(), debug=False)


if __name__ == "__main__":
    main()
