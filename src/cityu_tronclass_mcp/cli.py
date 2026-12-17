"""Command-line interface for CityU-Tronclass-MCP."""

from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .auth import KeycloakCasAuth
from .browser_login import login_via_browser
from .calendar_public import fetch_calendar_index, read_calendar_pdf
from .clients import SUPPORTED_CLIENTS, connect_client
from .errors import AppError
from .http_client import TronClassHttpClient
from .ics_export import build_sessions_ics, build_todos_ics, write_ics_file
from .materials import download_and_read_upload, list_course_files
from .probe import run_probe
from .server import build_server
from .setup_web import run_setup_server
from .tronclass import TronClassClient
from .urp_services import UrpServicesClient
from .urp_timetable import TimetableSession, UrpTimetableClient
from .vault import SessionVault


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(OSError):
                reconfigure(encoding="utf-8", errors="replace")


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cityu-tronclass-mcp",
        description="CityU Macau TronClass & Academic Calendar MCP Server",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    serve_p = sub.add_parser("serve", help="Run the MCP server")
    serve_p.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8765)

    setup_p = sub.add_parser("setup", help="Open local private setup page in browser")
    setup_p.add_argument("--port", type=int, default=0)
    setup_p.add_argument("--no-browser", action="store_true")

    login_p = sub.add_parser("login", help="Log in via Keycloak CAS or browser Cookie import")
    login_p.add_argument("--username", default="", help="Student ID / username")
    login_p.add_argument("--cookie-stdin", action="store_true", help="Read Cookie header from stdin")

    lb_p = sub.add_parser("login-browser", help="Launch local Edge/Chrome for Microsoft SSO + Authenticator login")
    lb_p.add_argument("--timeout", type=int, default=180, help="Timeout in seconds (default 180)")
    lb_p.add_argument("--browser-path", default="", help="Custom Edge/Chrome executable path")
    lb_p.add_argument("--no-urp", action="store_true", help="Skip URP SSO cookie warm-up")

    sub.add_parser("logout", help="Clear encrypted local session")

    status_p = sub.add_parser("status", help="Show local authentication status")
    status_p.add_argument("--verify", action="store_true", help="Verify saved session against TronClass")

    sub.add_parser("apps", help="List CityU TronClass Application Center entries")

    probe_p = sub.add_parser("probe", help="Run read-only sanitized endpoint probe")
    probe_p.add_argument("--out", default="probe-report-sanitized.json", help="Output JSON file path")

    cal_p = sub.add_parser("calendar", help="Inspect public CityU Macau academic calendars")
    cal_sub = cal_p.add_subparsers(dest="calendar_cmd", required=True)
    cal_sub.add_parser("list", help="List available official academic calendar PDFs")
    cal_read = cal_sub.add_parser("read", help="Download and extract text from a calendar PDF")
    cal_read.add_argument("--year", default="", help="Academic year, e.g. 2026-2027")
    cal_read.add_argument("--track", choices=["regular", "evening_4_term"], default="regular")
    cal_read.add_argument("--max-pages", type=int, default=6)

    todos_p = sub.add_parser("export-todos-ics", help="Export TronClass todos to an .ics file")
    todos_p.add_argument("--out", default="cityu-todos.ics", help="Output .ics path")
    todos_p.add_argument("--reminder", type=int, default=60, help="Reminder minutes before deadline")

    tt_p = sub.add_parser("timetable", help="Fetch official URP weekly/semester timetable JSON")
    tt_p.add_argument("--year", default="", help="Academic year start, e.g. 2026")
    tt_p.add_argument("--semester", default="", help="Semester: 1 / 10:10 or 2 / 10:20")
    tt_p.add_argument("--week", type=int, default=0, help="Specific week number (0 = all weeks)")
    tt_p.add_argument("--merge-gap", type=int, default=0, help="Merge adjacent slots within N minutes")

    ett_p = sub.add_parser("export-timetable-ics", help="Export official URP semester timetable to .ics")
    ett_p.add_argument("--year", default="", help="Academic year start, e.g. 2026")
    ett_p.add_argument("--semester", default="", help="Semester: 1 / 10:10 or 2 / 10:20")
    ett_p.add_argument("--merge-gap", type=int, default=15, help="Merge adjacent slots within N minutes (default 15)")
    ett_p.add_argument("--reminder", type=int, default=15, help="Reminder minutes before class (default 15)")
    ett_p.add_argument("--out", default="cityu-timetable.ics", help="Output .ics path")

    files_p = sub.add_parser("files", help="List downloadable files in a TronClass course")
    files_p.add_argument("course_id", type=int, help="TronClass course ID")

    rf_p = sub.add_parser("read-file", help="Download and extract text from a TronClass upload")
    rf_p.add_argument("upload_id", type=int, help="TronClass upload ID")
    rf_p.add_argument("--name", default="", help="Optional filename hint with extension")
    rf_p.add_argument("--offset", type=int, default=0, help="Character offset")
    rf_p.add_argument("--max-chars", type=int, default=6000, help="Max characters to return")

    sub.add_parser("grades", help="Fetch URP academic records & GPA")
    sub.add_parser("course-list", help="Fetch URP enrolled course selection list")

    tut_p = sub.add_parser("tutoring", help="Search URP teacher office hours")
    tut_p.add_argument("--keyword", default="", help="Teacher name or ID keyword")
    tut_p.add_argument("--all", action="store_true", help="Search all teachers instead of only enrolled teachers")
    tut_p.add_argument("--dept", default="", help="Department ID filter")
    tut_p.add_argument("--monday", default="", help="Week Monday date (DD/MM/YYYY)")
    tut_p.add_argument("--friday", default="", help="Week Friday date (DD/MM/YYYY)")

    sub.add_parser("study-map", help="Fetch URP personal study map status")

    tui_p = sub.add_parser("tuition", help="Read-only query of URP tuition bills")
    tui_p.add_argument("--year", default="", help="Academic year, e.g. 2026")
    tui_p.add_argument("--semester", default="", help="Semester: 1 or 2")

    conn_p = sub.add_parser("connect", help="Generate or apply MCP client configuration")
    conn_p.add_argument("client", choices=list(SUPPORTED_CLIENTS))
    conn_p.add_argument("--apply", action="store_true", help="Write configuration to client config file")
    conn_p.add_argument("--uvx", action="store_true", help="Use `uvx cityu-tronclass-mcp serve`")

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)

    vault = SessionVault()
    auth = KeycloakCasAuth()

    try:
        if args.command == "serve":
            server = build_server(vault=vault)
            if args.transport == "streamable-http":
                server.run(transport="streamable-http", host=args.host, port=args.port)
            else:
                server.run(transport="stdio")
            return 0

        if args.command == "setup":
            run_setup_server(
                vault=vault,
                auth=auth,
                port=args.port,
                open_browser=not args.no_browser,
            )
            return 0

        if args.command == "login":
            if args.cookie_stdin:
                cookie_header = sys.stdin.read()
                record = auth.import_cookie_header(cookie_header, verify=True)
            else:
                username = args.username.strip() or input("學號 / 帳號：").strip()
                password = getpass.getpass("密碼（僅用於本次驗證，不會儲存）：")
                record = auth.login_with_password(username, password)
            vault.save(record)
            _print_json({"ok": True, "status": vault.status()})
            return 0

        if args.command == "login-browser":
            record = login_via_browser(
                timeout_seconds=args.timeout,
                browser_path=args.browser_path,
                include_urp_sso=not args.no_urp,
            )
            vault.save(record)
            _print_json({"ok": True, "status": vault.status()})
            return 0

        if args.command == "logout":
            cleared = vault.clear()
            _print_json({"ok": True, "cleared": cleared, "status": vault.status()})
            return 0

        if args.command == "status":
            status = vault.status()
            if args.verify and status.get("logged_in"):
                tc = TronClassClient(TronClassHttpClient(vault))
                semesters = tc.list_semesters()
                status["verified_online"] = True
                status["semester_count"] = semesters["count"]
            _print_json({"ok": True, **status})
            return 0

        if args.command == "apps":
            tc = TronClassClient(TronClassHttpClient(vault))
            _print_json(tc.list_campus_apps())
            return 0

        if args.command == "probe":
            report = run_probe(TronClassHttpClient(vault))
            out_path = Path(args.out).expanduser().resolve()
            out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"已輸出脫敏探針報告：{out_path}")
            return 0

        if args.command == "calendar":
            if args.calendar_cmd == "list":
                _print_json(fetch_calendar_index())
                return 0
            if args.calendar_cmd == "read":
                _print_json(
                    read_calendar_pdf(
                        academic_year=args.year,
                        track=args.track,
                        max_pages=args.max_pages,
                    )
                )
                return 0

        if args.command == "export-todos-ics":
            tc = TronClassClient(TronClassHttpClient(vault))
            todos_resp = tc.list_todos()
            ics_text, summary = build_todos_ics(
                todos_resp["todos"],
                reminder_minutes=args.reminder,
            )
            saved = write_ics_file(ics_text, Path(args.out))
            _print_json({"ok": True, "output_path": str(saved), "summary": summary})
            return 0

        if args.command == "timetable":
            urp = UrpTimetableClient(vault)
            _print_json(
                urp.fetch_semester_timetable(
                    academic_year=args.year,
                    semester=args.semester,
                    week_number=args.week,
                    merge_gap_minutes=args.merge_gap,
                )
            )
            return 0

        if args.command == "export-timetable-ics":
            urp = UrpTimetableClient(vault)
            res = urp.fetch_semester_timetable(
                academic_year=args.year,
                semester=args.semester,
                week_number=0,
                merge_gap_minutes=args.merge_gap,
            )
            sessions = [TimetableSession.model_validate(item) for item in res["sessions"]]
            cal_name = f"CityU Macau {res['academic_year']} {res['semester_label']}課表"
            ics_text, summary = build_sessions_ics(
                sessions,
                reminder_minutes=args.reminder,
                calendar_name=cal_name,
            )
            saved = write_ics_file(ics_text, Path(args.out))
            _print_json(
                {
                    "ok": True,
                    "output_path": str(saved),
                    "academic_year": res["academic_year"],
                    "semester_label": res["semester_label"],
                    "courses_summary": res["courses_summary"],
                    "summary": summary,
                }
            )
            return 0

        if args.command == "files":
            tc = TronClassClient(TronClassHttpClient(vault))
            _print_json(list_course_files(tc, args.course_id))
            return 0

        if args.command == "read-file":
            _print_json(
                download_and_read_upload(
                    vault,
                    args.upload_id,
                    filename=args.name,
                    offset=args.offset,
                    max_chars=args.max_chars,
                )
            )
            return 0

        if args.command == "grades":
            _print_json(UrpServicesClient(vault).get_academic_records())
            return 0

        if args.command == "course-list":
            _print_json(UrpServicesClient(vault).get_course_selection_list())
            return 0

        if args.command == "tutoring":
            _print_json(
                UrpServicesClient(vault).search_teacher_tutoring(
                    keyword=args.keyword,
                    scope="all_teachers" if args.all else "my_teachers",
                    department_id=args.dept,
                    monday_date=args.monday,
                    friday_date=args.friday,
                )
            )
            return 0

        if args.command == "study-map":
            _print_json(UrpServicesClient(vault).get_study_map())
            return 0

        if args.command == "tuition":
            _print_json(
                UrpServicesClient(vault).get_tuition_bills(
                    academic_year=args.year,
                    semester=args.semester,
                )
            )
            return 0

        if args.command == "connect":
            res = connect_client(args.client, apply=args.apply, use_uvx=args.uvx)
            _print_json(res)
            return 0

    except AppError as exc:
        _print_json(exc.to_result())
        return 1

    return 0
