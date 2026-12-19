"""Local interactive browser login for the CityU Library Primo VE account."""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import time
from urllib.parse import urlparse

import httpx

from .browser_login import (
    _cdp_close_browser,
    _cdp_get_cookies,
    _cleanup_temp_dir,
    _cross_process_lock,
    _get_cdp_browser_ws,
    _list_cdp_pages,
    _pick_free_port,
    _prepare_browser_profile,
    _terminate_browser_tree,
    filter_allowed_cdp_cookies,
    find_system_browser,
)
from .config import (
    BASE_URL,
    DEFAULT_USER_AGENT,
    LIBRARY_CAS_HOST,
    PRIMO_HOST,
    PRIMO_VID,
    AppPaths,
    build_ssl_context,
    resolve_paths,
)
from .errors import AppError
from .vault import SessionRecord, SessionVault, StoredCookie

PRIMO_ACCOUNT_URL = (
    f"https://{PRIMO_HOST}/discovery/account?vid={PRIMO_VID}&lang=zh_TW"
)
LIBRARY_COOKIE_HOSTS = frozenset({PRIMO_HOST, LIBRARY_CAS_HOST})


def merge_library_cookies(
    existing: SessionRecord | None,
    new_cookies: list[StoredCookie],
) -> SessionRecord:
    """Merge newly captured Primo/CAS cookies into the existing encrypted session record."""
    merged: dict[tuple[str, str, str], StoredCookie] = {}
    if existing is not None:
        for cookie in existing.cookies:
            domain = (cookie.domain or "").lstrip(".").lower()
            key = (cookie.name, domain, cookie.path or "/")
            merged[key] = cookie.model_copy(update={"domain": domain or cookie.domain})
    for cookie in new_cookies:
        if not cookie.name or not cookie.value:
            continue
        domain = (cookie.domain or "").lstrip(".").lower()
        if domain not in LIBRARY_COOKIE_HOSTS:
            continue
        key = (cookie.name, domain, cookie.path or "/")
        merged[key] = cookie.model_copy(update={"domain": domain})

    if existing is None:
        return SessionRecord(
            cookies=list(merged.values()),
            auth_method="browser_sso",
            account_hint="",
            base_url=BASE_URL,
        )
    return existing.model_copy(update={"cookies": list(merged.values())})


def attach_existing_library_cookies(
    vault: SessionVault,
    record: SessionRecord,
) -> SessionRecord:
    """Keep previously captured Primo/CAS cookies when refreshing TronClass/URP login."""
    try:
        existing = vault.load()
    except Exception:
        # A damaged/old vault must not abort an otherwise successful fresh browser login.
        return record
    if existing is None:
        return record
    library_cookies = [
        cookie
        for cookie in existing.cookies
        if (cookie.domain or "").lstrip(".").lower() in LIBRARY_COOKIE_HOSTS
    ]
    if not library_cookies:
        return record
    return merge_library_cookies(record, library_cookies)


def _is_allowed_library_tab(url: str) -> bool:
    cleaned = url.strip()
    if not cleaned:
        return True
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme in {"about", "edge", "chrome", "devtools"}:
        return True
    if scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host in LIBRARY_COOKIE_HOSTS:
        return True
    if host.endswith(".cityu.edu.mo"):
        return True
    return (
        host == "login.microsoftonline.com"
        or host.endswith(".microsoftonline.com")
        or host.endswith(".msauth.net")
    )


def _verify_primo_cookies(cookies: list[StoredCookie]) -> bool:
    """Confirm the captured Primo cookies access the private account, not an anonymous session."""
    if not any(c.domain.lstrip(".").lower() == PRIMO_HOST and c.name and c.value for c in cookies):
        return False
    jar = httpx.Cookies()
    for c in cookies:
        jar.set(c.name, c.value, domain=c.domain.lstrip("."), path=c.path or "/")
    url = f"https://{PRIMO_HOST}/primaws/rest/priv/myaccount/counters"
    try:
        with httpx.Client(
            cookies=jar,
            headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
            timeout=10.0,
            follow_redirects=False,
            verify=build_ssl_context(),
            trust_env=False,
        ) as client:
            resp = client.get(url, params={"vid": PRIMO_VID, "lang": "zh_TW"})
    except httpx.HTTPError:
        return False
    if resp.status_code != 200:
        return False
    try:
        payload = resp.json()
    except (ValueError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    if str(payload.get("status") or "").lower() == "failed":
        return False
    return "data" in payload or bool(payload.get("ok"))


def login_library_via_browser(
    *,
    timeout_seconds: int = 240,
    browser_path: str = "",
    ephemeral: bool | None = None,
    paths: AppPaths | None = None,
    vault: SessionVault | None = None,
) -> SessionRecord:
    """Open a local browser for interactive Primo VE login and store encrypted cookies."""
    resolved_paths = paths or resolve_paths()
    session_vault = vault or SessionVault(resolved_paths)
    browser = find_system_browser(browser_path)
    port = _pick_free_port()
    profile_dir, cleanup_profile = _prepare_browser_profile(
        ephemeral=ephemeral,
        paths=resolved_paths,
    )
    proc: subprocess.Popen[bytes] | None = None
    target_ws = ""
    lock_context = (
        contextlib.nullcontext()
        if cleanup_profile
        else _cross_process_lock(profile_dir.parent / ".browser-profile.lock")
    )

    with lock_context:
        try:
            cmd = [
                str(browser),
                f"--remote-debugging-port={port}",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-session-crashed-bubble",
                "--new-window",
                PRIMO_ACCOUNT_URL,
            ]
            popen_kwargs: dict[str, object] = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if sys.platform != "win32":
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, **popen_kwargs)  # type: ignore[arg-type]

            deadline = time.monotonic() + max(30, timeout_seconds)
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise AppError("browser_closed", "瀏覽器在完成圖書館登入前已關閉。")
                try:
                    pages = _list_cdp_pages(port)
                except Exception:
                    pages = []
                for page in pages:
                    url = str(page.get("url") or "")
                    if not _is_allowed_library_tab(url):
                        host = urlparse(url).hostname or url
                        raise AppError(
                            "unexpected_browser_target",
                            f"偵測到登入瀏覽器開啟非預期頁面（{host}），為保護會話已中止。",
                        )
                    host = (urlparse(url).hostname or "").lower()
                    path = urlparse(url).path or ""
                    ws_url = str(page.get("webSocketDebuggerUrl") or "")
                    if (
                        host == PRIMO_HOST
                        and path.startswith("/discovery/account")
                        and ws_url
                    ):
                        target_ws = ws_url
                        break
                if target_ws:
                    break
                time.sleep(1.0)

            if not target_ws:
                raise AppError(
                    "login_timeout",
                    "等候圖書館 Primo VE 登入逾時，請重試。",
                    hint="請在開啟的瀏覽器視窗輸入 CityU 學號與 URP 密碼完成登入。",
                )

            cookies: list[StoredCookie] = []
            verified = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise AppError("browser_closed", "瀏覽器在完成圖書館登入前已關閉。")
                try:
                    pages = _list_cdp_pages(port)
                except Exception:
                    pages = []
                for page in pages:
                    page_url = str(page.get("url") or "")
                    if not _is_allowed_library_tab(page_url):
                        host = urlparse(page_url).hostname or page_url
                        raise AppError(
                            "unexpected_browser_target",
                            f"偵測到登入瀏覽器開啟非預期頁面（{host}），為保護會話已中止。",
                        )
                try:
                    candidate_cookies = filter_allowed_cdp_cookies(
                        _cdp_get_cookies(target_ws),
                        allowed_hosts=LIBRARY_COOKIE_HOSTS,
                    )
                except Exception:
                    candidate_cookies = []
                if any(
                    c.domain.lstrip(".").lower() == PRIMO_HOST for c in candidate_cookies
                ) and _verify_primo_cookies(candidate_cookies):
                    cookies = candidate_cookies
                    verified = True
                    break
                time.sleep(1.0)
            if not verified:
                if any(c.domain.lstrip(".").lower() == PRIMO_HOST for c in cookies):
                    raise AppError(
                        "library_login_timeout",
                        "已取得 Primo Cookie，但尚未完成登入或會話驗證。",
                        hint="請在瀏覽器完成 CityU 登入後重試 `login-library`。",
                    )
                raise AppError(
                    "login_timeout",
                    "等候圖書館 Primo VE 登入或會話驗證逾時，請重試。",
                    hint="請在開啟的瀏覽器視窗輸入 CityU 學號與 URP 密碼完成登入。",
                )

            merged_holder: dict[str, SessionRecord] = {}

            def _merge_current(current: SessionRecord) -> SessionRecord:
                merged = merge_library_cookies(current, cookies)
                merged_holder["record"] = merged
                return merged

            if session_vault.update_cookies(_merge_current):
                return merged_holder["record"]
            try:
                existing = session_vault.load()
            except Exception:
                existing = None
            merged_record = merge_library_cookies(existing, cookies)
            session_vault.save(merged_record)
            return merged_record
        finally:
            if target_ws:
                _cdp_close_browser(_get_cdp_browser_ws(port), target_ws)
            _terminate_browser_tree(proc)
            if cleanup_profile:
                _cleanup_temp_dir(str(profile_dir))
