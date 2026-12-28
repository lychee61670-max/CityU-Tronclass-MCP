"""Local private HTTP setup UI (127.0.0.1 only) for CityU-Tronclass-MCP."""

from __future__ import annotations

import contextlib
import hmac
import html
import json
import logging
import secrets
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .auth import (
    LOGIN_LOCKOUT_SECONDS,
    LOGIN_MAX_FAILURES,
    KeycloakCasAuth,
    LoginAttemptLimiter,
)
from .browser_login import is_ephemeral_env, login_via_browser, maybe_warn_profile_risk
from .errors import AppError
from .http_client import TronClassHttpClient
from .library_login import (
    login_library_via_browser,
    save_preserving_library,
)
from .tronclass import TronClassClient
from .vault import SessionVault

logger = logging.getLogger(__name__)
CSRF_TOKEN_TTL_SECONDS = 600.0
MAX_ACTIVE_CSRF_TOKENS = 128


class CsrfTokenStore:
    """Issue per-page CSRF tokens with a bounded time-to-live."""

    def __init__(
        self,
        *,
        ttl_seconds: float = CSRF_TOKEN_TTL_SECONDS,
        max_tokens: int = MAX_ACTIVE_CSRF_TOKENS,
        clock: Any = time.monotonic,
    ) -> None:
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self.max_tokens = max(1, int(max_tokens))
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens: dict[str, float] = {}

    def _prune_locked(self, now: float) -> None:
        expired = [token for token, expires_at in self._tokens.items() if expires_at <= now]
        for token in expired:
            self._tokens.pop(token, None)

    def issue(self) -> str:
        now = self._clock()
        token = secrets.token_urlsafe(24)
        with self._lock:
            self._prune_locked(now)
            if len(self._tokens) >= self.max_tokens:
                oldest = min(self._tokens, key=self._tokens.get)
                self._tokens.pop(oldest, None)
            self._tokens[token] = now + self.ttl_seconds
        return token

    def validate(self, token: str) -> bool:
        if not token:
            return False
        now = self._clock()
        provided = token.encode("utf-8", errors="surrogatepass")
        with self._lock:
            self._prune_locked(now)
            for candidate in self._tokens:
                if hmac.compare_digest(candidate.encode("ascii"), provided):
                    return True
        return False

    def clear(self) -> None:
        """Revoke every issued CSRF token (used on logout)."""
        with self._lock:
            self._tokens.clear()


def _validate_local_headers(
    host_header: str,
    origin_header: str,
    *,
    expected_port: int,
    require_origin_match: bool = False,
) -> bool:
    """Validate Host and Origin headers to mitigate DNS rebinding and cross-site POSTs."""
    host = host_header.strip().lower()
    allowed_hosts = {
        f"127.0.0.1:{expected_port}",
        f"localhost:{expected_port}",
        "127.0.0.1",
        "localhost",
    }
    if host not in allowed_hosts:
        return False

    origin = origin_header.strip().lower()
    if origin:
        try:
            parsed = urlparse(origin)
            origin_username = parsed.username
            origin_password = parsed.password
            origin_hostname = parsed.hostname or ""
            origin_port = parsed.port
        except ValueError:
            return False
        if origin_username is not None or origin_password is not None:
            return False
        if parsed.scheme != "http" or origin_hostname not in {"127.0.0.1", "localhost"}:
            return False
        if parsed.path not in {"", "/"} or parsed.params or parsed.query or parsed.fragment:
            return False
        if (origin_port if origin_port is not None else 80) != expected_port:
            return False
    elif require_origin_match:
        return False
    return True


def _is_cross_site_fetch_site(header_value: str) -> bool:
    value = header_value.strip().lower()
    return bool(value) and value not in {"same-origin", "none"}


def _render_page(
    *,
    csrf_token: str,
    status: dict[str, Any],
    csp_nonce: str = "",
    setup_token: str = "",
) -> str:
    tronclass_connected = (
        bool(status.get("tronclass_session"))
        if "tronclass_session" in status
        else bool(status.get("logged_in"))
    )
    urp_connected = bool(status.get("urp_session"))
    library_connected = bool(status.get("library_session"))
    any_connected = tronclass_connected or urp_connected or library_connected
    hint = html.escape(str(status.get("account_hint") or "未設定"))
    method = html.escape(str(status.get("auth_method") or "-"))
    saved_at = html.escape(str(status.get("saved_at") or "-"))
    labels = {
        "unverified": "未驗證",
        "verified": "最近驗證成功",
        "invalid": "已失效，請重新登入",
        "expired": "已過期，請重新登入",
        "missing": "未登入",
    }
    badge = "有本機會話" if any_connected else "未登入"
    badge_cls = "ok" if any_connected else "warn"

    def campus_badge(state: str | None, active: bool) -> tuple[str, str]:
        text = labels.get(state or "", "未驗證" if active else "未登入")
        return ("ok" if state == "verified" else "warn", text)

    tronclass_badge = campus_badge(status.get("tronclass_state"), tronclass_connected)
    urp_badge = campus_badge(status.get("urp_state"), urp_connected)
    library_badge = (
        "ok" if library_connected else "warn",
        "本機已儲存" if library_connected else "未登入",
    )

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>CityU-Tronclass-MCP 本地私密設定</title>
  <style>
    :root {{
      --bg: #f6f7f9; --card: #ffffff; --ink: #17202a; --muted: #5d6d7e;
      --accent: #0f766e; --accent-hover: #0d5f59; --border: #dce1e7;
      --ok-bg: #e6f4ea; --ok-ink: #137333; --warn-bg: #fef7e0; --warn-ink: #b06000;
      --err-bg: #fce8e6; --err-ink: #c5221f;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; padding: 24px; background: var(--bg); color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", "Microsoft JhengHei", sans-serif;
    }}
    .wrap {{ max-width: 720px; margin: 0 auto; display: grid; gap: 16px; }}
    .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 20px; }}
    h1 {{ margin: 0 0 8px; font-size: 20px; }}
    h2 {{ margin: 0 0 12px; font-size: 16px; }}
    p {{ margin: 6px 0; color: var(--muted); line-height: 1.5; font-size: 14px; }}
    .badge {{ display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; }}
    .badge.ok {{ background: var(--ok-bg); color: var(--ok-ink); }}
    .badge.warn {{ background: var(--warn-bg); color: var(--warn-ink); }}
    .meta {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 8px; margin-top: 12px; font-size: 13px; }}
    .meta div {{ background: #f9fafb; padding: 8px 10px; border-radius: 8px; border: 1px solid var(--border); }}
    label {{ display: block; font-size: 13px; font-weight: 600; margin: 10px 0 4px; }}
    input, textarea {{
      width: 100%; padding: 9px 11px; border: 1px solid var(--border); border-radius: 8px;
      font-size: 14px; font-family: inherit;
    }}
    textarea {{ min-height: 84px; resize: vertical; font-family: Consolas, monospace; font-size: 12px; }}
    .row {{ display: flex; gap: 8px; flex-wrap: wrap; margin-top: 12px; }}
    button {{
      padding: 9px 14px; border: 0; border-radius: 8px; font-size: 14px; font-weight: 600;
      cursor: pointer; background: var(--accent); color: #fff;
    }}
    button:hover {{ background: var(--accent-hover); }}
    button:disabled {{ opacity: 0.6; cursor: wait; }}
    button.secondary {{ background: #edf1f5; color: var(--ink); }}
    button.danger {{ background: #fbe9e7; color: #b71c1c; }}
    .msg {{ margin-top: 12px; padding: 10px 12px; border-radius: 8px; font-size: 13px; display: none; }}
    .msg.ok {{ display: block; background: var(--ok-bg); color: var(--ok-ink); }}
    .msg.err {{ display: block; background: var(--err-bg); color: var(--err-ink); }}
    .notice {{ background: #fff8e1; border: 1px solid #ffe082; padding: 10px 12px; border-radius: 8px; font-size: 13px; color: #6d4c00; margin-bottom: 10px; }}
    code {{ background: #f1f3f5; padding: 2px 5px; border-radius: 4px; font-size: 12px; }}
    summary {{ cursor: pointer; font-weight: 600; font-size: 15px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <h1>CityU-Tronclass-MCP 本地私密設定 <span id="status-badge" class="badge {badge_cls}">{badge}</span></h1>
      <div class="row" id="session-badges">
        <span id="tronclass-badge" class="badge {tronclass_badge[0]}">TronClass：{tronclass_badge[1]}</span>
        <span id="urp-badge" class="badge {urp_badge[0]}">URP：{urp_badge[1]}</span>
        <span id="library-badge" class="badge {library_badge[0]}">圖書館：{library_badge[1]}</span>
      </div>
      <p>此頁面僅在本機 <code>127.0.0.1</code> 運行。帳號密碼與 Cookie 不會經過 AI Agent，僅在本地驗證並加密儲存會話。</p>
      <div class="meta">
        <div>帳號提示：<strong id="hint">{hint}</strong></div>
        <div>登入方式：<strong id="method">{method}</strong></div>
        <div>儲存時間：<strong id="saved_at">{saved_at}</strong></div>
      </div>
      <div class="row">
        <button id="verify-btn" type="button" class="secondary">驗證 TronClass 會話</button>
        <button id="logout-btn" type="button" class="danger">清除本地會話與金鑰</button>
      </div>
      <div id="global-msg" class="msg"></div>
    </div>

    <div class="card">
      <h2>方式一（推薦）：一鍵瀏覽器登入（微軟 SSO + Authenticator）</h2>
      <p>點擊下方按鈕會開啟專用 Edge / Chrome 登入視窗並開啟學校登入頁；登入配置會保存在本機私有目錄以記住微軟 SSO，減少重複驗證（配置內含微軟 SSO 會話，只靠系統帳號權限與瀏覽器保護，保護強度低於 Fernet／Keyring 加密的 session.enc；共用電腦請改用 CLI `login-browser --ephemeral` 或設定 CITYU_TRONCLASS_MCP_EPHEMERAL=1）。請在該視窗完成微軟帳號與 Authenticator 驗證；登入成功後視窗會自動關閉，並加密儲存會話。執行 logout 會一併清除專用登入配置。</p>
      <div class="row">
        <button id="browser-btn" type="button">啟動瀏覽器完成微軟 SSO 登入</button>
      </div>
      <div id="browser-msg" class="msg"></div>
    </div>

    <div class="card">
      <h2>圖書館個人帳戶（Primo VE）</h2>
      <p>如需查詢借閱、罰款或續借，可使用本機瀏覽器登入圖書館個人帳戶；Cookie 會併入同一個加密會話。</p>
      <div class="row">
        <button id="library-btn" type="button" class="secondary">登入圖書館個人帳戶</button>
      </div>
      <div id="library-msg" class="msg"></div>
    </div>

    <div class="card">
      <h2>方式二：瀏覽器 Cookie 手動匯入</h2>
      <p>若你已在 Edge / Chrome 登入 <code>tronclass.cityu.edu.mo</code>，可按 F12 打開 Network，複製任一 <code>/api/</code> 請求標頭中的 <code>Cookie</code> 值貼到下方。</p>
      <form id="cookie-form" method="post" action="/api/import-cookie">
        <label for="cookie_header">瀏覽器 Cookie 字串</label>
        <textarea id="cookie_header" name="cookie_header" placeholder="session=...; ..." required></textarea>
        <div class="row"><button type="submit">驗證並儲存 Cookie</button></div>
      </form>
      <div id="cookie-msg" class="msg"></div>
    </div>

    <div class="card">
      <details>
        <summary>方式三（僅限舊版／特殊帳號）：Keycloak 帳號密碼登入</summary>
        <div class="notice" style="margin-top: 12px;">
          澳門城市大學學生目前全面使用「微軟統一身份認證 + Authenticator」。若你的帳號已遷移至微軟 SSO，請勿在此反覆輸入密碼，以免觸發短期「帳戶已停用」鎖定。
        </div>
        <form id="password-form" method="post" action="/api/login">
          <label for="username">學號 / 帳號</label>
          <input id="username" name="username" autocomplete="username" required />
          <label for="password">密碼</label>
          <input id="password" name="password" type="password" autocomplete="current-password" required />
          <div class="row"><button type="submit" class="secondary">嘗試 Keycloak 登入</button></div>
        </form>
        <div id="pw-msg" class="msg"></div>
      </details>
    </div>
  </div>

  <script nonce="{csp_nonce}">
    const CSRF = {json.dumps(csrf_token)};
    let CSRF_TOKEN = CSRF;
    let SETUP_TOKEN = "";
    let SETUP_LOCKED = false;
    const REOPEN_SETUP_HINT = "請重新開啟終端機列印的 #token=... 設定連結。";
    function showMsg(id, ok, text) {{
      const el = document.getElementById(id);
      el.className = "msg " + (ok ? "ok" : "err");
      el.textContent = text;
    }}
    function lockSetupActions(message, ok = false) {{
      SETUP_LOCKED = true;
      SETUP_TOKEN = "";
      CSRF_TOKEN = "";
      document.querySelectorAll("button, input, textarea").forEach((el) => {{
        el.disabled = true;
      }});
      showMsg("global-msg", ok, message);
    }}
    const sessionLabels = {json.dumps(labels, ensure_ascii=False)};
    function setSessionBadge(id, label, active, state) {{
      const el = document.getElementById(id);
      const ready = state === "verified" || (id === "library-badge" && active);
      el.className = "badge " + (ready ? "ok" : "warn");
      const local = id === "library-badge" ? "本機已儲存" : "未驗證";
      el.textContent = label + "：" + (sessionLabels[state] || (active ? local : "未登入"));
    }}
    function refreshMeta(st) {{
      const data = st || {{}};
      const tronclassActive = Object.prototype.hasOwnProperty.call(data, "tronclass_session")
        ? Boolean(data.tronclass_session)
        : Boolean(data.logged_in);
      const urpActive = Boolean(data.urp_session);
      const libraryActive = Boolean(data.library_session);
      const anyActive = tronclassActive || urpActive || libraryActive;
      const badge = document.getElementById("status-badge");
      badge.className = "badge " + (anyActive ? "ok" : "warn");
      badge.textContent = anyActive ? "有本機會話" : "未登入";
      setSessionBadge("tronclass-badge", "TronClass", tronclassActive, data.tronclass_state);
      setSessionBadge("urp-badge", "URP", urpActive, data.urp_state);
      setSessionBadge("library-badge", "圖書館", libraryActive);
      document.getElementById("hint").textContent = data.account_hint || "未設定";
      document.getElementById("method").textContent = data.auth_method || "-";
      document.getElementById("saved_at").textContent = data.saved_at || "-";
    }}
    async function postForm(url, data) {{
      if (SETUP_LOCKED) {{
        return {{ ok: false, error: {{ message: REOPEN_SETUP_HINT }} }};
      }}
      const payload = Object.assign({{}}, data);
      if (CSRF_TOKEN && !payload.csrf_token) payload.csrf_token = CSRF_TOKEN;
      const headers = {{ "Content-Type": "application/x-www-form-urlencoded" }};
      if (SETUP_TOKEN) headers["X-Setup-Token"] = SETUP_TOKEN;
      const body = new URLSearchParams(payload);
      const res = await fetch(url, {{
        method: "POST",
        credentials: "same-origin",
        headers,
        body
      }});
      let result;
      try {{
        result = await res.json();
      }} catch (_err) {{
        result = {{ ok: false, error: {{ message: "本地伺服器回應無效，" + REOPEN_SETUP_HINT }} }};
      }}
      if (
        res.status === 403 &&
        (result?.error?.code === "csrf_invalid" ||
          result?.error?.message === "Invalid setup token")
      ) {{
        lockSetupActions(
          result?.error?.code === "csrf_invalid"
            ? (result.error.message || ("CSRF token 無效或已過期，" + REOPEN_SETUP_HINT))
            : ("本地設定授權已失效，" + REOPEN_SETUP_HINT)
        );
      }}
      return result;
    }}
    (async function bootstrapFragmentToken() {{
      const hash = window.location.hash || "";
      if (!hash.startsWith("#token=")) {{
        if (!CSRF_TOKEN) {{
          lockSetupActions("此頁面尚未完成授權或授權已失效，" + REOPEN_SETUP_HINT);
        }}
        return;
      }}
      let rawToken = "";
      try {{
        rawToken = decodeURIComponent(hash.slice(7));
      }} catch (_err) {{
        rawToken = "";
      }}
      history.replaceState(null, "", window.location.pathname);
      if (!rawToken) {{
        lockSetupActions("授權連結無效，" + REOPEN_SETUP_HINT);
        return;
      }}
      SETUP_TOKEN = rawToken;
      try {{
        const res = await postForm("/api/session-auth", {{}});
        if (res.ok) {{
          if (res.csrf_token) CSRF_TOKEN = res.csrf_token;
          if (res.status) refreshMeta(res.status);
          if (!CSRF_TOKEN) {{
            lockSetupActions("本地設定授權握手未取得有效權杖，" + REOPEN_SETUP_HINT);
          }}
        }} else {{
          lockSetupActions("本地設定授權無效或已過期，" + REOPEN_SETUP_HINT);
        }}
      }} catch (_err) {{
        lockSetupActions("無法完成本地授權握手，" + REOPEN_SETUP_HINT);
      }}
    }})();
    async function startBrowserLogin() {{
      const btn = document.getElementById("browser-btn");
      btn.disabled = true;
      showMsg("browser-msg", true, "已啟動瀏覽器視窗，請在彈出視窗點擊「統一身份認證登入」並完成 Authenticator 驗證…");
      try {{
        const res = await postForm("/api/login-browser", {{}});
        showMsg("browser-msg", res.ok, res.ok ? "微軟 SSO 登入成功，會話已加密儲存！" : (res.error?.message || "登入失敗"));
        if (res.status) refreshMeta(res.status);
      }} catch (err) {{
        showMsg("browser-msg", false, "請求失敗：" + err);
      }} finally {{
        if (!SETUP_LOCKED) btn.disabled = false;
      }}
    }}
    async function submitPassword(e) {{
      e.preventDefault();
      const username = document.getElementById("username").value;
      const password = document.getElementById("password").value;
      try {{
        const res = await postForm("/api/login", {{ username, password }});
        showMsg("pw-msg", res.ok, res.ok ? "登入成功，會話已加密儲存！" : (res.error?.message || "登入失敗"));
        if (res.status) refreshMeta(res.status);
      }} catch (err) {{
        showMsg("pw-msg", false, "請求失敗：" + err);
      }} finally {{
        document.getElementById("password").value = "";
      }}
    }}
    async function startLibraryLogin() {{
      const btn = document.getElementById("library-btn");
      btn.disabled = true;
      showMsg("library-msg", true, "已啟動圖書館登入視窗，請完成 CityU 登入…");
      try {{
        const res = await postForm("/api/login-library", {{}});
        showMsg("library-msg", res.ok, res.ok ? "圖書館個人帳戶登入成功，會話已加密儲存！" : (res.error?.message || "登入失敗"));
        if (res.status) refreshMeta(res.status);
      }} catch (err) {{
        showMsg("library-msg", false, "請求失敗：" + err);
      }} finally {{
        if (!SETUP_LOCKED) btn.disabled = false;
      }}
    }}
    async function submitCookie(e) {{
      e.preventDefault();
      const cookie_header = document.getElementById("cookie_header").value;
      try {{
        const res = await postForm("/api/import-cookie", {{ cookie_header }});
        showMsg("cookie-msg", res.ok, res.ok ? "Cookie 驗證成功並已加密儲存！" : (res.error?.message || "驗證失敗"));
        if (res.status) refreshMeta(res.status);
      }} catch (err) {{
        showMsg("cookie-msg", false, "請求失敗：" + err);
      }} finally {{
        document.getElementById("cookie_header").value = "";
      }}
    }}
    async function verifySession() {{
      const res = await postForm("/api/verify", {{}});
      showMsg("global-msg", res.ok, res.ok ? ("TronClass 會話有效！學期數量：" + res.semester_count) : (res.error?.message || "驗證失敗"));
      if (res.status) refreshMeta(res.status);
    }}
    async function logoutSession() {{
      const res = await postForm("/api/logout", {{}});
      const anyActive = Boolean(
        res.status && (
          res.status.logged_in
          || res.status.tronclass_session
          || res.status.urp_session
          || res.status.library_session
        )
      );
      const loggedOut = res.ok || (res.status && !anyActive);
      if (loggedOut) {{
        document.getElementById("password").value = "";
        document.getElementById("cookie_header").value = "";
      }}
      if (res.status) refreshMeta(res.status);
      if (res.ok) {{
        lockSetupActions(
          "已清除本地加密會話與金鑰。請重新開啟終端機列印的 #token=... 設定連結以繼續使用設定頁。",
          true
        );
      }} else if (loggedOut && res.status) {{
        lockSetupActions(
          (res.error?.message || "清除本地會話時發生錯誤。") + " " + REOPEN_SETUP_HINT
        );
      }} else if (!SETUP_LOCKED) {{
        showMsg("global-msg", false, res.error?.message || "清除失敗");
      }}
    }}
    document.getElementById("verify-btn").addEventListener("click", verifySession);
    document.getElementById("logout-btn").addEventListener("click", logoutSession);
    document.getElementById("browser-btn").addEventListener("click", startBrowserLogin);
    document.getElementById("library-btn").addEventListener("click", startLibraryLogin);
    document.getElementById("cookie-form").addEventListener("submit", submitCookie);
    document.getElementById("password-form").addEventListener("submit", submitPassword);
  </script>
</body>
</html>"""


def _make_setup_server(
    *,
    vault: SessionVault | None = None,
    auth: KeycloakCasAuth | None = None,
    port: int = 0,
    csrf_store: CsrfTokenStore | None = None,
    login_limiter: LoginAttemptLimiter | None = None,
    setup_token: str = "",
) -> ThreadingHTTPServer:
    """Build the local-only setup HTTP server without starting its event loop."""
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise AppError(
            "invalid_port",
            "Setup --port 必須介於 0 到 65535。",
            hint="請傳入有效埠號，例如 `--port 0` 或 `--port 8765`。",
        )
    session_vault = vault or SessionVault()
    login_attempts = login_limiter or LoginAttemptLimiter(
        max_failures=LOGIN_MAX_FAILURES,
        lockout_seconds=LOGIN_LOCKOUT_SECONDS,
    )
    if auth is None:
        cas_auth: Any = KeycloakCasAuth(login_limiter=login_attempts)
    else:
        cas_auth = auth
        if isinstance(cas_auth, KeycloakCasAuth) and login_limiter is not None:
            cas_auth.login_limiter = login_attempts
    csrf_tokens = csrf_store or CsrfTokenStore()
    effective_setup_token = setup_token.strip() or secrets.token_urlsafe(24)

    def _save_preserving_library(
        record: Any,
        *,
        expected_logout_epoch: str | None = None,
    ) -> Any:
        return save_preserving_library(
            session_vault,
            record,
            expected_logout_epoch=expected_logout_epoch,
        )

    def _setup_token_ok(provided: str) -> bool:
        if not provided:
            return False
        return secrets.compare_digest(
            provided.encode("utf-8"),
            effective_setup_token.encode("utf-8"),
        )

    def _safe_status() -> dict[str, Any]:
        try:
            return session_vault.status(include_local_path=False)
        except Exception as exc:
            logger.warning("Failed to read setup session status: %s", type(exc).__name__)
            return {
                "logged_in": False,
                "tronclass_session": False,
                "auth_method": None,
                "account_hint": "",
                "saved_at": None,
                "cookie_count": 0,
                "urp_session": False,
                "urp_warning": "",
                "library_session": False,
                "error": {"code": "vault_unavailable", "message": "無法讀取本地會話狀態。"},
            }

    state_lock = threading.RLock()
    logout_state = {"epoch": 0}

    def _persistent_epoch() -> str:
        marker_fn = getattr(session_vault, "logout_epoch", None)
        if not callable(marker_fn):
            return ""
        try:
            return str(marker_fn())
        except Exception:
            return ""

    def _current_epoch() -> tuple[int, str]:
        with state_lock:
            memory_epoch = int(logout_state["epoch"])
        return memory_epoch, _persistent_epoch()

    def _commit_login(
        epoch: tuple[int, str],
        record: Any = None,
        merger: Any | None = None,
        *,
        expected_logout_epoch: str | None = None,
    ) -> Any:
        with state_lock:
            locked = getattr(session_vault, "_locked", None)
            lock_context = locked() if callable(locked) else contextlib.nullcontext()
            with lock_context:
                if (
                    int(logout_state["epoch"]) != epoch[0]
                    or _persistent_epoch() != epoch[1]
                ):
                    raise AppError(
                        "login_superseded",
                        "登出後已忽略先前的登入結果，請重新登入。",
                    )
                if merger is not None:
                    if hasattr(session_vault, "merge_and_save"):
                        return session_vault.merge_and_save(
                            merger,
                            expected_logout_epoch=expected_logout_epoch,
                        )
                    return _save_preserving_library(
                        merger(None),
                        expected_logout_epoch=expected_logout_epoch,
                    )
                return _save_preserving_library(
                    record,
                    expected_logout_epoch=expected_logout_epoch,
                )

    class Handler(BaseHTTPRequestHandler):
        timeout = 15

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(
            self,
            payload: dict[str, Any],
            code: int = 200,
            *,
            headers: dict[str, str] | None = None,
        ) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
                return

        def do_GET(self) -> None:  # noqa: N802
            expected_port = int(self.server.server_address[1])
            if not _validate_local_headers(
                self.headers.get("Host", ""),
                self.headers.get("Origin", ""),
                expected_port=expected_port,
            ):
                self.send_error(HTTPStatus.FORBIDDEN, "Disallowed Host or Origin")
                return
            if _is_cross_site_fetch_site(self.headers.get("Sec-Fetch-Site", "")):
                self.send_error(HTTPStatus.FORBIDDEN, "Cross-site GET is not allowed")
                return
            try:
                parsed = urlparse(self.path)
            except ValueError:
                self.send_error(HTTPStatus.BAD_REQUEST, "Malformed request target")
                return
            if parsed.path != "/":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            if "token" in parse_qs(parsed.query):
                self.send_error(
                    HTTPStatus.FORBIDDEN,
                    "URL query token is disabled; open the #token=... fragment URL printed in terminal",
                )
                return
            setup_authed = _setup_token_ok((self.headers.get("X-Setup-Token") or "").strip())
            csp_nonce = secrets.token_urlsafe(16)
            csrf_token = csrf_tokens.issue() if setup_authed else ""
            initial_status = _safe_status() if setup_authed else {"logged_in": False}
            body = _render_page(
                csrf_token=csrf_token,
                status=initial_status,
                csp_nonce=csp_nonce,
            ).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'none'; script-src 'nonce-{csp_nonce}'; style-src 'unsafe-inline'; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            expected_port = int(self.server.server_address[1])
            if not _validate_local_headers(
                self.headers.get("Host", ""),
                self.headers.get("Origin", ""),
                expected_port=expected_port,
                require_origin_match=True,
            ):
                self._send_json({"ok": False, "error": {"message": "Disallowed Host or Origin"}}, code=403)
                return
            if _is_cross_site_fetch_site(self.headers.get("Sec-Fetch-Site", "")):
                self._send_json({"ok": False, "error": {"message": "Cross-site request is not allowed"}}, code=403)
                return

            raw_len = (self.headers.get("Content-Length") or "0").strip()
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json({"ok": False, "error": {"message": "Invalid Content-Length"}}, code=400)
                return
            if length < 0:
                self._send_json({"ok": False, "error": {"message": "Invalid Content-Length"}}, code=400)
                return
            if length > 65536:
                self._send_json({"ok": False, "error": {"message": "Request too large"}}, code=413)
                return

            raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
            form = {k: v[0] for k, v in parse_qs(raw_body, keep_blank_values=True).items()}
            provided_setup_token = (
                (self.headers.get("X-Setup-Token") or "").strip()
                or form.get("setup_token", "")
            )
            if self.path == "/api/session-auth":
                if not _setup_token_ok(provided_setup_token):
                    self._send_json({"ok": False, "error": {"message": "Invalid setup token"}}, code=403)
                    return
                csrf_token = csrf_tokens.issue()
                self._send_json(
                    {
                        "ok": True,
                        "csrf_token": csrf_token,
                        "status": _safe_status(),
                    }
                )
                return
            if not csrf_tokens.validate(form.get("csrf_token", "")):
                self._send_json(
                    {
                        "ok": False,
                        "error": {
                            "code": "csrf_invalid",
                            "message": "CSRF token 無效或已過期，請重新開啟終端機列印的 #token=... 設定連結。",
                        },
                    },
                    code=403,
                )
                return
            if not _setup_token_ok(provided_setup_token):
                self._send_json({"ok": False, "error": {"message": "Invalid setup token"}}, code=403)
                return

            try:
                if self.path == "/api/login-browser":
                    epoch = _current_epoch()
                    ephemeral = is_ephemeral_env()
                    vault_paths = getattr(session_vault, "paths", None)
                    maybe_warn_profile_risk(ephemeral=ephemeral, paths=vault_paths)
                    record = login_via_browser(ephemeral=ephemeral, paths=vault_paths)
                    _commit_login(epoch, record)
                    self._send_json({"ok": True, "status": _safe_status()})
                    return
                if self.path == "/api/login-library":
                    epoch = _current_epoch()
                    ephemeral = is_ephemeral_env()
                    vault_paths = getattr(session_vault, "paths", None)
                    maybe_warn_profile_risk(ephemeral=ephemeral, paths=vault_paths)

                    def _commit_library_login(
                        merger: Any,
                        *,
                        expected_logout_epoch: str | None = None,
                    ) -> Any:
                        return _commit_login(
                            epoch,
                            merger=merger,
                            expected_logout_epoch=expected_logout_epoch,
                        )

                    login_library_via_browser(
                        ephemeral=ephemeral,
                        paths=vault_paths,
                        vault=session_vault,
                        commit=_commit_library_login,
                    )
                    self._send_json({"ok": True, "status": _safe_status()})
                    return
                if self.path == "/api/login":
                    epoch = _current_epoch()
                    try:
                        record = cas_auth.login_with_password(form.get("username", ""), form.get("password", ""))
                    except AppError as exc:
                        if exc.code == "too_many_attempts":
                            retry_after_fn = getattr(cas_auth, "login_retry_after_seconds", None)
                            retry_after = int(retry_after_fn()) if callable(retry_after_fn) else 0
                            headers = (
                                {"Retry-After": str(max(1, retry_after))}
                                if retry_after > 0
                                else None
                            )
                            self._send_json(
                                {
                                    **exc.to_result(),
                                    "status": _safe_status(),
                                },
                                code=429,
                                headers=headers,
                            )
                            return
                        raise
                    _commit_login(epoch, record)
                    self._send_json({"ok": True, "status": _safe_status()})
                    return
                if self.path == "/api/import-cookie":
                    epoch = _current_epoch()
                    record = cas_auth.import_cookie_header(form.get("cookie_header", ""), verify=True)
                    _commit_login(epoch, record)
                    self._send_json({"ok": True, "status": _safe_status()})
                    return
                if self.path == "/api/verify":
                    client = TronClassClient(TronClassHttpClient(session_vault))
                    verified = client.verify_session()
                    self._send_json(
                        {
                            "ok": True,
                            "semester_count": verified["semester_count"],
                            "status": verified,
                        }
                    )
                    return
                if self.path == "/api/logout":
                    with state_lock:
                        try:
                            session_vault.clear()
                        except AppError:
                            paths_obj = getattr(session_vault, "paths", None)
                            session_file = getattr(paths_obj, "session_file", None)
                            try:
                                session_exists = bool(
                                    session_file is not None and session_file.exists()
                                )
                            except OSError:
                                session_exists = True
                            if not session_exists:
                                logout_state["epoch"] = int(logout_state["epoch"]) + 1
                                csrf_tokens.clear()
                            raise
                        logout_state["epoch"] = int(logout_state["epoch"]) + 1
                        csrf_tokens.clear()
                    self._send_json({"ok": True, "status": _safe_status()})
                    return
                self._send_json({"ok": False, "error": {"message": "Unknown endpoint"}}, code=404)
            except AppError as exc:
                self._send_json(
                    {**exc.to_result(), "status": _safe_status()},
                    code=400,
                )
            except Exception as exc:
                logger.warning("Setup endpoint %s failed unexpectedly: %s", self.path, type(exc).__name__)
                self._send_json(
                    {
                        "ok": False,
                        "error": {"code": "internal_error", "message": "操作失敗，請查看終端日誌或重試。"},
                        "status": _safe_status(),
                    },
                    code=500,
                )

    http_srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    http_srv.setup_token = effective_setup_token  # type: ignore[attr-defined]
    return http_srv


def run_setup_server(
    *,
    vault: SessionVault | None = None,
    auth: KeycloakCasAuth | None = None,
    port: int = 0,
    open_browser: bool = True,
) -> None:
    """Start a local-only setup HTTP server on 127.0.0.1."""
    setup_token = secrets.token_urlsafe(24)
    server = _make_setup_server(vault=vault, auth=auth, port=port, setup_token=setup_token)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/#token={setup_token}"
    print(f"CityU-Tronclass-MCP 本地私密設定頁已啟動：{url}")
    print("請在瀏覽器完成登入；按 Ctrl+C 可結束設定伺服器。")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n設定伺服器已關閉。")
    finally:
        server.server_close()
