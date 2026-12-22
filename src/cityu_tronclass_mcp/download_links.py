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
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

from .config import ALLOWED_LIBRARY_HOSTS, PRIMO_HOST
from .errors import AppError
from .http_client import (
    TronClassHttpClient,
    build_valid_cookies,
    stream_download_verified,
)
from .http_server import is_loopback_host, parse_public_url
from .materials import (
    MAX_MATERIAL_BYTES,
    _complete_filename_extension,
    _expect_pdf_for_filename,
    _filename_extension,
    _filename_from_content_disposition,
    _safe_filename,
    _validate_pdf_payload,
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
    session_identity: str = ""
    identity_scope: str = "tronclass"
    resource_key: str = ""
    issued_seq: int = 0


@dataclass(frozen=True)
class PreparedDownload:
    path: Path
    filename: str
    size_bytes: int


def _validate_public_base_url(value: str, *, allow_insecure_http: bool = False) -> str:
    try:
        parsed = parse_public_url(value, allow_insecure_http=allow_insecure_http)
    except AppError as exc:
        if exc.code == "insecure_public_url":
            raise AppError(
                "insecure_download_public_url",
                "非本機下載入口必須使用 HTTPS。",
                hint="請把公開 URL 改成 https://...，避免課件下載連結以明文傳輸。",
            ) from exc
        raise AppError(
            "invalid_download_public_url",
            "下載入口的 public URL 格式無效。",
            hint="請設定例如 https://mcp.example.com 或 http://127.0.0.1:8765。",
        ) from exc
    if parsed is None:
        return ""
    return parsed.base_url


def validate_public_base_url(value: str, *, allow_insecure_http: bool = False) -> str:
    """Public wrapper used by the CLI before passing --public-url to the HTTP app."""
    return _validate_public_base_url(value, allow_insecure_http=allow_insecure_http)


def _is_library_domain(host: str) -> bool:
    normalized = host.strip().lower()
    return normalized in ALLOWED_LIBRARY_HOSTS or normalized == PRIMO_HOST


def _record_identity_for_scope(record: Any, scope: str) -> str:
    """Build a stable session identity bound to one ticket subsystem."""
    if scope == "library":
        lineage = (
            (getattr(record, "library_lineage_id", "") or "").strip()
            or (getattr(record, "login_lineage_id", "") or "").strip()
        )
        account = (getattr(record, "library_account_key", "") or "").strip()
    else:
        lineage = (
            (getattr(record, "tronclass_lineage_id", "") or "").strip()
            or (getattr(record, "login_lineage_id", "") or "").strip()
        )
        account = (getattr(record, "account_key", "") or "").strip()
    if lineage or account:
        payload = json.dumps(
            {
                "scope": scope,
                "lineage": lineage,
                "account": account,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return "v1:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
    # Legacy records created before lineage fields existed: fall back to a digest
    # of record metadata and cookie values so logout/account switches still
    # invalidate tickets.
    cookies_meta = sorted(
        (
            str(getattr(cookie, "name", "")),
            str(getattr(cookie, "value", "")),
            str(getattr(cookie, "domain", "")).lstrip(".").lower(),
            str(getattr(cookie, "path", "") or "/"),
            str(getattr(cookie, "expires", "")),
        )
        for cookie in (getattr(record, "cookies", []) or [])
    )
    legacy_payload = json.dumps(
        {
            "scope": "legacy",
            "subsystem": scope,
            "account_hint": getattr(record, "account_hint", ""),
            "auth_method": getattr(record, "auth_method", ""),
            "saved_at": getattr(record, "saved_at", ""),
            "base_url": getattr(record, "base_url", ""),
            "cookies": cookies_meta,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return "legacy:" + hashlib.sha256(legacy_payload.encode("utf-8")).hexdigest()


def _host_matches_cookie_domain(host: str, cookie_domain: str) -> bool:
    normalized_host = host.strip().lower().rstrip(".")
    normalized_domain = cookie_domain.strip().lower().lstrip(".").rstrip(".")
    if not normalized_host or not normalized_domain:
        return False
    return normalized_host == normalized_domain or normalized_host.endswith("." + normalized_domain)


def _safe_content_disposition(filename: str) -> str:
    stem = filename.encode("ascii", "ignore").decode("ascii")
    suffix = ""
    dot_index = filename.rfind(".")
    if dot_index > 0:
        raw_ext = filename[dot_index + 1 :].strip()
        if raw_ext and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", raw_ext):
            stem = filename[:dot_index].encode("ascii", "ignore").decode("ascii")
            suffix = f".{raw_ext}"
    max_length = 120
    if len(suffix) > max_length - len("download"):
        suffix = ""
    cleaned_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._")
    fallback_stem = cleaned_stem[: max_length - len(suffix)].strip("._") or "download"
    fallback = f"{fallback_stem}{suffix}"
    encoded = quote(filename, safe="")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


def _unlink_quiet(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _normalize_client_rate_key(client_ip: str) -> str:
    raw = (client_ip or "unknown").strip() or "unknown"
    candidate = raw.split("%", 1)[0]
    with contextlib.suppress(ValueError):
        address = ipaddress.ip_address(candidate)
        if isinstance(address, ipaddress.IPv6Address):
            mapped = address.ipv4_mapped
            if mapped is not None:
                return str(mapped)
            network = ipaddress.IPv6Network((address, 64), strict=False)
            return f"ipv6:{network.network_address.compressed}/64"
        return str(address)
    return raw.lower()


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
        global_failure_max_requests: int | None = None,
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
                and not is_loopback_host(parsed_public.hostname or "")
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
        self._ticket_seq = 0
        self._local_server: ThreadingHTTPServer | None = None
        self._local_base_url = ""
        self._local_max_requests = local_max_requests
        self._local_rate_window_seconds = local_rate_window_seconds
        self._local_rate_clock = local_rate_clock
        self._failure_limiters_lock = threading.Lock()
        self._failure_limiters: dict[str, SlidingWindowLimiter] = {}
        self._failure_last_seen: dict[str, float] = {}
        self._failure_max_keys = 256
        self._global_failure_limiter = SlidingWindowLimiter(
            max_requests=(
                max(1, int(global_failure_max_requests))
                if global_failure_max_requests is not None
                else max(
                    DEFAULT_LOCAL_DOWNLOAD_MAX_REQUESTS,
                    self._local_max_requests,
                )
            ),
            window_seconds=local_rate_window_seconds,
            clock=local_rate_clock,
        )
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
        key = _normalize_client_rate_key(client_ip)
        if not self._global_failure_limiter.allow():
            return False
        now = self._local_rate_clock()
        with self._failure_limiters_lock:
            limiter = self._failure_limiters.get(key)
            if limiter is None:
                if len(self._failure_limiters) >= self._failure_max_keys:
                    cutoff = now - self._local_rate_window_seconds
                    expired = [
                        stale_key
                        for stale_key, last_seen in self._failure_last_seen.items()
                        if last_seen <= cutoff
                    ]
                    for stale_key in expired:
                        self._failure_limiters.pop(stale_key, None)
                        self._failure_last_seen.pop(stale_key, None)
                if len(self._failure_limiters) >= self._failure_max_keys:
                    oldest_key = min(
                        self._failure_last_seen,
                        key=lambda item: self._failure_last_seen[item],
                        default=next(iter(self._failure_limiters)),
                    )
                    self._failure_limiters.pop(oldest_key, None)
                    self._failure_last_seen.pop(oldest_key, None)
                limiter = SlidingWindowLimiter(
                    max_requests=self._local_max_requests,
                    window_seconds=self._local_rate_window_seconds,
                    clock=self._local_rate_clock,
                )
                self._failure_limiters[key] = limiter
            self._failure_last_seen[key] = now
        return limiter.allow()

    def _purge_expired_tickets_locked(self, now: float) -> None:
        for index, ticket in enumerate(self._tickets):
            if ticket is not None and ticket.expires_at <= now:
                self._tickets[index] = None

    @staticmethod
    def _ticket_resource_key(ticket: DownloadTicket) -> tuple[Any, ...]:
        if ticket.external_url:
            if ticket.resource_key.strip():
                return ("external-resource", ticket.resource_key.strip(), ticket.identity_scope)
            parsed = urlparse(ticket.external_url)
            return (
                "external-url",
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                parsed.path or "/",
                ticket.identity_scope,
            )
        return ("courseware", ticket.course_id, ticket.upload_id)

    def _store_ticket_locked(self, ticket: DownloadTicket) -> None:
        """Insert a ticket without letting duplicate requests exhaust the pool."""
        self._ticket_seq += 1
        ticket = replace(ticket, issued_seq=self._ticket_seq)
        resource_key = self._ticket_resource_key(ticket)
        empty_index = next(
            (index for index, item in enumerate(self._tickets) if item is None),
            None,
        )
        if empty_index is not None:
            self._tickets[empty_index] = ticket
            return
        duplicate_indices = [
            index
            for index, item in enumerate(self._tickets)
            if item is not None and self._ticket_resource_key(item) == resource_key
        ]
        if duplicate_indices:
            # Replace the earliest-expiring duplicate so the newest tickets survive.
            oldest_index = min(
                duplicate_indices,
                key=lambda index: (
                    (
                        self._tickets[index].expires_at,
                        self._tickets[index].issued_seq,
                    )
                    if self._tickets[index] is not None
                    else (float("inf"), -1)
                ),
            )
            self._tickets[oldest_index] = ticket
            return
        # A full pool containing duplicate resources is compacted before giving up,
        # so repeated requests for one upload cannot lock out a different upload.
        seen: dict[tuple[Any, ...], int] = {}
        for index, item in enumerate(self._tickets):
            if item is None:
                continue
            key = self._ticket_resource_key(item)
            if key in seen:
                previous = seen[key]
                older = self._tickets[previous]
                newer = self._tickets[index]
                if older is not None and newer is not None:
                    if (older.expires_at, older.issued_seq) >= (
                        newer.expires_at,
                        newer.issued_seq,
                    ):
                        self._tickets[index] = None
                    else:
                        self._tickets[previous] = None
                        seen[key] = index
            else:
                seen[key] = index
        empty_index = next(
            (index for index, item in enumerate(self._tickets) if item is None),
            None,
        )
        if empty_index is None:
            raise AppError(
                "download_ticket_limit",
                "待使用的下載連結過多，請稍後再試。",
            )
        self._tickets[empty_index] = ticket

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
                    kwargs={"poll_interval": 0.05},
                    name="cityu-tronclass-download-links",
                    daemon=True,
                ).start()
                self._local_server = server
                self._local_base_url = f"http://127.0.0.1:{server.server_address[1]}"
            return self._local_base_url

    def _capture_session_identity(self, scope: str) -> str:
        record = self.vault.load()
        if record is None or not record.cookies:
            raise AppError(
                "not_authenticated",
                "尚未登入或本地會話已過期，無法簽發下載連結。",
                hint="請先執行 `cityu-tronclass-mcp login-browser` 完成登入。",
            )
        identity = _record_identity_for_scope(record, scope)
        if not identity:
            raise AppError(
                "not_authenticated",
                "本地會話缺少可驗證的登入身分，無法簽發下載連結。",
                hint="請重新執行 `cityu-tronclass-mcp login-browser` 完成登入。",
            )
        return identity

    def _verify_ticket_session(self, ticket: DownloadTicket) -> Any:
        record = self.vault.load()
        if record is None or not record.cookies:
            raise AppError(
                "not_authenticated",
                "下載連結所屬的登入會話已登出或不存在。",
                hint="請重新登入後再申請新的下載連結。",
            )
        current = _record_identity_for_scope(record, ticket.identity_scope or "tronclass")
        provided = ticket.session_identity or ""
        if not provided or not secrets.compare_digest(
            current.encode("utf-8"),
            provided.encode("utf-8"),
        ):
            raise AppError(
                "not_authenticated",
                "下載連結與目前登入會話不一致（可能已登出或切換帳號）。",
                hint="請重新登入後再申請新的下載連結。",
            )
        return record

    def issue(self, *, upload_id: int, course_id: int, filename: str) -> dict[str, Any]:
        session_identity = self._capture_session_identity("tronclass")
        base_url = self._ensure_base_url()
        now = self._clock()
        expires_at = now + self.ttl_seconds
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._purge_expired_tickets_locked(now)
            self._store_ticket_locked(
                DownloadTicket(
                    upload_id=upload_id,
                    course_id=course_id,
                    filename=filename,
                    expires_at=expires_at,
                    token_digest=hashlib.sha256(token.encode("ascii")).digest(),
                    session_identity=session_identity,
                    identity_scope="tronclass",
                )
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
        resource_key: str = "",
    ) -> dict[str, Any]:
        """Issue a one-time brokered download URL wrapping an upstream authenticated link."""
        parsed_external = urlparse(external_url)
        external_host = (parsed_external.hostname or "").lower()
        identity_scope = (
            "library"
            if _is_library_domain(external_host)
            or any(_is_library_domain(host) for host in allowed_hosts)
            else "tronclass"
        )
        session_identity = self._capture_session_identity(identity_scope)
        base_url = self._ensure_base_url()
        now = self._clock()
        expires_at = now + self.ttl_seconds
        token = secrets.token_urlsafe(32)
        hosts_frozen = frozenset(h.lower() for h in allowed_hosts)
        with self._lock:
            self._purge_expired_tickets_locked(now)
            self._store_ticket_locked(
                DownloadTicket(
                    upload_id=0,
                    course_id=0,
                    filename=filename,
                    expires_at=expires_at,
                    token_digest=hashlib.sha256(token.encode("ascii")).digest(),
                    external_url=external_url,
                    allowed_hosts=hosts_frozen,
                    use_auth_cookies=use_auth_cookies,
                    session_identity=session_identity,
                    identity_scope=identity_scope,
                    resource_key=resource_key,
                )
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
        self._verify_ticket_session(ticket)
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
        record = self._verify_ticket_session(ticket)
        if ticket.external_url:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            part_name = f".agent_ext_{secrets.token_hex(8)}.part"
            dest_path = self.cache_dir / part_name
            cookies = None
            if ticket.use_auth_cookies:
                target_host = (urlparse(ticket.external_url).hostname or "").lower()
                matching_domains = {
                    cookie.domain.lstrip(".").lower()
                    for cookie in record.cookies
                    if cookie.name
                    and cookie.value
                    and _host_matches_cookie_domain(target_host, cookie.domain)
                }
                if matching_domains:
                    cookies = build_valid_cookies(record, allowed_hosts=matching_domains)
                if cookies is None or not cookies.jar:
                    raise AppError(
                        "not_authenticated",
                        "下載會話缺少目標網域的有效 Cookie，已拒絕無 Cookie 下載。",
                        hint="請重新登入後再申請新的下載連結。",
                    )
            expect_pdf = _expect_pdf_for_filename(ticket.filename)
            try:
                saved_path, headers_lower, final_url = stream_download_verified(
                    ticket.external_url,
                    dest_path,
                    allowed_hosts=ticket.allowed_hosts,
                    max_bytes=MAX_MATERIAL_BYTES,
                    cookies=cookies,
                    transport=self.media_transport,
                    expect_pdf=expect_pdf,
                    filename_hint=ticket.filename,
                )
            except Exception:
                _unlink_quiet(dest_path)
                raise
            resolved_name = _safe_filename(ticket.filename, "")
            cd_name = _filename_from_content_disposition(headers_lower.get("content-disposition", ""))
            if cd_name:
                resolved_name = _safe_filename(cd_name, resolved_name or "document")
            if not resolved_name:
                url_name = Path(urlparse(final_url).path).name
                resolved_name = _safe_filename(unquote(url_name), "document")
            head_bytes = b""
            with contextlib.suppress(OSError), saved_path.open("rb") as fh:
                head_bytes = fh.read(8192)
            resolved_name = _complete_filename_extension(
                resolved_name,
                headers_lower,
                final_url,
                head_bytes=head_bytes,
            )
            if _filename_extension(resolved_name) == ".pdf":
                try:
                    _validate_pdf_payload(head_bytes)
                except Exception:
                    _unlink_quiet(saved_path)
                    raise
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
        if self.cache_dir.exists():
            for pattern in (".agent_*.part", ".dl_*.part"):
                for path in list(self.cache_dir.glob(pattern)):
                    _unlink_quiet(path)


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

        def _drop_connection(self) -> None:
            self.close_connection = True
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)

        def do_HEAD(self) -> None:  # noqa: N802
            if not broker.allow_local_request():
                self._drop_connection()
                return
            self.send_response(405)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Allow", "GET")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            if not broker.allow_local_request():
                self._drop_connection()
                return
            client_ip = str(self.client_address[0]) if self.client_address else "127.0.0.1"
            try:
                parsed = urlparse(self.path)
            except ValueError:
                if not broker.allow_failed_request(client_ip):
                    self._drop_connection()
                    return
                self._send_json_error(
                    {
                        "ok": False,
                        "error": {"code": "bad_request", "message": "Malformed request target"},
                    },
                    400,
                )
                return
            parts = parsed.path.strip("/").split("/")
            if parsed.query or len(parts) != 2 or parts[0] != "downloads" or not parts[1]:
                if not broker.allow_failed_request(client_ip):
                    self._drop_connection()
                    return
                self._send_json_error({"ok": False, "error": {"code": "not_found", "message": "Not found"}}, 404)
                return
            try:
                ticket = broker.consume(parts[1])
            except AppError as exc:
                if not broker.allow_failed_request(client_ip):
                    self._drop_connection()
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

        holder: dict[str, Any] = {}
        done = threading.Event()
        handoff_lock = threading.Lock()
        abandoned = False

        def _prepare_in_thread() -> None:
            nonlocal abandoned
            try:
                prepared_download = broker.prepare_consumed_ticket(ticket)
                with handoff_lock:
                    if abandoned:
                        _unlink_quiet(prepared_download.path)
                    else:
                        holder["prepared"] = prepared_download
            except BaseException as exc:  # noqa: BLE001
                holder["error"] = exc
            finally:
                done.set()

        try:
            await anyio.to_thread.run_sync(_prepare_in_thread, abandon_on_cancel=True)
        except BaseException:
            with handoff_lock:
                abandoned = True
                prepared_on_cancel = holder.pop("prepared", None)
            if isinstance(prepared_on_cancel, PreparedDownload):
                _unlink_quiet(prepared_on_cancel.path)
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(done.wait, 30.0)
            with handoff_lock:
                late_prepared = holder.pop("prepared", None)
            if isinstance(late_prepared, PreparedDownload):
                _unlink_quiet(late_prepared.path)
            raise
        if not done.is_set():
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(done.wait, 30.0)
        error_obj = holder.get("error")
        if isinstance(error_obj, AppError):
            status_code = 404 if error_obj.code == "download_ticket_invalid" else 400
            return JSONResponse(error_obj.to_result(), status_code=status_code, headers=no_store)
        if isinstance(error_obj, BaseException) or not isinstance(
            holder.get("prepared"), PreparedDownload
        ):
            return JSONResponse(
                {
                    "ok": False,
                    "error": {"code": "download_failed", "message": "課件下載失敗，請重新申請連結。"},
                },
                status_code=502,
                headers=no_store,
            )
        prepared = holder["prepared"]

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
