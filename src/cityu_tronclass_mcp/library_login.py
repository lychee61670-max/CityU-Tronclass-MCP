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
    _is_allowed_cdp_tab_url,
    _list_cdp_pages,
    _pick_free_port,
    _prepare_browser_profile,
    _terminate_browser_tree,
    filter_allowed_cdp_cookies,
    find_system_browser,
)
from .config import (
    ALLOWED_SESSION_COOKIE_HOSTS,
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
from .http_client import (
    get_shared_circuit_breaker,
    get_shared_rate_limiter,
    request_get_with_retry,
)
from .vault import SessionRecord, SessionVault, StoredCookie, new_login_lineage_id

PRIMO_ACCOUNT_URL = (
    f"https://{PRIMO_HOST}/discovery/account?vid={PRIMO_VID}&lang=zh_TW"
)
LIBRARY_COOKIE_HOSTS = frozenset({PRIMO_HOST, LIBRARY_CAS_HOST})
PERSISTED_LIBRARY_HOSTS = frozenset({PRIMO_HOST})
LIBRARY_VERIFY_RETRY_SECONDS = 5.0


def merge_library_cookies(
    existing: SessionRecord | None,
    new_cookies: list[StoredCookie],
) -> SessionRecord:
    """Merge newly captured Primo VE cookies into the existing encrypted session record."""
    merged: dict[tuple[str, str, str], StoredCookie] = {}
    if existing is not None:
        for cookie in existing.cookies:
            domain = (cookie.domain or "").lstrip(".").lower()
            # Remove every old Primo/CAS cookie before adding the new login set.
            if domain in LIBRARY_COOKIE_HOSTS:
                continue
            key = (cookie.name, domain, cookie.path or "/")
            merged[key] = cookie.model_copy(update={"domain": domain or cookie.domain})
    for cookie in new_cookies:
        if not cookie.name or not cookie.value:
            continue
        domain = (cookie.domain or "").lstrip(".").lower()
        if domain not in PERSISTED_LIBRARY_HOSTS:
            continue
        key = (cookie.name, domain, cookie.path or "/")
        merged[key] = cookie.model_copy(update={"domain": domain})

    if existing is None:
        return SessionRecord(
            cookies=list(merged.values()),
            auth_method="browser_sso",
            account_hint="",
            base_url=BASE_URL,
            login_lineage_id=new_login_lineage_id(),
        )
    return existing.model_copy(update={"cookies": list(merged.values())})


def _sanitize_session_cookies(record: SessionRecord) -> SessionRecord:
    now = time.time()
    deduped: dict[tuple[str, str, str], StoredCookie] = {}
    for cookie in record.cookies:
        name = str(cookie.name or "").strip()
        value = str(cookie.value or "")
        domain = (cookie.domain or "").lstrip(".").lower()
        if not name or not value or domain not in ALLOWED_SESSION_COOKIE_HOSTS:
            continue
        if cookie.expires is not None and cookie.expires <= now:
            continue
        path = cookie.path or "/"
        deduped[(name, domain, path)] = cookie.model_copy(
            update={"name": name, "domain": domain, "path": path}
        )
    return record.model_copy(update={"cookies": list(deduped.values())})


def _merge_preserving_existing_library(
    existing: SessionRecord | None,
    record: SessionRecord,
) -> SessionRecord:
    incoming = _sanitize_session_cookies(record)
    if not incoming.cookies:
        raise AppError(
            "invalid_session_bundle",
            "沒有有效且未過期的 Cookie 可儲存，已保留原有會話。",
        )
    if not incoming.login_lineage_id.strip():
        incoming = incoming.model_copy(update={"login_lineage_id": new_login_lineage_id()})
    if existing is None:
        return incoming
    now = time.time()
    incoming_has_primo = any(
        (cookie.domain or "").lstrip(".").lower() == PRIMO_HOST
        and (cookie.expires is None or cookie.expires > now)
        for cookie in incoming.cookies
        if cookie.name and cookie.value
    )
    if incoming_has_primo:
        # A new import/login already carries newer Primo cookies; old local ones must not win.
        return incoming
    library_cookies = [
        cookie
        for cookie in existing.cookies
        if (cookie.domain or "").lstrip(".").lower() in PERSISTED_LIBRARY_HOSTS
        and cookie.name
        and cookie.value
        and (cookie.expires is None or cookie.expires > now)
    ]
    if not library_cookies:
        return incoming
    existing_key = (existing.account_key or "").strip()
    incoming_key = (incoming.account_key or "").strip()
    # Only inherit library cookies when exact hashed account identity is proven.
    # Masked hints collide and identity-less legacy records cannot be trusted.
    same_account = bool(existing_key and incoming_key and existing_key == incoming_key)
    if not same_account:
        # Never carry another student's library session into a different account.
        return incoming
    return merge_library_cookies(incoming, library_cookies)


def attach_existing_library_cookies(
    vault: SessionVault,
    record: SessionRecord,
) -> SessionRecord:
    """Keep previously captured Primo VE cookies when refreshing TronClass/URP login."""
    try:
        existing = vault.load()
    except Exception:
        # A damaged/old vault must not abort an otherwise successful fresh browser login.
        return record
    return _merge_preserving_existing_library(existing, record)


def save_preserving_library(vault: SessionVault, record: SessionRecord) -> SessionRecord:
    """Atomically preserve existing Primo VE cookies while saving a refreshed session."""
    if hasattr(vault, "merge_and_save"):
        return vault.merge_and_save(lambda existing: _merge_preserving_existing_library(existing, record))
    merged = attach_existing_library_cookies(vault, record)
    vault.save(merged)
    return merged


def _is_allowed_library_tab(url: str) -> bool:
    return _is_allowed_cdp_tab_url(url)


def _verify_primo_cookies(cookies: list[StoredCookie]) -> bool:
    """Confirm the captured Primo cookies access the private account, not an anonymous session."""
    now = time.time()
    primo_cookies = [
        c
        for c in cookies
        if c.domain.lstrip(".").lower() == PRIMO_HOST
        and c.name
        and c.value
        and (c.expires is None or c.expires > now)
    ]
    if not primo_cookies:
        return False
    jar = httpx.Cookies()
    for c in primo_cookies:
        jar.set(c.name, c.value, domain=c.domain.lstrip("."), path=c.path or "/")
    url = f"https://{PRIMO_HOST}/primaws/rest/priv/myaccount/counters"
    rate_limiter = get_shared_rate_limiter(PRIMO_HOST, rpm=30)
    circuit_breaker = get_shared_circuit_breaker(PRIMO_HOST)
    try:
        with httpx.Client(
            cookies=jar,
            headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
            timeout=10.0,
            follow_redirects=False,
            verify=build_ssl_context(),
            trust_env=False,
        ) as client:
            resp = request_get_with_retry(
                client,
                url,
                params={"vid": PRIMO_VID, "lang": "zh_TW"},
                rate_limiter=rate_limiter,
                circuit_breaker=circuit_breaker,
                max_retries=0,
            )
    except (httpx.HTTPError, AppError):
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


def _select_library_page_ws(pages: list[dict[str, object]]) -> tuple[str, bool]:
    """Return `(best_page_ws, on_primo_page)` across open CDP page targets."""
    primo_account_ws = ""
    primo_any_ws = ""
    fallback_ws = ""
    on_primo_page = False
    for page in pages:
        url = str(page.get("url") or "")
        ws_url = str(page.get("webSocketDebuggerUrl") or "")
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path or ""
        if host == PRIMO_HOST:
            on_primo_page = True
            if ws_url and path.startswith("/discovery/account") and not primo_account_ws:
                primo_account_ws = ws_url
            elif ws_url and not primo_any_ws:
                primo_any_ws = ws_url
        elif ws_url and not fallback_ws:
            fallback_ws = ws_url
    return primo_account_ws or primo_any_ws or fallback_ws, on_primo_page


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
    latest_page_ws = ""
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
                "--disable-restore-session-state",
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
            verified_cookies: list[StoredCookie] = []
            last_primo_cookies: list[StoredCookie] = []
            last_attempt_fp: tuple[tuple[str, str, str], ...] | None = None
            last_attempt_at = 0.0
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

                page_ws, on_primo_page = _select_library_page_ws(pages)
                if page_ws:
                    latest_page_ws = page_ws
                browser_ws = _get_cdp_browser_ws(port)

                raw_cookies: list[dict[str, object]] = []
                for ws_candidate in (browser_ws, latest_page_ws):
                    if not ws_candidate:
                        continue
                    try:
                        fetched = _cdp_get_cookies(ws_candidate)
                        if fetched:
                            raw_cookies = fetched
                            break
                    except Exception:
                        continue

                candidate_cookies = filter_allowed_cdp_cookies(
                    raw_cookies,
                    allowed_hosts=PERSISTED_LIBRARY_HOSTS,
                )
                if candidate_cookies:
                    last_primo_cookies = candidate_cookies

                cookie_fp = tuple(
                    sorted((c.name, c.value, c.path) for c in candidate_cookies)
                )
                if candidate_cookies and on_primo_page:
                    now_mono = time.monotonic()
                    retry_ready = (
                        cookie_fp != last_attempt_fp
                        or (now_mono - last_attempt_at) >= LIBRARY_VERIFY_RETRY_SECONDS
                    )
                    if retry_ready:
                        last_attempt_fp = cookie_fp
                        last_attempt_at = now_mono
                        if _verify_primo_cookies(candidate_cookies):
                            verified_cookies = candidate_cookies
                            verified = True
                            break
                time.sleep(1.0)

            if not verified:
                if last_primo_cookies:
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

            def _merge_login(existing: SessionRecord | None) -> SessionRecord:
                merged = merge_library_cookies(existing, verified_cookies)
                return merged.model_copy(update={"login_lineage_id": new_login_lineage_id()})

            return session_vault.merge_and_save(_merge_login)
        finally:
            _cdp_close_browser(_get_cdp_browser_ws(port), latest_page_ws)
            _terminate_browser_tree(proc)
            if cleanup_profile:
                _cleanup_temp_dir(str(profile_dir))
