"""Short-lived, single-use courseware download links for working agents."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import sys
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from .config import ALLOWED_AUTH_HOSTS
from .errors import AppError
from .http_client import TronClassHttpClient, build_valid_cookies, stream_download_verified
from .materials import (
    CD_FILENAME_RE,
    MAX_MATERIAL_BYTES,
    _safe_filename,
    download_upload_to_temp,
    require_downloadable_upload,
    upload_lock,
)
from .tronclass import TronClassClient
from .vault import SessionVault

DEFAULT_DOWNLOAD_TICKET_TTL_SECONDS = 120
MAX_PENDING_DOWNLOAD_TICKETS = 128
ORPHAN_AGENT_DOWNLOAD_MAX_AGE_SECONDS = 600
DEFAULT_LOCAL_DOWNLOAD_MAX_REQUESTS = 60
DEFAULT_LOCAL_DOWNLOAD_RATE_WINDOW_SECONDS = 10.0
AGENT_ORPHAN_UPLOAD_RE = re.compile(r"^\.agent_(\d+)_.*\.part$")
EMPTY_TOKEN_DIGEST = b"\x00" * hashlib.sha256().digest_size
_DOWNLOAD_BROKERS: weakref.WeakKeyDictionary[Any, DownloadLinkBroker] = weakref.WeakKeyDictionary()


@dataclass(frozen=True)
class DownloadTicket:
    upload_id: int
    course_id: int
    filename: str
    expires_at: float
    token_digest: bytes
    external_url: str = ""
    allowed_hosts: frozenset[str] = frozenset()
    use_auth_cookies: bool = False


@dataclass(frozen=True)
class PreparedDownload:
    path: Path
    filename: str
    size_bytes: int


def _is_loopback_hostname(host: str) -> bool:
    if host == "localhost":
        return True
    with contextlib.suppress(ValueError):
        return ipaddress.ip_address(host).is_loopback
    return False


def _validate_public_base_url(value: str, *, allow_insecure_http: bool = False) -> str:
    cleaned = value.strip().rstrip("/")
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host or parsed.username or parsed.password:
        raise AppError(
            "invalid_download_public_url",
            "下載入口的 public URL 格式無效。",
            hint="請設定例如 https://mcp.example.com 或 http://127.0.0.1:8765。",
        )
    if parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
        raise AppError(
            "invalid_download_public_url",
            "下載入口的 public URL 只能是 scheme + host + port，不可包含路徑、query 或 fragment。",
        )
    loopback_download = _is_loopback_hostname(host)
    if parsed.scheme == "http" and not loopback_download and not allow_insecure_http:
        raise AppError(
            "insecure_download_public_url",
            "非本機下載入口必須使用 HTTPS。",
            hint="請把公開 URL 改成 https://...，避免課件下載連結以明文傳輸。",
        )
    return cleaned


def _safe_content_disposition(filename: str) -> str:
    ascii_text = filename.encode("ascii", "ignore").decode("ascii")
    fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_text).strip("._")[:120] or "download"
    encoded = quote(filename, safe="")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


def _unlink_quiet(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


class SlidingWindowLimiter:
    """Simple in-memory sliding-window limiter for the local download helper."""

    def __init__(
        self,
        *,
        max_requests: int = DEFAULT_LOCAL_DOWNLOAD_MAX_REQUESTS,
        window_seconds: float = DEFAULT_LOCAL_DOWNLOAD_RATE_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(0.001, float(window_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._timestamps: deque[float] = deque()

    def allow(self) -> bool:
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            while self._timestamps and self._timestamps[0] <= cutoff:
                self._timestamps.popleft()
            if len(self._timestamps) >= self.max_requests:
                return False
            self._timestamps.append(now)
            return True


class DownloadLinkBroker:
    """Issue and consume short-lived, one-time courseware download capabilities."""

    def __init__(
        self,
        vault: SessionVault,
        *,
        http_client: TronClassHttpClient,
        tronclass: TronClassClient,
        cache_dir: Path,
        public_base_url: str = "",
        allow_local_server: bool = True,
        ttl_seconds: int = DEFAULT_DOWNLOAD_TICKET_TTL_SECONDS,
        max_pending: int = MAX_PENDING_DOWNLOAD_TICKETS,
        clock: Any = time.time,
        local_max_requests: int = DEFAULT_LOCAL_DOWNLOAD_MAX_REQUESTS,
        local_rate_window_seconds: float = DEFAULT_LOCAL_DOWNLOAD_RATE_WINDOW_SECONDS,
        local_rate_clock: Callable[[], float] = time.monotonic,
        allow_insecure_http: bool = False,
    ) -> None:
        self.vault = vault
        self.http_client = http_client
        self.tronclass = tronclass
        self.cache_dir = cache_dir / "agent_downloads"
        self.allow_insecure_http = bool(allow_insecure_http)
        self.public_base_url = _validate_public_base_url(
            public_base_url,
            allow_insecure_http=self.allow_insecure_http,
        )
        if self.public_base_url:
            parsed_public = urlparse(self.public_base_url)
            if (
                parsed_public.scheme == "http"
                and not _is_loopback_hostname((parsed_public.hostname or "").lower())
            ):
                print(
                    "[cityu-tronclass-mcp] WARNING: --insecure-http 已允許非本機明文 HTTP 下載入口；"
                    "下載連結與 Bearer Token 將以明文傳輸，請改用 HTTPS。",
                    file=sys.stderr,
                )
        self.allow_local_server = allow_local_server
        self.ttl_seconds = max(15, int(ttl_seconds))
        self.max_pending = max(1, int(max_pending))
        self._clock = clock or time.time
        self.requires_bearer_token = False
        self.media_transport = None
        self._lock = threading.Lock()
        self._server_lock = threading.Lock()
        self._tickets: list[DownloadTicket | None] = [None] * self.max_pending
        self._local_server: ThreadingHTTPServer | None = None
        self._local_base_url = ""
        self._local_max_requests = local_max_requests
        self._local_rate_window_seconds = local_rate_window_seconds
        self._local_rate_clock = local_rate_clock
        self._failure_limiters_lock = threading.Lock()
        self._failure_limiters: dict[str, SlidingWindowLimiter] = {}
        self._local_rate_limiter = SlidingWindowLimiter(
            max_requests=local_max_requests,
            window_seconds=local_rate_window_seconds,
            clock=local_rate_clock,
        )

    def allow_local_request(self) -> bool:
        """Return whether the local download server may accept another request."""
        return self._local_rate_limiter.allow()

    def allow_failed_request(self, client_ip: str = "") -> bool:
        """Rate-limit invalid/unmatched ticket probes per client IP without blocking valid tickets."""
        key = (client_ip or "unknown").strip() or "unknown"
        with self._failure_limiters_lock:
            limiter = self._failure_limiters.get(key)
            if limiter is None:
                if len(self._failure_limiters) >= 256:
                    oldest_key = next(iter(self._failure_limiters))
                    self._failure_limiters.pop(oldest_key, None)
                limiter = SlidingWindowLimiter(
                    max_requests=self._local_max_requests,
                    window_seconds=self._local_rate_window_seconds,
                    clock=self._local_rate_clock,
                )
                self._failure_limiters[key] = limiter
        return limiter.allow()

    def _purge_expired_tickets_locked(self, now: float) -> None:
        for index, ticket in enumerate(self._tickets):
            if ticket is not None and ticket.expires_at <= now:
                self._tickets[index] = None

    def _ensure_base_url(self) -> str:
        if self.public_base_url:
            return self.public_base_url
        if not self.allow_local_server:
            raise AppError(
                "download_public_url_required",
                "未設定可供 Agent 存取的公開下載 URL。",
                hint=(
                    "請設定環境變數 CITYU_TRONCLASS_MCP_PUBLIC_URL，或啟動 serve 時傳入 "
                    "--public-url（例如 https://mcp.example.com）。"
                ),
            )
        with self._server_lock:
            if self._local_server is None:
                server = ThreadingHTTPServer(("127.0.0.1", 0), _make_local_download_handler(self))
                server.daemon_threads = True
                threading.Thread(
                    target=server.serve_forever,
                    name="cityu-tronclass-download-links",
                    daemon=True,
                ).start()
                self._local_server = server
                self._local_base_url = f"http://127.0.0.1:{server.server_address[1]}"
            return self._local_base_url

    def issue(self, *, upload_id: int, course_id: int, filename: str) -> dict[str, Any]:
        base_url = self._ensure_base_url()
        now = self._clock()
        expires_at = now + self.ttl_seconds
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._purge_expired_tickets_locked(now)
            slot_index = next((i for i, item in enumerate(self._tickets) if item is None), None)
            if slot_index is None:
                raise AppError(
                    "download_ticket_limit",
                    "待使用的下載連結過多，請稍後再試。",
                )
            self._tickets[slot_index] = DownloadTicket(
                upload_id=upload_id,
                course_id=course_id,
                filename=filename,
                expires_at=expires_at,
                token_digest=hashlib.sha256(token.encode("ascii")).digest(),
            )
        return {
            "download_url": f"{base_url}/downloads/{token}",
            "expires_at": datetime.fromtimestamp(expires_at, UTC).isoformat(),
            "expires_in_seconds": self.ttl_seconds,
            "single_use": True,
            "requires_bearer_token": self.requires_bearer_token,
        }

    def issue_external_url(
        self,
        *,
        external_url: str,
        filename: str,
        allowed_hosts: frozenset[str] | set[str],
        use_auth_cookies: bool = True,
    ) -> dict[str, Any]:
        """Issue a one-time brokered download URL wrapping an upstream authenticated link."""
        base_url = self._ensure_base_url()
        now = self._clock()
        expires_at = now + self.ttl_seconds
        token = secrets.token_urlsafe(32)
        hosts_frozen = frozenset(h.lower() for h in allowed_hosts)
        with self._lock:
            self._purge_expired_tickets_locked(now)
            slot_index = next((i for i, item in enumerate(self._tickets) if item is None), None)
            if slot_index is None:
                raise AppError(
                    "download_ticket_limit",
                    "待使用的下載連結過多，請稍後再試。",
                )
            self._tickets[slot_index] = DownloadTicket(
                upload_id=0,
                course_id=0,
                filename=filename,
                expires_at=expires_at,
                token_digest=hashlib.sha256(token.encode("ascii")).digest(),
                external_url=external_url,
                allowed_hosts=hosts_frozen,
                use_auth_cookies=use_auth_cookies,
            )
        return {
            "download_url": f"{base_url}/downloads/{token}",
            "expires_at": datetime.fromtimestamp(expires_at, UTC).isoformat(),
            "expires_in_seconds": self.ttl_seconds,
            "single_use": True,
            "requires_bearer_token": self.requires_bearer_token,
        }

    def consume(self, token: str) -> DownloadTicket:
        now = self._clock()
        matched_index: int | None = None
        ticket: DownloadTicket | None = None
        provided_digest = hashlib.sha256(
            token.encode("utf-8", errors="surrogatepass")
        ).digest()
        with self._lock:
            self._purge_expired_tickets_locked(now)
            # Always perform the same number of constant-time digest comparisons
            # so the loop length does not reveal the current pending-ticket count.
            for index in range(self.max_pending):
                slot = self._tickets[index]
                candidate_digest = slot.token_digest if slot is not None else EMPTY_TOKEN_DIGEST
                is_match = hmac.compare_digest(candidate_digest, provided_digest)
                if is_match and slot is not None and matched_index is None:
                    matched_index = index
            if matched_index is not None:
                ticket = self._tickets[matched_index]
                self._tickets[matched_index] = None
        if ticket is None or ticket.expires_at <= now:
            raise AppError(
                "download_ticket_invalid",
                "下載連結無效、已使用或已過期。",
                hint="請重新呼叫 get_course_file_download_link 取得新的臨時連結。",
            )
        return ticket

    def _purge_orphan_downloads(self) -> None:
        if not self.cache_dir.exists():
            return

        def _unlink_if_stale(path: Path) -> None:
            with contextlib.suppress(OSError):
                if (time.time() - path.stat().st_mtime) >= ORPHAN_AGENT_DOWNLOAD_MAX_AGE_SECONDS:
                    path.unlink(missing_ok=True)

        for path in list(self.cache_dir.glob(".agent_*.part")):
            match = AGENT_ORPHAN_UPLOAD_RE.match(path.name)
            if match:
                with upload_lock(self.cache_dir, int(match.group(1))):
                    _unlink_if_stale(path)
            else:
                _unlink_if_stale(path)

    def prepare_consumed_ticket(self, ticket: DownloadTicket) -> PreparedDownload:
        self._purge_orphan_downloads()
        if ticket.external_url:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            part_name = f".agent_ext_{secrets.token_hex(8)}.part"
            dest_path = self.cache_dir / part_name
            cookies = None
            if ticket.use_auth_cookies:
                record = self.vault.load()
                if record is not None:
                    cookies = build_valid_cookies(record, allowed_hosts=ALLOWED_AUTH_HOSTS)
            try:
                saved_path, headers_lower, _final_url = stream_download_verified(
                    ticket.external_url,
                    dest_path,
                    allowed_hosts=ticket.allowed_hosts,
                    max_bytes=MAX_MATERIAL_BYTES,
                    cookies=cookies,
                    transport=self.media_transport,
                )
            except Exception:
                _unlink_quiet(dest_path)
                raise
            resolved_name = _safe_filename(ticket.filename, "document.pdf")
            cd_header = headers_lower.get("content-disposition", "")
            cd_match = CD_FILENAME_RE.search(cd_header)
            if cd_match:
                from urllib.parse import unquote

                resolved_name = _safe_filename(unquote(cd_match.group(1)), resolved_name)
            return PreparedDownload(
                path=saved_path,
                filename=resolved_name,
                size_bytes=saved_path.stat().st_size,
            )

        require_downloadable_upload(self.tronclass, ticket.course_id, ticket.upload_id)
        path, resolved_name = download_upload_to_temp(
            self.vault,
            ticket.upload_id,
            self.cache_dir,
            filename_hint=ticket.filename,
            http_client=self.http_client,
            media_transport=self.media_transport,
        )
        return PreparedDownload(path=path, filename=resolved_name, size_bytes=path.stat().st_size)

    def consume_and_prepare(self, token: str) -> PreparedDownload:
        ticket = self.consume(token)
        return self.prepare_consumed_ticket(ticket)

    def close(self) -> None:
        with self._server_lock:
            server = self._local_server
            self._local_server = None
            self._local_base_url = ""
        if server is not None:
            server.shutdown()
            server.server_close()


def register_download_broker(server: Any, broker: DownloadLinkBroker) -> None:
    _DOWNLOAD_BROKERS[server] = broker
    weakref.finalize(server, broker.close)


def get_download_broker(server: Any) -> DownloadLinkBroker | None:
    return _DOWNLOAD_BROKERS.get(server)


def _make_local_download_handler(broker: DownloadLinkBroker) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json_error(self, payload: dict[str, Any], code: int) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            client_ip = str(self.client_address[0]) if self.client_address else "127.0.0.1"
            parsed = urlparse(self.path)
            parts = parsed.path.strip("/").split("/")
            if parsed.query or len(parts) != 2 or parts[0] != "downloads" or not parts[1]:
                if not broker.allow_failed_request(client_ip):
                    self.close_connection = True
                    with contextlib.suppress(OSError):
                        self.connection.shutdown(socket.SHUT_RDWR)
                    return
                self._send_json_error({"ok": False, "error": {"code": "not_found", "message": "Not found"}}, 404)
                return
            try:
                ticket = broker.consume(parts[1])
            except AppError as exc:
                if not broker.allow_failed_request(client_ip):
                    self.close_connection = True
                    with contextlib.suppress(OSError):
                        self.connection.shutdown(socket.SHUT_RDWR)
                    return
                self._send_json_error(exc.to_result(), 404)
                return

            prepared: PreparedDownload | None = None
            try:
                prepared = broker.prepare_consumed_ticket(ticket)
            except AppError as exc:
                code = 404 if exc.code == "download_ticket_invalid" else 400
                self._send_json_error(exc.to_result(), code)
                return
            except Exception:
                self._send_json_error(
                    {
                        "ok": False,
                        "error": {"code": "download_failed", "message": "課件下載失敗，請重新申請連結。"},
                    },
                    502,
                )
                return

            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(prepared.size_bytes))
                self.send_header("Content-Disposition", _safe_content_disposition(prepared.filename))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Pragma", "no-cache")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                with prepared.path.open("rb") as fh:
                    while True:
                        chunk = fh.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
            finally:
                _unlink_quiet(prepared.path)

    return Handler


def attach_asgi_download_route(app: Any, broker: DownloadLinkBroker) -> None:
    """Expose the one-time download route on the Streamable HTTP Starlette app."""
    import anyio
    from starlette.background import BackgroundTask
    from starlette.responses import JSONResponse, StreamingResponse
    from starlette.routing import Route

    async def download_endpoint(request: Any) -> Any:
        token = str(request.path_params.get("token") or "")
        no_store = {"Cache-Control": "no-store"}
        if request.method != "GET":
            return JSONResponse(
                {
                    "ok": False,
                    "error": {"code": "method_not_allowed", "message": "Only GET is allowed."},
                },
                status_code=405,
                headers={**no_store, "Allow": "GET"},
            )
        client_ip = str(request.client.host) if getattr(request, "client", None) else "unknown"
        try:
            ticket = broker.consume(token)
        except AppError as exc:
            if not broker.allow_failed_request(client_ip):
                return JSONResponse(
                    {
                        "ok": False,
                        "error": {"code": "rate_limited", "message": "Too many invalid download requests."},
                    },
                    status_code=429,
                    headers=no_store,
                )
            return JSONResponse(exc.to_result(), status_code=404, headers=no_store)

        try:
            prepared = await anyio.to_thread.run_sync(broker.prepare_consumed_ticket, ticket)
        except AppError as exc:
            status_code = 404 if exc.code == "download_ticket_invalid" else 400
            return JSONResponse(exc.to_result(), status_code=status_code, headers=no_store)
        except Exception:
            return JSONResponse(
                {
                    "ok": False,
                    "error": {"code": "download_failed", "message": "課件下載失敗，請重新申請連結。"},
                },
                status_code=502,
                headers=no_store,
            )

        def _iter_file():
            try:
                with prepared.path.open("rb") as fh:
                    while True:
                        chunk = fh.read(65536)
                        if not chunk:
                            break
                        yield chunk
            finally:
                _unlink_quiet(prepared.path)

        return StreamingResponse(
            _iter_file(),
            media_type="application/octet-stream",
            headers={
                **no_store,
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Disposition": _safe_content_disposition(prepared.filename),
                "Content-Length": str(prepared.size_bytes),
            },
            background=BackgroundTask(_unlink_quiet, prepared.path),
        )

    app.router.routes.insert(0, Route("/downloads/{token}", download_endpoint, methods=["GET"]))
