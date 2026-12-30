"""Command-line interface for CityU-Tronclass-MCP."""

from __future__ import annotations

import argparse
import contextlib
import getpass
import ipaddress
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import __version__
from .auth import KeycloakCasAuth
from .browser_login import is_ephemeral_env, login_via_browser, maybe_warn_profile_risk
from .calendar_public import fetch_calendar_index, read_calendar_pdf
from .clients import SUPPORTED_CLIENTS, connect_client, read_bundled_skill_markdown
from .config import TRONCLASS_HOST, URP_HOST, resolve_paths
from .diagnostics import check_latest_release, run_doctor
from .download_links import validate_public_base_url
from .errors import AppError
from .http_client import TronClassHttpClient
from .http_server import HTTP_TOKEN_ENV, build_authenticated_http_app, is_loopback_host
from .ics_export import build_sessions_ics, write_ics_file
from .library_public import (
    get_library_hours,
    list_library_announcements,
    read_library_announcement,
    search_library_catalog,
)
from .materials import clear_all_caches, download_and_read_upload, list_course_files
from .probe import run_probe
from .registry_public import (
    get_registry_notice_detail,
    list_registry_forms,
    list_registry_notices,
)
from .server import build_server, resolve_disabled_tools
from .setup_web import run_setup_server
from .tronclass import TronClassClient
from .urp_services import UrpServicesClient
from .urp_timetable import TimetableSession, UrpTimetableClient
from .vault import (
    SessionVault,
    export_portable_session,
    import_portable_session,
    save_login,
    session_identity_digest,
)


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(OSError):
                reconfigure(encoding="utf-8", errors="replace")


def _print_json(data: Any, *, file: Any = None) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False), file=file or sys.stdout)


def _prompt_stderr(prompt: str) -> str:
    print(prompt, end="", file=sys.stderr, flush=True)
    return input()


def _prompt_secret(prompt: str) -> str | None:
    try:
        return getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt):
        print("已取消。", file=sys.stderr)
        return None


def _write_private_text_atomic(path: Path, text: str) -> None:
    """Write sensitive CLI output atomically with owner-only 0o600 permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".tmp-", suffix=".part", dir=str(path.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            if hasattr(os, "fchmod"):
                with contextlib.suppress(OSError):
                    os.fchmod(fh.fileno(), 0o600)
            fh.write(text.encode("utf-8"))
            fh.flush()
            with contextlib.suppress(OSError):
                os.fsync(fh.fileno())
        with contextlib.suppress(OSError):
            os.chmod(temp_path, 0o600)
        os.replace(temp_path, path)
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
    except BaseException:
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)
        raise


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cityu-tronclass-mcp",
        description="CityU Macau TronClass & Academic Calendar MCP Server (defaults to stdio serve)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=False)

    serve_p = sub.add_parser("serve", help="Run the MCP server (default when no subcommand is given)")
    serve_p.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8765)
    serve_p.add_argument(
        "--allow-remote",
        action="store_true",
        help=(
            "Allow non-loopback HTTP bind (requires a high-entropy "
            f"{HTTP_TOKEN_ENV}, plus TLS, --trust-proxy, or explicit --insecure-http)"
        ),
    )
    serve_p.add_argument(
        "--no-auth",
        action="store_true",
        help="Disable Bearer token authentication on loopback Streamable HTTP (not recommended)",
    )
    serve_p.add_argument("--ssl-certfile", default="", help="TLS certificate path for Streamable HTTP")
    serve_p.add_argument("--ssl-keyfile", default="", help="TLS private key path for Streamable HTTP")
    serve_p.add_argument(
        "--trust-proxy",
        action="store_true",
        help="Allow non-loopback HTTP when an external HTTPS reverse proxy terminates TLS",
    )
    serve_p.add_argument(
        "--insecure-http",
        action="store_true",
        help="Explicitly allow plaintext non-loopback HTTP (dangerous)",
    )
    serve_p.add_argument(
        "--public-url",
        default="",
        help="Public base URL used by the agent to download course files (for example https://mcp.example.com)",
    )
    serve_p.add_argument(
        "--allowed-hosts",
        default="",
        help="Comma-separated Host header allowlist for non-loopback HTTP mode (e.g. mcp.example.com)",
    )
    serve_p.add_argument(
        "--profile",
        choices=["full", "minimal"],
        default="full",
        help="Tool profile: `minimal` hides high-sensitivity tools such as grades and tuition",
    )

    setup_p = sub.add_parser("setup", help="Open local private setup page in browser")
    setup_p.add_argument("--port", type=int, default=0)
    setup_p.add_argument("--no-browser", action="store_true")

    login_p = sub.add_parser("login", help="Import browser Cookie or legacy Keycloak CAS password login")
    login_p.add_argument("--username", default="", help="Student ID / username (legacy Keycloak only)")
    login_p.add_argument("--cookie-stdin", action="store_true", help="Read Cookie header from stdin")
    login_p.add_argument(
        "--legacy-password",
        action="store_true",
        help="Acknowledge legacy Keycloak password login (CityU students should prefer `login-browser`)",
    )

    lb_p = sub.add_parser("login-browser", help="Launch local Edge/Chrome for long-lived Microsoft SSO + Authenticator login")
    lb_p.add_argument("--timeout", type=int, default=120, help="Timeout in seconds (default 120)")
    lb_p.add_argument("--browser-path", default="", help="Custom Edge/Chrome executable path")
    lb_p.add_argument("--no-urp", action="store_true", help="Skip URP SSO cookie warm-up")
    lb_p.add_argument(
        "--ephemeral",
        action="store_true",
        help="Use a temporary browser profile instead of remembering Microsoft SSO",
    )

    logout_p = sub.add_parser("logout", help="Clear encrypted local session, encryption keys, and material cache")
    logout_p.add_argument("--keep-cache", action="store_true", help="Keep downloaded materials cache")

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
    cal_read.add_argument("--refresh", action="store_true", help="Bypass local PDF cache")

    todos_p = sub.add_parser("export-todos-ics", help="Export TronClass todos to an .ics file")
    tasks_p = sub.add_parser("tasks", help="Preview filtered tasks and deadline calendar counts")
    for parser_, mode in ((todos_p, "todos"), (tasks_p, "courses")):
        parser_.add_argument("--mode", choices=("todos", "courses", "details"), default=mode)
        parser_.add_argument("--course-id", dest="course_ids", type=int, action="append")
        parser_.add_argument("--start-date", default="")
        parser_.add_argument("--end-date", default="")
        parser_.add_argument("--type", choices=("all", "assignment", "exam", "other"), default="all")
        parser_.add_argument(
            "--status", default="all",
            choices=("all", "pending", "actionable", "submitted", "completed", "unknown"),
        )
        parser_.add_argument("--include-overdue", action="store_true")
        parser_.add_argument("--exclude-undated", action="store_true")
    todos_p.add_argument("--selection-id", default="", help="Stop if the preview selection has changed")
    todos_p.add_argument("--extra-reminder", type=int, action="append")
    todos_p.add_argument("--out", default="cityu-todos.ics", help="Output .ics path")
    todos_p.add_argument("--reminder", type=int, default=60, help="Reminder minutes before deadline")
    todos_p.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite output .ics file if it already exists",
    )

    tt_p = sub.add_parser("timetable", help="Fetch official URP weekly/semester timetable JSON")
    tt_p.add_argument("--year", default="", help="Academic year start, e.g. 2026")
    tt_p.add_argument("--semester", default="", help="Semester: 1 / 10:10 or 2 / 10:20")
    tt_p.add_argument("--week", type=int, default=0, help="Specific week number (0 = obey --scope)")
    tt_p.add_argument("--scope", choices=["week", "semester"], default="semester")
    tt_p.add_argument("--merge-gap", type=int, default=0, help="Merge adjacent slots within N minutes")

    ett_p = sub.add_parser("export-timetable-ics", help="Export official URP semester timetable to .ics")
    ett_p.add_argument("--year", default="", help="Academic year start, e.g. 2026")
    ett_p.add_argument("--semester", default="", help="Semester: 1 / 10:10 or 2 / 10:20")
    ett_p.add_argument("--merge-gap", type=int, default=15, help="Merge adjacent slots within N minutes (default 15)")
    ett_p.add_argument("--reminder", type=int, default=15, help="Reminder minutes before class (default 15)")
    ett_p.add_argument("--out", default="cityu-timetable.ics", help="Output .ics path")
    ett_p.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite output .ics file if it already exists",
    )

    files_p = sub.add_parser("files", help="List downloadable files in a TronClass course")
    files_p.add_argument("course_id", type=int, help="TronClass course ID")

    rf_p = sub.add_parser("read-file", help="Download and extract text from a TronClass upload")
    rf_p.add_argument("upload_id", type=int, help="TronClass upload ID")
    rf_p.add_argument("--course-id", type=int, required=True, help="Owning course ID (required for allow_download enforcement)")
    rf_p.add_argument("--name", default="", help="Optional filename hint with extension")
    rf_p.add_argument("--offset", type=int, default=0, help="Character offset")
    rf_p.add_argument("--max-chars", type=int, default=6000, help="Max characters to return")
    rf_p.add_argument("--refresh", action="store_true", help="Bypass local file cache")

    sub.add_parser("grades", help="Fetch URP academic records & GPA")
    sub.add_parser("course-list", help="Fetch URP enrolled course selection list")

    attendance_p = sub.add_parser("attendance", help="Fetch native TronClass attendance rate and session records")
    attendance_p.add_argument("course_id", type=int, help="TronClass course ID")
    attendance_p.add_argument("--no-records", action="store_true", help="Omit per-session attendance records")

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

    rooms_p = sub.add_parser("rooms", help="Query or book URP seminar rooms")
    rooms_sub = rooms_p.add_subparsers(dest="rooms_cmd", required=True)
    rooms_avail = rooms_sub.add_parser("availability", help="List available rooms and free time slots")
    rooms_avail.add_argument("campus", help="taipa (氹仔) or golden_dragon (金龍)")
    rooms_avail.add_argument("--date", required=True, help="Date in YYYY-MM-DD")
    rooms_avail.add_argument("--start", default="", help="Optional start time HH:MM")
    rooms_avail.add_argument("--end", default="", help="Optional end time HH:MM")
    rooms_book = rooms_sub.add_parser("book", help="Submit a seminar room booking request to URP")
    rooms_book.add_argument("campus", help="taipa (氹仔) or golden_dragon (金龍)")
    rooms_book.add_argument("--date", required=True, help="Date in YYYY-MM-DD")
    rooms_book.add_argument("--start", required=True, help="Start time HH:MM")
    rooms_book.add_argument("--end", required=True, help="End time HH:MM")
    rooms_book.add_argument("--room", required=True, help="Room ID, e.g. HLG101 or GDCF2026")
    rooms_book.add_argument("--purpose", default="自習", help="自習 / 會議 / 其他")
    rooms_book.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Confirm booking submission without interactive preview (required in non-interactive shells)",
    )

    conn_p = sub.add_parser(
        "connect",
        help=(
            "Generate or apply MCP client configuration "
            "(`--apply` supports claude-desktop, claude-code, cursor, codex)"
        ),
    )
    conn_p.add_argument("client", choices=list(SUPPORTED_CLIENTS))
    conn_p.add_argument(
        "--apply",
        action="store_true",
        help="Write config file (supported for claude-desktop, claude-code, cursor, codex)",
    )

    lib_p = sub.add_parser("library", help="Query public CityU Macau Library catalog, hours, and notices")
    lib_sub = lib_p.add_subparsers(dest="library_cmd", required=True)
    lib_search = lib_sub.add_parser("search", help="Search Primo VE library catalog")
    lib_search.add_argument("query", help="Search keywords")
    lib_search.add_argument(
        "--scope",
        choices=["all", "books", "journals", "multimedia", "articles"],
        default="all",
    )
    lib_search.add_argument("--limit", type=int, default=10)
    lib_search.add_argument("--offset", type=int, default=0)
    lib_sub.add_parser("hours", help="Show library opening hours across campuses")
    lib_notices = lib_sub.add_parser("notices", help="List recent library announcements")
    lib_notices.add_argument("--limit", type=int, default=10)
    lib_notice = lib_sub.add_parser("notice", help="Read a specific library announcement")
    lib_notice.add_argument("announcement_id", type=int)

    reg_p = sub.add_parser("registry", help="Query public CityU Macau Registry notices and forms")
    reg_sub = reg_p.add_subparsers(dest="registry_cmd", required=True)
    reg_notices = reg_sub.add_parser("notices", help="List official Registry notices")
    reg_notices.add_argument("--keyword", default="")
    reg_notices.add_argument("--lang", choices=["zh", "en", "all"], default="zh")
    reg_notices.add_argument("--page", type=int, default=1)
    reg_notices.add_argument("--page-size", type=int, default=10)
    reg_notice = reg_sub.add_parser("notice", help="Read a specific Registry notice")
    reg_notice.add_argument("post_id", type=int)
    reg_forms = reg_sub.add_parser("forms", help="List downloadable official Registry forms")
    reg_forms.add_argument("--keyword", default="")

    sub.add_parser("doctor", help="Inspect local environment, browser discovery, TLS, and client configs")
    sub.add_parser("check-update", help="Check GitHub Releases for a newer version")

    cache_p = sub.add_parser("cache", help="Manage local materials and public calendar caches")
    cache_sub = cache_p.add_subparsers(dest="cache_cmd", required=True)
    cache_sub.add_parser("clear", help="Remove all locally cached course files and calendar PDFs")

    exp_s = sub.add_parser("export-session", help="Export encrypted session bundle for headless/Docker import")
    exp_s.add_argument("--out", default="-", help="Output bundle file path or `-` for stdout")

    imp_s = sub.add_parser("import-session", help="Import an encrypted portable session bundle")
    imp_s.add_argument("--in", dest="in_path", default="-", help="Input bundle file path or `-` for stdin")

    skill_p = sub.add_parser("skill", help="Export bundled Agent SKILL.md guide")
    skill_sub = skill_p.add_subparsers(dest="skill_cmd", required=True)
    skill_exp = skill_sub.add_parser("export", help="Print or write bundled SKILL.md")
    skill_exp.add_argument("--out", default="-", help="Output SKILL.md file path or `-` for stdout")

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)
    command = args.command or "serve"

    try:
        if command == "serve":
            vault = SessionVault()
            transport = getattr(args, "transport", "stdio")
            explicit_public_url = str(getattr(args, "public_url", "") or "").strip()
            if transport == "streamable-http" and not explicit_public_url:
                explicit_public_url = os.environ.get("CITYU_TRONCLASS_MCP_PUBLIC_URL", "").strip()
            validated_public_url = ""
            download_base_url = ""
            allow_local_download_server = True
            if transport == "streamable-http":
                if not 1 <= int(args.port) <= 65535:
                    raise AppError(
                        "invalid_port",
                        "Streamable HTTP --port 必須介於 1 到 65535。",
                        hint="請傳入有效埠號，例如 `--port 8765`。",
                    )
                allow_local_download_server = False
                ssl_configured = bool(args.ssl_certfile.strip() and args.ssl_keyfile.strip())
                if "%" in args.host:
                    raise AppError(
                        "invalid_host",
                        f"不支援帶 scope ID 的位址：{args.host}",
                        hint="請使用不帶 %scope 的 IPv4、IPv6 或 localhost 位址。",
                    )
                loopback_bind = is_loopback_host(args.host)
                if explicit_public_url:
                    try:
                        validated_public_url = validate_public_base_url(
                            explicit_public_url,
                            allow_insecure_http=args.insecure_http,
                        )
                    except AppError as exc:
                        print(
                            f"[cityu-tronclass-mcp] 提示：已拒絕 --public-url（{exc.code}），"
                            "不會將其加入 HTTP Host/Origin 白名單，且停用 Agent 一次性下載連結。",
                            file=sys.stderr,
                        )
                        validated_public_url = ""
                    else:
                        download_base_url = validated_public_url
                elif loopback_bind:
                    url_scheme = "https" if ssl_configured else "http"
                    raw_host = args.host.strip().strip("[]").strip() or "127.0.0.1"
                    try:
                        parsed_ip = ipaddress.ip_address(raw_host)
                        url_host = (
                            f"[{parsed_ip.compressed}]"
                            if isinstance(parsed_ip, ipaddress.IPv6Address)
                            else str(parsed_ip)
                        )
                    except ValueError:
                        url_host = raw_host
                    download_base_url = f"{url_scheme}://{url_host}:{args.port}"
                else:
                    print(
                        "[cityu-tronclass-mcp] 提示：非本機位址未設定 HTTPS --public-url 或 "
                        "CITYU_TRONCLASS_MCP_PUBLIC_URL，已停用 Agent 一次性下載連結。",
                        file=sys.stderr,
                    )
            server = build_server(
                vault=vault,
                download_base_url=download_base_url,
                allow_local_download_server=allow_local_download_server,
                allow_insecure_http=args.insecure_http if transport == "streamable-http" else False,
                profile=getattr(args, "profile", "full"),
            )
            if transport == "streamable-http":
                ssl_cert = args.ssl_certfile.strip()
                ssl_key = args.ssl_keyfile.strip()
                if bool(ssl_cert) != bool(ssl_key):
                    raise AppError(
                        "invalid_ssl_config",
                        "必須同時提供 `--ssl-certfile` 與 `--ssl-keyfile`。",
                    )
                import uvicorn

                app = build_authenticated_http_app(
                    server,
                    host=args.host,
                    allow_remote=args.allow_remote,
                    no_auth=args.no_auth,
                    has_tls=bool(ssl_cert and ssl_key),
                    trust_proxy=args.trust_proxy,
                    allow_insecure_http=args.insecure_http,
                    public_url=validated_public_url,
                    allowed_hosts=[
                        item.strip()
                        for item in args.allowed_hosts.split(",")
                        if item.strip()
                    ],
                )
                uvicorn_kwargs: dict[str, Any] = {
                    "host": args.host.strip().strip("[]").strip(),
                    "port": args.port,
                    "log_level": "warning",
                    "access_log": False,
                    "proxy_headers": False,
                    "limit_concurrency": 64,
                }
                if ssl_cert and ssl_key:
                    uvicorn_kwargs["ssl_certfile"] = ssl_cert
                    uvicorn_kwargs["ssl_keyfile"] = ssl_key
                uvicorn.run(app, **uvicorn_kwargs)
            else:
                server.run(transport="stdio")
            return 0

        if command == "setup":
            if not 0 <= int(args.port) <= 65535:
                raise AppError(
                    "invalid_port",
                    "Setup --port 必須介於 0 到 65535。",
                    hint="請傳入有效埠號，例如 `--port 0` 或 `--port 8765`。",
                )
            vault = SessionVault()
            auth = KeycloakCasAuth()
            run_setup_server(
                vault=vault,
                auth=auth,
                port=args.port,
                open_browser=not args.no_browser,
            )
            return 0

        if command == "login":
            vault = SessionVault()
            login_epoch = vault.logout_epoch()
            auth = KeycloakCasAuth()
            if args.cookie_stdin:
                try:
                    cookie_header = sys.stdin.read()
                except UnicodeError as exc:
                    raise AppError(
                        "login_stdin_io_failed",
                        "標準輸入的 Cookie 不是有效的 UTF-8 文字。",
                        hint="請確認 Cookie 輸入為 UTF-8 編碼的文字。",
                    ) from exc
                except OSError as exc:
                    raise AppError(
                        "login_stdin_io_failed",
                        "無法從標準輸入讀取 Cookie。",
                        hint="請確認標準輸入可用後重試。",
                    ) from exc
                record = auth.import_cookie_header(cookie_header, verify=True)
            else:
                if not args.legacy_password:
                    print(
                        "提示：澳門城市大學目前已全面使用「微軟 SSO + Authenticator」。"
                        "建議改用 `cityu-tronclass-mcp login-browser`。",
                        file=sys.stderr,
                    )
                    try:
                        confirm = _prompt_stderr("仍要嘗試舊版 Keycloak 帳號密碼登入嗎？[y/N]：").strip().lower()
                    except (EOFError, KeyboardInterrupt):
                        print("已取消。", file=sys.stderr)
                        return 1
                    if confirm not in {"y", "yes"}:
                        print(
                            "已取消；請改執行 `cityu-tronclass-mcp login-browser`。",
                            file=sys.stderr,
                        )
                        return 1
                if args.username.strip():
                    username = args.username.strip()
                else:
                    try:
                        username = _prompt_stderr("學號 / 帳號：").strip()
                    except (EOFError, KeyboardInterrupt):
                        print("已取消。", file=sys.stderr)
                        return 1
                password = _prompt_secret("密碼（僅用於本次驗證，不會儲存）：")
                if password is None:
                    return 1
                record = auth.login_with_password(username, password)
            save_login(vault, record, expected_logout_epoch=login_epoch)
            _print_json({"ok": True, "status": vault.status(include_local_path=True)})
            return 0

        if command == "login-browser":
            vault = SessionVault()
            login_epoch = vault.logout_epoch()
            ephemeral = bool(args.ephemeral) or is_ephemeral_env()
            maybe_warn_profile_risk(ephemeral=ephemeral)
            record = login_via_browser(
                timeout_seconds=args.timeout,
                browser_path=args.browser_path,
                include_urp_sso=not args.no_urp,
                ephemeral=ephemeral,
            )
            save_login(vault, record, expected_logout_epoch=login_epoch)
            _print_json({"ok": True, "status": vault.status(include_local_path=True)})
            return 0

        if command == "logout":
            vault = SessionVault()
            cleared = vault.clear(clear_cache=not args.keep_cache)
            _print_json(
                {
                    "ok": True,
                    "cleared": cleared,
                    "cache_cleared": not args.keep_cache,
                    "status": vault.status(include_local_path=True),
                }
            )
            return 0

        if command == "status":
            vault = SessionVault()
            status = vault.status(include_local_path=True)
            if "error" in status:
                _print_json({"ok": False, **status})
                return 1
            if args.verify:
                if not status.get("tronclass_session"):
                    raise AppError(
                        "not_authenticated",
                        "目前尚未登入 TronClass，無法執行線上驗證。",
                        hint="請執行 `cityu-tronclass-mcp login-browser` 完成登入後重試。",
                    )
                tc = TronClassClient(TronClassHttpClient(vault))
                status = tc.verify_session(include_local_path=True)
            _print_json({"ok": True, **status})
            return 0

        if command == "apps":
            vault = SessionVault()
            tc = TronClassClient(TronClassHttpClient(vault))
            _print_json(tc.list_campus_apps())
            return 0

        if command == "probe":
            vault = SessionVault()
            report = run_probe(TronClassHttpClient(vault))
            try:
                out_path = Path(args.out).expanduser().resolve()
                out_path.write_text(
                    json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
            except UnicodeError as exc:
                raise AppError(
                    "probe_output_io_failed",
                    f"探針報告含有無法以 UTF-8 寫入的內容：{args.out}",
                    hint="請確認輸出路徑與報告內容均為有效的 UTF-8 文字。",
                    details={"path": str(args.out)},
                ) from exc
            except OSError as exc:
                raise AppError(
                    "probe_output_io_failed",
                    f"無法寫入探針報告：{args.out}",
                    hint="請確認輸出路徑不是目錄，且目標目錄存在並可寫入。",
                    details={"path": str(args.out)},
                ) from exc
            print(f"已輸出脫敏探針報告：{out_path}")
            return 0

        if command == "calendar":
            if args.calendar_cmd == "list":
                _print_json(fetch_calendar_index())
                return 0
            if args.calendar_cmd == "read":
                _print_json(
                    read_calendar_pdf(
                        academic_year=args.year,
                        track=args.track,
                        max_pages=args.max_pages,
                        refresh=args.refresh,
                    )
                )
                return 0

        if command in {"tasks", "export-todos-ics"}:
            from .learning_tasks import get_learning_tasks, prepare_task_calendar

            disabled = resolve_disabled_tools()
            required = {"get_learning_tasks"} if command == "tasks" or args.mode != "todos" else {"list_todos"}
            if command == "export-todos-ics":
                required.add("export_todos_to_ics")
            if required & disabled:
                raise AppError("tool_disabled", "所需的任務工具已停用。")
            vault = SessionVault()
            owner = session_identity_digest(vault.load(), TRONCLASS_HOST, URP_HOST)
            tc = TronClassClient(TronClassHttpClient(vault))
            result = get_learning_tasks(
                tc, disabled=disabled, mode=args.mode, course_ids=args.course_ids, start_date=args.start_date,
                end_date=args.end_date, task_type=args.type, status=args.status,
                include_overdue=args.include_overdue, include_undated=not args.exclude_undated,
            )
            if owner != session_identity_digest(vault.load(), TRONCLASS_HOST, URP_HOST):
                raise AppError("session_changed", "查詢期間登入已變更，未匯出檔案。")
            if command == "tasks":
                _print_json(result)
                return 0
            # CLI retains its existing path policy. MCP exports use the stricter download roots.
            calendar = prepare_task_calendar(
                result, reminder_minutes=args.reminder, extra_reminders=args.extra_reminder,
                expected_selection_id=args.selection_id,
            )
            saved = write_ics_file(calendar.pop("ics_content"), Path(args.out), overwrite=args.overwrite)
            _print_json({**calendar, "output_path": str(saved)})
            return 0

        if command == "timetable":
            vault = SessionVault()
            urp = UrpTimetableClient(vault)
            _print_json(
                urp.fetch_semester_timetable(
                    academic_year=args.year,
                    semester=args.semester,
                    week_number=args.week,
                    scope=args.scope,
                    merge_gap_minutes=args.merge_gap,
                )
            )
            return 0

        if command == "export-timetable-ics":
            vault = SessionVault()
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
            saved = write_ics_file(ics_text, Path(args.out), overwrite=args.overwrite)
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

        if command == "files":
            vault = SessionVault()
            tc = TronClassClient(TronClassHttpClient(vault))
            _print_json(list_course_files(tc, args.course_id))
            return 0

        if command == "read-file":
            vault = SessionVault()
            http_cli = TronClassHttpClient(vault)
            tc = TronClassClient(http_cli)
            _print_json(
                download_and_read_upload(
                    vault,
                    args.upload_id,
                    course_id=args.course_id,
                    filename=args.name,
                    offset=args.offset,
                    max_chars=args.max_chars,
                    refresh=args.refresh,
                    tronclass=tc,
                    http_client=http_cli,
                )
            )
            return 0

        if command == "grades":
            vault = SessionVault()
            _print_json(UrpServicesClient(vault).get_academic_records())
            return 0

        if command == "course-list":
            vault = SessionVault()
            _print_json(UrpServicesClient(vault).get_course_selection_list())
            return 0

        if command == "attendance":
            vault = SessionVault()
            tc = TronClassClient(TronClassHttpClient(vault))
            _print_json(
                tc.get_course_attendance(
                    args.course_id,
                    include_records=not args.no_records,
                )
            )
            return 0

        if command == "tutoring":
            vault = SessionVault()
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

        if command == "study-map":
            vault = SessionVault()
            _print_json(UrpServicesClient(vault).get_study_map())
            return 0

        if command == "tuition":
            vault = SessionVault()
            _print_json(
                UrpServicesClient(vault).get_tuition_bills(
                    academic_year=args.year,
                    semester=args.semester,
                )
            )
            return 0

        if command == "rooms":
            vault = SessionVault()
            urp_svc = UrpServicesClient(vault)
            if args.rooms_cmd == "availability":
                _print_json(
                    urp_svc.get_seminar_room_availability(
                        campus=args.campus,
                        date=args.date,
                        start_time=args.start,
                        end_time=args.end,
                    )
                )
                return 0
            if args.rooms_cmd == "book":
                session = session_identity_digest(vault.load(), URP_HOST, TRONCLASS_HOST)
                if not args.yes:
                    if not sys.stdin.isatty():
                        raise AppError(
                            "confirmation_required",
                            "非互動式終端執行 `rooms book` 必須加上 `--yes` 以確認提交預約。",
                            hint="請先核對預約資訊，再附加 `--yes` 執行。",
                        )
                    preview = urp_svc.book_seminar_room(
                        campus=args.campus,
                        date=args.date,
                        start_time=args.start,
                        end_time=args.end,
                        room_id=args.room,
                        purpose=args.purpose,
                        expected_session=session,
                        submit=False,
                    )
                    print(
                        json.dumps({"preview": preview}, indent=2, ensure_ascii=False),
                        file=sys.stderr,
                    )
                    try:
                        answer = _prompt_stderr(
                            "確認向 URP 提交上述研討室借用申請嗎？[y/N]："
                        ).strip().lower()
                    except (EOFError, KeyboardInterrupt):
                        print("已取消研討室預約提交。", file=sys.stderr)
                        return 1
                    if answer not in {"y", "yes"}:
                        print("已取消研討室預約提交。", file=sys.stderr)
                        return 1
                _print_json(
                    urp_svc.book_seminar_room(
                        campus=args.campus,
                        date=args.date,
                        start_time=args.start,
                        end_time=args.end,
                        room_id=args.room,
                        purpose=args.purpose,
                        expected_session=session,
                        submit=True,
                    )
                )
                return 0

        if command == "connect":
            res = connect_client(args.client, apply=args.apply)
            _print_json(res)
            return 0

        if command == "library":
            if args.library_cmd == "search":
                _print_json(
                    search_library_catalog(
                        args.query,
                        scope=args.scope,
                        limit=args.limit,
                        offset=args.offset,
                    )
                )
                return 0
            if args.library_cmd == "hours":
                _print_json(get_library_hours())
                return 0
            if args.library_cmd == "notices":
                _print_json(list_library_announcements(limit=args.limit))
                return 0
            if args.library_cmd == "notice":
                _print_json(read_library_announcement(args.announcement_id))
                return 0

        if command == "registry":
            if args.registry_cmd == "notices":
                _print_json(
                    list_registry_notices(
                        keyword=args.keyword,
                        language=args.lang,
                        page=args.page,
                        page_size=args.page_size,
                    )
                )
                return 0
            if args.registry_cmd == "notice":
                _print_json(get_registry_notice_detail(args.post_id))
                return 0
            if args.registry_cmd == "forms":
                _print_json(list_registry_forms(keyword=args.keyword))
                return 0

        if command == "doctor":
            vault = SessionVault()
            _print_json(run_doctor(vault))
            return 0

        if command == "check-update":
            _print_json(check_latest_release())
            return 0

        if command == "cache" and args.cache_cmd == "clear":
            _print_json({"ok": True, **clear_all_caches(resolve_paths())})
            return 0

        if command == "export-session":
            vault = SessionVault()
            passphrase = os.environ.get("CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE", "").strip()
            if not passphrase:
                prompted = _prompt_secret("設定匯出口令（至少 8 字元）：")
                if prompted is None:
                    return 1
                passphrase = prompted
            bundle = export_portable_session(vault, passphrase)
            if args.out == "-":
                print(bundle)
            else:
                try:
                    out_file = Path(args.out).expanduser().resolve()
                    _write_private_text_atomic(out_file, bundle + "\n")
                except UnicodeError as exc:
                    raise AppError(
                        "session_export_io_failed",
                        f"會話套件含有無法以 UTF-8 寫入的內容：{args.out}",
                        hint="請確認匯出路徑與會話資料均為有效的 UTF-8 文字。",
                        details={"path": str(args.out)},
                    ) from exc
                except OSError as exc:
                    raise AppError(
                        "session_export_io_failed",
                        f"無法寫入會話套件：{args.out}",
                        hint="請確認匯出路徑不是目錄，且目標目錄存在並可寫入。",
                        details={"path": str(args.out)},
                    ) from exc
                _print_json({"ok": True, "output_path": str(out_file)})
            return 0

        if command == "import-session":
            vault = SessionVault()
            import_epoch = vault.logout_epoch()
            if args.in_path == "-":
                try:
                    bundle_text = sys.stdin.read()
                except UnicodeError as exc:
                    raise AppError(
                        "session_import_io_failed",
                        "標準輸入的會話套件不是有效的 UTF-8 文字。",
                        hint="請確認輸入資料為 UTF-8 編碼的會話套件。",
                    ) from exc
                except OSError as exc:
                    raise AppError(
                        "session_import_io_failed",
                        "無法從標準輸入讀取會話套件。",
                        hint="請確認標準輸入可用後重試。",
                    ) from exc
                passphrase = os.environ.get("CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE", "").strip()
                if not passphrase:
                    raise AppError(
                        "missing_passphrase",
                        "從標準輸入匯入會話時，請透過環境變數 CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE 提供口令。",
                    )
            else:
                try:
                    bundle_text = (
                        Path(args.in_path)
                        .expanduser()
                        .resolve()
                        .read_text(encoding="utf-8")
                    )
                except UnicodeError as exc:
                    raise AppError(
                        "session_import_io_failed",
                        f"會話套件檔案不是有效的 UTF-8 文字：{args.in_path}",
                        hint="請確認檔案存在、可讀取，且為 UTF-8 文字檔。",
                        details={"path": str(args.in_path)},
                    ) from exc
                except OSError as exc:
                    raise AppError(
                        "session_import_io_failed",
                        f"無法讀取會話套件檔案：{args.in_path}",
                        hint="請確認檔案存在、不是目錄，且目前使用者有讀取權限。",
                        details={"path": str(args.in_path)},
                    ) from exc
                passphrase = os.environ.get("CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE", "").strip()
                if not passphrase:
                    prompted = _prompt_secret("請輸入會話匯入口令：")
                    if prompted is None:
                        return 1
                    passphrase = prompted
            record = import_portable_session(bundle_text, passphrase)
            save_login(vault, record, expected_logout_epoch=import_epoch)
            _print_json({"ok": True, "status": vault.status(include_local_path=True)})
            return 0

        if command == "skill" and args.skill_cmd == "export":
            try:
                skill_text = read_bundled_skill_markdown()
            except AppError:
                raise
            except UnicodeError as exc:
                raise AppError(
                    "skill_export_io_failed",
                    "內建的 SKILL.md 不是有效的 UTF-8 文字。",
                    hint="請重新安裝 CityU-Tronclass-MCP 套件。",
                ) from exc
            except OSError as exc:
                raise AppError(
                    "skill_export_io_failed",
                    "無法讀取內建的 SKILL.md 資源檔案。",
                    hint="請確認套件檔案完整且可讀取，或重新安裝 CityU-Tronclass-MCP。",
                ) from exc
            if args.out == "-":
                sys.stdout.write(skill_text)
                if not skill_text.endswith("\n"):
                    sys.stdout.write("\n")
            else:
                try:
                    out_file = Path(args.out).expanduser().resolve()
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    out_file.write_text(skill_text, encoding="utf-8")
                except UnicodeError as exc:
                    raise AppError(
                        "skill_export_io_failed",
                        f"SKILL.md 含有無法以 UTF-8 寫入的內容：{args.out}",
                        hint="請確認輸出路徑與 SKILL.md 內容均為有效的 UTF-8 文字。",
                        details={"path": str(args.out)},
                    ) from exc
                except OSError as exc:
                    raise AppError(
                        "skill_export_io_failed",
                        f"無法寫入 SKILL.md：{args.out}",
                        hint="請確認輸出路徑不是目錄，且目標目錄可建立並可寫入。",
                        details={"path": str(args.out)},
                    ) from exc
                _print_json({"ok": True, "output_path": str(out_file)})
            return 0

    except AppError as exc:
        _print_json(exc.to_result(), file=sys.stderr)
        return 1

    return 0
