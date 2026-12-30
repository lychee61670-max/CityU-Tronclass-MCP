"""One-click local Edge/Chrome Microsoft SSO + Authenticator login via CDP."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import websocket

from .auth import _looks_like_semester_payload, _payload_indicates_error
from .config import (
    ALLOWED_AUTH_HOSTS,
    BASE_URL,
    DEFAULT_USER_AGENT,
    EPHEMERAL_ENV,
    LOGIN_URL,
    TRONCLASS_HOST,
    URP_HOST,
    AppPaths,
    build_ssl_context,
    resolve_paths,
    windows_system_tool,
)
from .errors import AppError
from .http_client import (
    build_cookie_jar,
    ensure_allowed_url,
    install_scoped_cookie_jar,
    is_login_redirect_url,
    is_logout_redirect_url,
    is_valid_ascii_cookie,
)
from .tronclass import LOAD_APPS_UID_RE
from .vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    _cross_process_lock,
    account_key_from_identifier,
    mask_account,
    new_login_lineage_id,
)

logger = logging.getLogger(__name__)
PROFILE_RISK_WARNING_MARKER = ".browser-profile-risk-warning-shown"
PROFILE_RISK_WARNING = (
    "[cityu-tronclass-mcp] 風險提示：持久化 browser-profile 會保存 Microsoft/CityU SSO 瀏覽器會話，"
    "只靠本機作業系統帳號權限與瀏覽器自身保護，未經本專案的 Fernet／Keyring 加密，"
    "保護強度低於 session.enc。共用電腦或不希望保留 SSO 時，請使用 `login-browser --ephemeral` "
    f"或設定 {EPHEMERAL_ENV}=1；`logout` 會刪除此配置。此提示只顯示一次。"
)


def is_ephemeral_env() -> bool:
    """Return True when the user opted into an ephemeral browser profile via env."""
    return os.environ.get(EPHEMERAL_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def maybe_warn_profile_risk(
    *,
    ephemeral: bool | None = None,
    paths: AppPaths | None = None,
    stream: Any = None,
) -> bool:
    """Print the persistent browser-profile risk notice once, unless using ephemeral mode."""
    use_ephemeral = is_ephemeral_env() if ephemeral is None else ephemeral
    if use_ephemeral:
        return False
    resolved_paths = paths or resolve_paths()
    marker = resolved_paths.data_dir / PROFILE_RISK_WARNING_MARKER
    if marker.exists():
        return False
    print(PROFILE_RISK_WARNING, file=stream or sys.stderr)
    with contextlib.suppress(OSError):
        marker.write_text("shown\n", encoding="utf-8")
    return True


def find_system_browser(override: str = "") -> Path:
    """Locate Microsoft Edge, Google Chrome, Chromium, or Brave on the user's machine."""
    explicit = (override or os.environ.get("CITYU_TRONCLASS_MCP_BROWSER", "")).strip()
    if explicit:
        path = Path(explicit).expanduser()
        if sys.platform == "darwin" and path.is_dir() and path.suffix == ".app":
            bundled = path / "Contents" / "MacOS" / path.stem
            if bundled.is_file():
                return bundled
        if path.is_file():
            return path
        raise AppError("browser_not_found", f"指定的瀏覽器路徑不存在：{explicit}")

    candidates: list[Path] = []
    if sys.platform == "win32":
        for root in (
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("LOCALAPPDATA", ""),
        ):
            if not root:
                continue
            base = Path(root)
            candidates.extend(
                [
                    base / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                    base / "Google" / "Chrome" / "Application" / "chrome.exe",
                    base
                    / "BraveSoftware"
                    / "Brave-Browser"
                    / "Application"
                    / "brave.exe",
                ]
            )
    elif sys.platform == "darwin":
        for app_dir in (Path("/Applications"), Path.home() / "Applications"):
            candidates.extend(
                [
                    app_dir / "Microsoft Edge.app" / "Contents" / "MacOS" / "Microsoft Edge",
                    app_dir / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome",
                    app_dir / "Chromium.app" / "Contents" / "MacOS" / "Chromium",
                    app_dir / "Brave Browser.app" / "Contents" / "MacOS" / "Brave Browser",
                ]
            )
    else:
        for exe in (
            "microsoft-edge",
            "microsoft-edge-stable",
            "google-chrome",
            "chromium",
            "chromium-browser",
            "brave-browser",
        ):
            found = shutil.which(exe)
            if found:
                candidates.append(Path(found))

    for exe in ("msedge", "chrome"):
        found = shutil.which(exe)
        if found:
            candidates.append(Path(found))

    for candidate in candidates:
        if candidate.is_file():
            return candidate

    raise AppError(
        "browser_not_found",
        "找不到本機 Microsoft Edge 或 Google Chrome 瀏覽器。",
        hint="請確認已安裝 Edge / Chrome，或設定環境變數 CITYU_TRONCLASS_MCP_BROWSER。",
    )


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def filter_allowed_cdp_cookies(
    raw_cookies: list[dict[str, Any]],
    *,
    allowed_hosts: Iterable[str] | None = None,
) -> list[StoredCookie]:
    """Keep valid allowlisted CDP cookies, one per logical ``(name, host, path)``.

    Standard CDP Cookie records do not include creation/last-access timestamps and
    response order is not a recency guarantee. Conflicts between host-only and
    domain-scoped buckets are therefore resolved deterministically: narrower
    host-only scope wins, then stricter Secure/HttpOnly flags, session cookies,
    later expiry, and finally value as a stable tie-breaker.
    """
    allowed = {host.lower() for host in (allowed_hosts or ALLOWED_AUTH_HOSTS)}
    winners: dict[tuple[str, str, str], tuple[tuple[Any, ...], StoredCookie]] = {}
    key_order: list[tuple[str, str, str]] = []
    now = time.time()
    for item in raw_cookies:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "")
        raw_domain = str(item.get("domain") or "").strip().lower()
        normalized = raw_domain.lstrip(".")
        if (
            not name
            or not value
            or normalized not in allowed
            or not is_valid_ascii_cookie(name, value)
        ):
            continue
        domain_scoped = raw_domain.startswith(".")
        raw_host_only = item.get("hostOnly")
        if isinstance(raw_host_only, bool):
            domain_scoped = not raw_host_only
        stored_domain = f".{normalized}" if domain_scoped and normalized else normalized
        path = str(item.get("path") or "/") or "/"
        key = (name, normalized, path)
        raw_exp = item.get("expires")
        raw_session = item.get("session")
        expires: int | None = None
        if isinstance(raw_exp, (int, float)):
            exp_int = int(raw_exp)
            if exp_int <= 0:
                # CDP uses expires=0 + session=false for deleted cookie tombstones.
                if not raw_session:
                    continue
            else:
                if exp_int <= now:
                    continue
                expires = exp_int
        is_session = raw_session is True or (raw_exp is None and raw_session is not False)
        rank = (
            1 if not domain_scoped else 0,
            1 if item.get("secure") is True else 0,
            1 if item.get("httpOnly") is True else 0,
            1 if is_session else 0,
            expires if expires is not None else -1,
            value,
        )
        candidate = StoredCookie(
            name=name,
            value=value,
            domain=stored_domain or TRONCLASS_HOST,
            path=path,
            expires=expires,
        )
        existing = winners.get(key)
        if existing is None:
            key_order.append(key)
            winners[key] = (rank, candidate)
        elif rank > existing[0]:
            winners[key] = (rank, candidate)
    return [winners[key][1] for key in key_order]


_CDP_TIMEOUT_SECONDS = 10.0
_CDP_MAX_MESSAGES = 10_000
_CDP_INVALID_TARGET_MESSAGE = "拒絕連接非本機的 Chrome 調試位址。"


def _cdp_remaining_time(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise AppError("cdp_error", "瀏覽器偵錯通道通訊逾時。")
    return remaining


def _set_ws_timeout(ws: Any, timeout: float) -> None:
    setter = getattr(ws, "settimeout", None)
    if callable(setter):
        setter(timeout)


def _cdp_call(
    ws_url: str,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    msg_id: int = 1,
) -> dict[str, Any]:
    # websocket-client falls back to HTTP_PROXY even when http_proxy_host=None.
    # Pass a pre-connected loopback socket so CDP traffic can never be routed
    # through an environment proxy.
    sock = None
    ws = None
    try:
        try:
            parsed = urlparse(ws_url)
            host = (parsed.hostname or "").lower()
            port = parsed.port
            if (
                parsed.scheme.lower() != "ws"
                or host not in {"127.0.0.1", "localhost"}
                or port is None
                or not (1 <= port <= 65535)
            ):
                raise AppError("invalid_cdp_target", _CDP_INVALID_TARGET_MESSAGE)
        except AppError:
            raise
        except (AttributeError, TypeError, ValueError) as exc:
            raise AppError("invalid_cdp_target", _CDP_INVALID_TARGET_MESSAGE) from exc

        deadline = time.monotonic() + _CDP_TIMEOUT_SECONDS
        sock = socket.create_connection(
            ("127.0.0.1", port),
            timeout=_cdp_remaining_time(deadline),
        )
        ws = websocket.create_connection(
            ws_url,
            timeout=_cdp_remaining_time(deadline),
            suppress_origin=True,
            socket=sock,
        )
        sock = None
        _set_ws_timeout(ws, _cdp_remaining_time(deadline))
        ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        for _ in range(_CDP_MAX_MESSAGES):
            _set_ws_timeout(ws, _cdp_remaining_time(deadline))
            raw = ws.recv()
            if not raw:
                raise AppError("cdp_error", "瀏覽器偵錯通道回傳空訊息。")
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError) as exc:
                raise AppError("cdp_error", "瀏覽器偵錯通道回傳無法解析的訊息。") from exc
            if not isinstance(payload, dict):
                raise AppError("cdp_error", "瀏覽器偵錯通道回傳格式無效。")
            if payload.get("id") == msg_id:
                return payload
        raise AppError("cdp_error", "瀏覽器偵錯通道回傳過多事件。")
    except AppError:
        raise
    except (websocket.WebSocketTimeoutException, TimeoutError) as exc:
        raise AppError("cdp_error", "瀏覽器偵錯通道通訊逾時。") from exc
    except (websocket.WebSocketException, OSError, ValueError, TypeError) as exc:
        raise AppError("cdp_error", "瀏覽器偵錯通道通訊失敗。") from exc
    finally:
        if ws is not None:
            with contextlib.suppress(Exception):
                ws.close()
        elif sock is not None:
            with contextlib.suppress(OSError):
                sock.close()


def _cdp_get_cookies(ws_url: str) -> list[dict[str, Any]]:
    resp = _cdp_call(ws_url, "Storage.getCookies", {}, msg_id=1)
    if "error" in resp:
        resp = _cdp_call(ws_url, "Network.getAllCookies", {}, msg_id=2)
    result = resp.get("result")
    if not isinstance(result, dict):
        return []
    cookies = result.get("cookies")
    return cookies if isinstance(cookies, list) else []


def _cdp_navigate(ws_url: str, url: str) -> None:
    _cdp_call(ws_url, "Page.navigate", {"url": url}, msg_id=3)


def _get_cdp_browser_ws(port: int) -> str:
    with contextlib.suppress(Exception), httpx.Client(trust_env=False, timeout=2.0) as client:
        ver_resp = client.get(f"http://127.0.0.1:{port}/json/version")
        if ver_resp.status_code == 200:
            return str((ver_resp.json() or {}).get("webSocketDebuggerUrl") or "")
    return ""


def _cdp_close_browser(browser_ws_url: str, fallback_ws_url: str = "") -> None:
    target = browser_ws_url or fallback_ws_url
    if not target:
        return
    with contextlib.suppress(Exception):
        _cdp_call(target, "Browser.close", {}, msg_id=4)


def _list_cdp_pages(port: int) -> list[dict[str, Any]]:
    with httpx.Client(trust_env=False, timeout=3.0) as client:
        ver_resp = client.get(f"http://127.0.0.1:{port}/json/version")
        if ver_resp.status_code != 200:
            return []
        try:
            ver_data = ver_resp.json()
        except (TypeError, ValueError):
            return []
        if not isinstance(ver_data, dict):
            return []
        ua = str(ver_data.get("User-Agent") or "")
        if "Chrome" not in ua and "Edg" not in ua:
            return []

        resp = client.get(f"http://127.0.0.1:{port}/json/list")
        if resp.status_code != 200:
            return []
        try:
            data = resp.json()
        except (TypeError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict) and item.get("type") == "page"]


def _is_expected_auth_or_app_page(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme.lower() != "https":
            return False
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    return (
        host in ALLOWED_AUTH_HOSTS
        or host.endswith(".microsoftonline.com")
        or host.endswith(".msauth.net")
        or host.endswith(".msftauth.net")
        or host.endswith(".live.com")
    )


def _is_login_complete_tronclass_url(url: str) -> bool:
    """Return True only for an authenticated TronClass /user/ page."""
    cleaned = url.strip()
    if not cleaned:
        return False
    if is_logout_redirect_url(cleaned):
        return False
    try:
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() != "https":
            return False
        if parsed.netloc.lower() != TRONCLASS_HOST:
            return False
        path = parsed.path.lower()
    except ValueError:
        return False
    if not path.startswith("/user/"):
        return False
    normalized_path = path.rstrip("/")
    if normalized_path == "/user/login" or normalized_path.startswith("/user/login/"):
        return False
    return not is_login_redirect_url(cleaned)


def _is_allowed_cdp_tab_url(url: str) -> bool:
    cleaned = url.strip()
    if not cleaned:
        return True
    try:
        parsed = urlparse(cleaned)
        scheme = parsed.scheme.lower()
        if scheme in {
            "about",
            "edge",
            "chrome",
            "brave",
            "devtools",
            "chrome-extension",
            "extension",
            "chrome-search",
            "chrome-untrusted",
        }:
            return True
        if scheme != "https":
            return False
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if host == "cityu.edu.mo" or host.endswith(".cityu.edu.mo"):
        return True
    return _is_expected_auth_or_app_page(cleaned)


def _validate_cdp_pages(pages: list[dict[str, Any]]) -> None:
    """Reject every page outside the CDP whitelist before reading browser state."""
    for page in pages:
        url = str(page.get("url") or "")
        if not _is_allowed_cdp_tab_url(url):
            try:
                host = urlparse(url).hostname or url
            except ValueError:
                host = url
            raise AppError(
                "unexpected_browser_target",
                f"偵測到登入瀏覽器開啟非預期頁面（{host}），為保護會話已中止。",
            )


def _terminate_browser_tree(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    if sys.platform == "win32":
        if proc.poll() is None:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(
                    [windows_system_tool("taskkill.exe"), "/F", "/T", "/PID", str(proc.pid)],
                    check=False,
                    capture_output=True,
                    timeout=8,
                )
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=3)
        return

    pgid = proc.pid
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pgid, signal.SIGTERM)
    if proc.poll() is None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=3)
    group_alive = False
    try:
        os.killpg(pgid, 0)
        group_alive = True
    except (ProcessLookupError, PermissionError, OSError):
        group_alive = False
    if (proc.poll() is None or group_alive) and hasattr(signal, "SIGKILL"):
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(pgid, signal.SIGKILL)
        if proc.poll() is None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=2)
    if proc.poll() is None:
        with contextlib.suppress(OSError):
            proc.kill()
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            proc.wait(timeout=3)


def _cleanup_temp_dir(tmp_dir: str) -> None:
    path = Path(tmp_dir)
    for _ in range(5):
        if not path.exists():
            return
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.3)
    if path.exists():
        logger.warning("Temporary browser profile directory still exists after cleanup retries: %s", path)


def _prepare_browser_profile(
    *,
    ephemeral: bool | None = None,
    paths: AppPaths | None = None,
) -> tuple[Path, bool]:
    """Return (profile_dir, should_delete_after_login).

    The default dedicated profile keeps Microsoft/CityU SSO cookies so later
    logins can renew sessions without repeating Authenticator every time.
    """
    use_ephemeral = is_ephemeral_env() if ephemeral is None else ephemeral
    if use_ephemeral:
        return Path(tempfile.mkdtemp(prefix="cityu-mcp-browser-")), True
    resolved_paths = paths or resolve_paths()
    profile_dir = resolved_paths.data_dir / "browser-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    if not SessionVault._restrict_path_permissions(profile_dir):
        raise AppError(
            "browser_profile_permissions_failed",
            "無法限制長效瀏覽器登入配置目錄的存取權限。",
            hint="請確認本地數據目錄位於支援檔案權限的磁碟，或改用 `login-browser --ephemeral`。",
        )
    return profile_dir, False


def _clean_account_identifier(value: Any) -> str:
    if value is None or isinstance(value, (bool, dict, list, tuple, set)):
        return ""
    text = str(value).strip()
    if not text or text.lower() in {"none", "null", "undefined"}:
        return ""
    return text


def _account_identifier_from_user_payload(payload: Any) -> str:
    if not isinstance(payload, dict) or _payload_indicates_error(payload):
        return ""
    preferred_keys = (
        "userno",
        "username",
        "loginname",
        "studentid",
        "studentno",
        "studentnumber",
        "account",
        "login",
        "userid",
    )
    container_keys = {
        "user",
        "data",
        "profile",
        "account",
        "result",
        "me",
        "student",
        "identity",
        "info",
        "attributes",
        "claims",
    }
    found: dict[str, list[str]] = {}

    def _collect(node: Any, depth: int) -> None:
        if depth > 5 or not isinstance(node, dict):
            return
        for raw_key, value in node.items():
            normalized = "".join(ch for ch in str(raw_key).strip().lower() if ch.isalnum())
            if normalized in preferred_keys and not isinstance(value, (dict, list, tuple, set)):
                text = _clean_account_identifier(value)
                if text:
                    found.setdefault(normalized, []).append(text)
            if normalized in container_keys:
                if isinstance(value, dict):
                    _collect(value, depth + 1)
                elif isinstance(value, list):
                    for item in value[:100]:
                        if isinstance(item, dict):
                            _collect(item, depth + 1)

    _collect(payload, 0)
    for key in preferred_keys:
        for value in found.get(key, []):
            if len(value) <= 128 and not any(ch.isspace() for ch in value):
                return value
    return ""


def _verify_and_find_timetable_url(
    cookies: list[StoredCookie],
) -> tuple[str, str | None, str]:
    jar = build_cookie_jar(cookies, allowed_hosts=ALLOWED_AUTH_HOSTS)

    with httpx.Client(
        cookies=jar,
        headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
        verify=build_ssl_context(),
        timeout=15.0,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        install_scoped_cookie_jar(client)
        try:
            sem = client.get(f"{BASE_URL}/api/my-semesters")
        except httpx.HTTPError as exc:
            raise AppError(
                "network_error",
                f"連接 TronClass 驗證伺服器失敗：{type(exc).__name__}",
            ) from exc
        if sem.status_code != 200:
            raise AppError(
                "auth_verify_failed",
                f"瀏覽器登入後驗證 TronClass API 失敗（HTTP {sem.status_code}）。",
            )
        try:
            semesters_payload = sem.json()
        except (TypeError, ValueError) as exc:
            raise AppError(
                "auth_verify_failed",
                "瀏覽器登入後驗證 TronClass API 失敗（回應不是有效 JSON）。",
            ) from exc
        if (
            not isinstance(semesters_payload, dict)
            or _payload_indicates_error(semesters_payload)
            or not _looks_like_semester_payload(semesters_payload)
        ):
            raise AppError(
                "auth_verify_failed",
                "瀏覽器登入後驗證 TronClass API 失敗（回應不是有效的已登入學期資料）。",
            )

        account_hint = ""
        account_key = ""
        timetable_url: str | None = None
        with contextlib.suppress(Exception):
            uid = ""
            try:
                idx = client.get(f"{BASE_URL}/user/index", headers={"Accept": "text/html"})
                if idx.status_code == 200:
                    m = LOAD_APPS_UID_RE.search(idx.text)
                    if m:
                        uid = _clean_account_identifier(m.group(1))
                        if uid and (
                            len(uid) > 128 or any(ch.isspace() for ch in uid)
                        ):
                            uid = ""
            except Exception:
                uid = ""
            if not uid:
                try:
                    user_resp = client.get(
                        f"{BASE_URL}/api/user",
                        headers={"Accept": "application/json"},
                    )
                    if user_resp.status_code == 200:
                        try:
                            user_payload = user_resp.json()
                        except ValueError:
                            user_payload = None
                        uid = _account_identifier_from_user_payload(user_payload)
                except Exception:
                    uid = ""
            if uid:
                account_hint = mask_account(uid)
                account_key = account_key_from_identifier(uid)
                perms = client.get(f"https://{TRONCLASS_HOST}:8082/api/users/{uid}/permissions")
                if perms.status_code == 200:
                    data = perms.json()
                    groups = (
                        data
                        if isinstance(data, list)
                        else next((v for v in data.values() if isinstance(v, list)), [])
                    )
                    for grp in groups if isinstance(groups, list) else []:
                        if not isinstance(grp, dict):
                            continue
                        for app in grp.get("applications") or grp.get("apps") or []:
                            if not isinstance(app, dict):
                                continue
                            labels = " ".join(
                                str(app.get(k) or "") for k in ("traditional_name", "name", "english_name")
                            ).lower()
                            if "課表" in labels or "timetable" in labels:
                                raw_url = str(app.get("url") or "").strip()
                                if raw_url:
                                    try:
                                        ensure_allowed_url(
                                            raw_url,
                                            allowed_hosts=ALLOWED_AUTH_HOSTS,
                                            allow_8082_for_tronclass=True,
                                            error_code="disallowed_timetable_url",
                                        )
                                    except AppError:
                                        raw_url = ""
                                    if raw_url:
                                        timetable_url = raw_url
                                        break
                        if timetable_url:
                            break

        return account_hint, timetable_url, account_key


def login_via_browser(
    *,
    timeout_seconds: int = 120,
    browser_path: str = "",
    include_urp_sso: bool = True,
    ephemeral: bool | None = None,
    paths: AppPaths | None = None,
    vault: SessionVault | None = None,
) -> SessionRecord:
    """Launch local Edge/Chrome using a persistent (default) or ephemeral SSO profile."""
    browser = find_system_browser(browser_path)
    port = _pick_free_port()
    resolved_paths = paths or (vault.paths if vault is not None else resolve_paths())
    ephemeral = is_ephemeral_env() if ephemeral is None else ephemeral
    proc: subprocess.Popen[bytes] | None = None
    target_ws = ""
    lock_context = (
        contextlib.nullcontext()
        if ephemeral
        else _cross_process_lock(resolved_paths.data_dir / ".browser-profile.lock")
    )

    with lock_context:
        profile_dir, cleanup_profile = _prepare_browser_profile(ephemeral=ephemeral, paths=resolved_paths)
        try:
            cmd = [
                str(browser),
                f"--remote-debugging-port={port}",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-session-crashed-bubble",
                "--disable-restore-session-state",
                "--new-window",
                LOGIN_URL,
            ]
            popen_kwargs: dict[str, Any] = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if sys.platform != "win32":
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, **popen_kwargs)

            deadline = time.monotonic() + max(30, timeout_seconds)
            saw_expected_tab = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise AppError("browser_closed", "瀏覽器在完成登入前已關閉。")
                try:
                    pages = _list_cdp_pages(port)
                except (httpx.HTTPError, ValueError):
                    pages = []

                _validate_cdp_pages(pages)
                for page in pages:
                    url = str(page.get("url") or "")
                    ws_url = str(page.get("webSocketDebuggerUrl") or "")
                    if _is_expected_auth_or_app_page(url):
                        saw_expected_tab = True
                    if saw_expected_tab and _is_login_complete_tronclass_url(url) and ws_url:
                        target_ws = ws_url
                        break
                if target_ws:
                    break
                time.sleep(1.0)

            if not target_ws:
                raise AppError("login_timeout", "等候微軟統一認證登入逾時，請重試。")

            try:
                latest_pages = _list_cdp_pages(port)
            except (httpx.HTTPError, ValueError):
                pass
            else:
                _validate_cdp_pages(latest_pages)
            raw_cookies = _cdp_get_cookies(target_ws)
            cookies = filter_allowed_cdp_cookies(raw_cookies)
            if not cookies:
                raise AppError("auth_no_cookies", "未擷取到有效的 TronClass 會話 Cookie。")

            account_hint, timetable_url, account_key = _verify_and_find_timetable_url(cookies)
            urp_warning = ""

            if include_urp_sso:
                if not timetable_url:
                    urp_warning = "未在 TronClass 應用中心找到課表入口，略過 URP 會話預熱；URP 工具可能需重試登入。"
                else:
                    try:
                        _cdp_navigate(target_ws, timetable_url)
                        urp_deadline = time.monotonic() + 15.0
                        reached_urp = False
                        while time.monotonic() < urp_deadline:
                            if proc is not None and proc.poll() is not None:
                                raise AppError(
                                    "browser_closed",
                                    "瀏覽器在 URP SSO 預熱期間已關閉。",
                                )
                            try:
                                pages = _list_cdp_pages(port)
                            except (httpx.HTTPError, ValueError):
                                pages = []
                            _validate_cdp_pages(pages)
                            if any(
                                (urlparse(str(p.get("url") or "")).hostname or "").lower() == URP_HOST
                                for p in pages
                            ):
                                reached_urp = True
                                time.sleep(1.0)
                                break
                            time.sleep(0.6)
                        try:
                            latest_pages = _list_cdp_pages(port)
                        except (httpx.HTTPError, ValueError):
                            pass
                        else:
                            _validate_cdp_pages(latest_pages)
                        cookie_ws = _get_cdp_browser_ws(port) or target_ws
                        before_warmup = cookies
                        refreshed = filter_allowed_cdp_cookies(_cdp_get_cookies(cookie_ws))
                        if refreshed:
                            cookies = refreshed
                        urp_cookies = [c for c in cookies if c.domain.lstrip(".") == URP_HOST]
                        if not urp_cookies:
                            urp_warning = (
                                "URP SSO 預熱未完成（15 秒內未取得 urp.cityu.edu.mo Cookie），"
                                "若需查詢課表或成績請再執行一次 `login-browser`。"
                                if not reached_urp
                                else "已跳轉至 URP 頁面但未捕獲到 urp.cityu.edu.mo 會話 Cookie。"
                            )
                        elif not ephemeral and not reached_urp:
                            # A persistent profile can still contain the previous login's cookies.
                            previous = {
                                (c.name, c.path, c.value) for c in before_warmup
                                if c.domain.lstrip(".") == URP_HOST
                            }
                            if all((c.name, c.path, c.value) in previous for c in urp_cookies):
                                cookies = [c for c in cookies if c.domain.lstrip(".") != URP_HOST]
                                urp_warning = (
                                    "URP SSO 預熱逾時，未沿用瀏覽器中原有的 URP 會話。"
                                    "如需查詢課表或成績，請再執行一次 `login-browser`。"
                                )
                    except AppError as exc:
                        if exc.code == "unexpected_browser_target":
                            raise
                        urp_warning = f"URP SSO 預熱過程發生異常（{exc.code}），課表／成績工具可能需要重新登入。"
                    except Exception as exc:
                        urp_warning = f"URP SSO 預熱過程發生異常（{type(exc).__name__}），課表／成績工具可能需要重新登入。"

            lineage_id = new_login_lineage_id()
            return SessionRecord(
                cookies=cookies,
                auth_method="browser_sso",
                account_hint=account_hint,
                account_key=account_key,
                base_url=BASE_URL,
                urp_warning=urp_warning,
                login_lineage_id=lineage_id,
                tronclass_lineage_id=lineage_id,
            )
        finally:
            if target_ws:
                _cdp_close_browser(_get_cdp_browser_ws(port), target_ws)
            _terminate_browser_tree(proc)
            if cleanup_profile:
                _cleanup_temp_dir(str(profile_dir))
