"""Authenticated ASGI wrapper for Streamable HTTP MCP transport."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from .errors import AppError

HTTP_TOKEN_ENV = "CITYU_TRONCLASS_MCP_HTTP_TOKEN"
REJECTED_HTTP_TOKENS = frozenset(
    {
        "replace-with-at-least-16-chars-token",
        "your-random-token-at-least-16-chars",
        "changeme",
        "change-me",
    }
)
HTTP_TOKEN_HINT = (
    "請用 `python -c \"import secrets; print(secrets.token_urlsafe(32))\"` 生成高熵 Token，"
    f"再設定到環境變數 {HTTP_TOKEN_ENV}。"
)
PUBLIC_DOWNLOAD_PATH_RE = re.compile(r"^/downloads/[A-Za-z0-9_-]{32,128}$")


def is_loopback_host(host: str) -> bool:
    """Return True if `host` binds strictly to a loopback interface."""
    normalized = host.strip().lower().strip("[]").strip()
    if not normalized or "%" in normalized:
        return False
    if normalized == "localhost":
        return True
    try:
        address = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.scope_id is not None:
        return False
    # Older CPython 3.11 patch releases report is_loopback=False for
    # IPv4-mapped IPv6 addresses, so unwrap the mapped IPv4 address explicitly.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


def _validate_http_token(token: str) -> None:
    normalized = token.strip().lower()
    weak_placeholder = (
        len(normalized) < 16
        or normalized in REJECTED_HTTP_TOKENS
        or any(marker in normalized for marker in ("replace-with", "your-random-token", "at-least-16"))
        or len(set(normalized)) < 6
    )
    if weak_placeholder:
        raise AppError(
            "http_auth_required",
            "HTTP Bearer Token 過短或使用了公開範例值。",
            hint=HTTP_TOKEN_HINT,
        )


class BearerTokenASGIApp:
    """ASGI 3.0 middleware enforcing `Authorization: Bearer <token>` on HTTP requests."""

    def __init__(self, app: Any, token: str, *, allow_download_paths: bool = False) -> None:
        self.app = app
        self._token = token
        self.auth_token = token
        self._allow_download_paths = allow_download_paths

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope_type == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope_type != "http":
            return

        # A one-time download URL is its own unguessable, short-lived capability.
        # Keep the token-bearing MCP endpoints protected while allowing working
        # agents to download without having to expose the main MCP Bearer token.
        if self._allow_download_paths and PUBLIC_DOWNLOAD_PATH_RE.fullmatch(str(scope.get("path") or "")):
            await self.app(scope, receive, send)
            return

        auth_values = [
            value for name, value in (scope.get("headers") or []) if name.lower() == b"authorization"
        ]
        provided = b""
        if len(auth_values) == 1:
            raw_auth = auth_values[0].strip()
            if raw_auth[:7].lower() == b"bearer ":
                provided = raw_auth[7:].strip()

        if not provided or not secrets.compare_digest(provided, self._token.encode("utf-8")):
            body = json.dumps(
                {"ok": False, "error": {"code": "unauthorized", "message": "Missing or invalid Bearer token."}}
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"www-authenticate", b"Bearer"),
                        (b"cache-control", b"no-store"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_IPV4_MAPPED_PREFIX = b"\x00" * 10 + b"\xff\xff"


def _format_ipv6_address(address: ipaddress.IPv6Address) -> str:
    """Return a cross-Python canonical IPv6 literal, preserving IPv4-mapped dotted form."""
    packed = address.packed
    if packed[:12] == _IPV4_MAPPED_PREFIX:
        return f"::ffff:{ipaddress.IPv4Address(packed[12:])}"
    return ipaddress.IPv6Address(packed).compressed


def _canonical_host_literal(raw_host: str) -> str:
    cleaned = raw_host.strip().lower().strip("[]").strip()
    if not cleaned or "%" in cleaned:
        return ""
    try:
        parsed_ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return cleaned
    if isinstance(parsed_ip, ipaddress.IPv6Address):
        if parsed_ip.scope_id is not None:
            return ""
        return f"[{_format_ipv6_address(parsed_ip)}]"
    return str(parsed_ip)


def _is_unspecified_host(raw_host: str) -> bool:
    cleaned = raw_host.strip().lower().strip("[]").strip()
    if "%" in cleaned:
        return False
    if cleaned in {"", "*", "0.0.0.0", "::"}:
        return True
    try:
        address = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.scope_id is not None:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_unspecified
    return address.is_unspecified


def _parse_port_text(port_text: str) -> int | None:
    if not re.fullmatch(r"[0-9]{1,5}", port_text):
        return None
    port = int(port_text)
    if not 1 <= port <= 65535:
        return None
    return port


def _canonical_validated_host(
    raw_host: str,
    *,
    error_code: str,
    original: str,
) -> str:
    cleaned = raw_host.strip().lower()
    if not cleaned or any(ch in cleaned for ch in "*[]:@/\\?#%") or any(
        ord(ch) <= 0x20 or ord(ch) > 0x7E for ch in cleaned
    ):
        raise AppError(error_code, f"Host 格式無效：{original}")
    try:
        ipv4 = ipaddress.IPv4Address(cleaned)
    except ValueError:
        labels = cleaned.split(".")
        if (
            not labels
            or len(cleaned) > 253
            or any(not _DOMAIN_LABEL_RE.fullmatch(label) for label in labels)
        ):
            raise AppError(error_code, f"Host 格式無效：{original}") from None
        return cleaned
    return str(ipv4)


def _parse_host_authority(raw_value: str) -> tuple[str, int | None] | None:
    """Strictly parse an HTTP Host/authority value (no userinfo, path, or query)."""
    if not raw_value:
        return None
    value = raw_value.strip()
    if not value or any(
        ord(ch) <= 0x20 or ord(ch) > 0x7E or ch in "@/\\?#%" for ch in value
    ):
        return None
    if value.startswith("["):
        bracket_end = value.find("]")
        if bracket_end <= 1:
            return None
        inner = value[1:bracket_end]
        rest = value[bracket_end + 1 :]
        try:
            ipv6 = ipaddress.IPv6Address(inner)
        except ValueError:
            return None
        if ipv6.scope_id is not None:
            return None
        host = f"[{_format_ipv6_address(ipv6)}]"
        if not rest:
            return host, None
        if not rest.startswith(":"):
            return None
        port = _parse_port_text(rest[1:])
        if port is None:
            return None
        return host, port
    if value.count(":") > 1:
        return None
    port: int | None = None
    if ":" in value:
        host_part, port_part = value.rsplit(":", 1)
        port = _parse_port_text(port_part)
        if port is None:
            return None
    else:
        host_part = value
    if not host_part:
        return None
    host_lower = host_part.lower()
    try:
        ipv4 = ipaddress.IPv4Address(host_lower)
    except ValueError:
        labels = host_lower.split(".")
        if len(host_lower) > 253 or any(
            not _DOMAIN_LABEL_RE.fullmatch(label) for label in labels
        ):
            return None
        host = host_lower
    else:
        host = str(ipv4)
    return host, port


def _parse_origin_authority(raw_value: str) -> tuple[str, str, int | None] | None:
    value = raw_value.strip()
    if not value or value.lower() == "null" or any(ord(ch) <= 0x20 or ord(ch) > 0x7E for ch in value):
        return None
    if "://" not in value:
        return None
    scheme_raw, rest = value.split("://", 1)
    scheme = scheme_raw.lower()
    if scheme not in {"http", "https"}:
        return None
    if not rest or any(ch in rest for ch in "/?#@\\%"):
        return None
    parsed = _parse_host_authority(rest)
    if parsed is None:
        return None
    host, port = parsed
    return scheme, host, port


@dataclass(frozen=True)
class _AuthorityPattern:
    host: str
    port: int | None = None
    wildcard_port: bool = True


@dataclass(frozen=True)
class ParsedPublicUrl:
    """Canonical public URL components shared by the HTTP server and download links."""

    scheme: str
    host: str
    port: int | None = None

    @property
    def base_url(self) -> str:
        authority = self.host if self.port is None else f"{self.host}:{self.port}"
        return f"{self.scheme}://{authority}"


def _expand_host_patterns(raw_entry: str) -> list[_AuthorityPattern]:
    entry = raw_entry.strip().lower()
    if not entry:
        return []
    if "%" in entry:
        raise AppError(
            "invalid_allowed_hosts",
            f"IPv6 Host 不支援 scope_id：{raw_entry}",
            hint="請移除 IPv6 %zone 後綴，例如使用 `[::1]` 或 `::ffff:127.0.0.1`。",
        )
    if entry in {"*", "*:*"} or entry.startswith("*.") or (
        "*" in entry and not entry.endswith(":*")
    ):
        raise AppError(
            "invalid_allowed_hosts",
            f"不支援萬用字元 Host 設定：{raw_entry}",
            hint="請明確指定允許的主機名稱或 IP（例如 `mcp.example.com` 或 `127.0.0.1,localhost,[::1]`）。",
        )
    if entry.count("*") > 1 or ("*" in entry and not entry.endswith(":*")):
        raise AppError("invalid_allowed_hosts", f"Host 格式無效：{raw_entry}")
    if entry.startswith("["):
        bracket_end = entry.find("]")
        if bracket_end == -1:
            raise AppError("invalid_allowed_hosts", f"IPv6 Host 格式無效：{raw_entry}")
        inner = entry[1:bracket_end]
        try:
            ipv6 = ipaddress.IPv6Address(inner)
        except ValueError:
            raise AppError("invalid_allowed_hosts", f"IPv6 Host 格式無效：{raw_entry}") from None
        if ipv6.scope_id is not None:
            raise AppError("invalid_allowed_hosts", f"IPv6 Host 格式無效：{raw_entry}")
        host = f"[{_format_ipv6_address(ipv6)}]"
        rest = entry[bracket_end + 1 :]
        if not rest or rest == ":*":
            return [_AuthorityPattern(host, None, True)]
        if rest.startswith(":"):
            port = _parse_port_text(rest[1:])
            if port is None:
                raise AppError("invalid_allowed_hosts", f"IPv6 Host 埠號格式無效：{raw_entry}")
            return [_AuthorityPattern(host, port, False)]
        raise AppError("invalid_allowed_hosts", f"IPv6 Host 埠號格式無效：{raw_entry}")
    if entry.count(":") >= 2:
        try:
            ipv6 = ipaddress.IPv6Address(entry)
        except ValueError:
            raise AppError("invalid_allowed_hosts", f"IPv6 Host 格式無效：{raw_entry}") from None
        if ipv6.scope_id is not None:
            raise AppError("invalid_allowed_hosts", f"IPv6 Host 格式無效：{raw_entry}")
        host = f"[{_format_ipv6_address(ipv6)}]"
        return [_AuthorityPattern(host, None, True)]
    port: int | None = None
    wildcard_port = True
    host_part = entry
    if ":" in entry:
        host_part, port_part = entry.rsplit(":", 1)
        if port_part == "*":
            wildcard_port = True
        else:
            parsed_port = _parse_port_text(port_part)
            if parsed_port is None:
                raise AppError("invalid_allowed_hosts", f"Host 埠號格式無效：{raw_entry}")
            port = parsed_port
            wildcard_port = False
    if not host_part or "*" in host_part:
        raise AppError("invalid_allowed_hosts", f"Host 格式無效：{raw_entry}")
    host = _canonical_validated_host(
        host_part,
        error_code="invalid_allowed_hosts",
        original=raw_entry,
    )
    return [_AuthorityPattern(host, port, wildcard_port)]


def _host_rule_strings(pattern: _AuthorityPattern) -> list[str]:
    if pattern.wildcard_port or pattern.port is None:
        return [f"{pattern.host}:*", pattern.host]
    exact = f"{pattern.host}:{pattern.port}"
    if pattern.port in {80, 443}:
        return [exact, pattern.host]
    return [exact]


def _origin_rule_strings(pattern: _AuthorityPattern, allow_insecure_http: bool) -> list[str]:
    host_for_loopback = pattern.host.strip("[]")
    schemes = ["https"]
    if allow_insecure_http or is_loopback_host(host_for_loopback):
        schemes.append("http")
    out: list[str] = []
    for scheme in schemes:
        if pattern.wildcard_port or pattern.port is None:
            out.extend([f"{scheme}://{pattern.host}:*", f"{scheme}://{pattern.host}"])
        else:
            out.append(f"{scheme}://{pattern.host}:{pattern.port}")
            if (scheme == "https" and pattern.port == 443) or (
                scheme == "http" and pattern.port == 80
            ):
                out.append(f"{scheme}://{pattern.host}")
    return out


def _expand_host_entry(raw_entry: str) -> list[str]:
    patterns = _expand_host_patterns(raw_entry)
    return _dedup_preserve_order(
        item for pattern in patterns for item in _host_rule_strings(pattern)
    )


def _parse_public_url(
    public_url: str,
    *,
    allow_insecure_http: bool,
) -> tuple[str, str, int | None] | None:
    parsed = parse_public_url(public_url, allow_insecure_http=allow_insecure_http)
    if parsed is None:
        return None
    return parsed.scheme, parsed.host, parsed.port


def parse_public_url(
    public_url: str,
    *,
    allow_insecure_http: bool = False,
) -> ParsedPublicUrl | None:
    """Parse a scheme + strict host/authority + optional port public URL."""
    cleaned = public_url.strip()
    if not cleaned:
        return None
    if any(ord(ch) <= 0x20 or ord(ch) > 0x7E for ch in cleaned) or any(
        marker in cleaned for marker in "?#%"
    ):
        raise AppError(
            "invalid_public_url",
            "public URL 格式無效（只允許 scheme、host 與埠號）。",
            hint="請使用例如 https://mcp.example.com 或 https://mcp.example.com:8443。",
        )
    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise AppError(
            "invalid_public_url",
            "public URL 格式無效（只允許 scheme、host 與埠號）。",
            hint="請使用例如 https://mcp.example.com 或 https://mcp.example.com:8443。",
        ) from exc
    scheme = parsed.scheme.lower()
    if (
        scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.path not in {"", "/"}
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        raise AppError(
            "invalid_public_url",
            "public URL 格式無效（只允許 scheme、host 與埠號）。",
            hint="請使用例如 https://mcp.example.com 或 https://mcp.example.com:8443。",
        )
    authority = _parse_host_authority(parsed.netloc)
    if authority is None:
        raise AppError(
            "invalid_public_url",
            "public URL 的主機或埠號格式無效。",
            hint="請使用例如 https://mcp.example.com 或 https://mcp.example.com:8443。",
        )
    host, port = authority
    if scheme == "http" and not is_loopback_host(host) and not allow_insecure_http:
        raise AppError(
            "insecure_public_url",
            "非環回 public URL 必須使用 HTTPS；已拒絕明文 HTTP 設定。",
            hint="請改用 https://...，或明確傳入 --insecure-http 承擔明文風險。",
        )
    return ParsedPublicUrl(scheme=scheme, host=host, port=port)


def _dedup_patterns(patterns: Iterable[_AuthorityPattern]) -> list[_AuthorityPattern]:
    seen: set[tuple[str, int | None, bool]] = set()
    out: list[_AuthorityPattern] = []
    for pattern in patterns:
        key = (pattern.host, pattern.port, pattern.wildcard_port)
        if key not in seen:
            seen.add(key)
            out.append(pattern)
    return out


def _host_matches_patterns(
    patterns: Iterable[_AuthorityPattern],
    host: str,
    port: int | None,
) -> bool:
    for pattern in patterns:
        if pattern.host != host:
            continue
        if pattern.wildcard_port:
            return True
        if port is not None and pattern.port == port:
            return True
        if port is None and pattern.port in {80, 443}:
            return True
    return False


def _origin_matches_patterns(
    patterns: Iterable[_AuthorityPattern],
    *,
    allow_insecure_http: bool,
    scheme: str,
    host: str,
    port: int | None,
) -> bool:
    if scheme == "http" and not (
        allow_insecure_http or is_loopback_host(host.strip("[]"))
    ):
        return False
    for pattern in patterns:
        if pattern.host != host:
            continue
        if pattern.wildcard_port:
            return True
        if port is not None and pattern.port == port:
            return True
        if port is None and (
            (scheme == "https" and pattern.port == 443)
            or (scheme == "http" and pattern.port == 80)
        ):
            return True
    return False


async def _send_plain_error(send: Any, status_code: int, message: str) -> None:
    body = message.encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class StrictAuthorityASGIApp:
    """ASGI middleware enforcing strict, case-insensitive Host/Origin authority matching."""

    def __init__(
        self,
        app: Any,
        *,
        patterns: Iterable[_AuthorityPattern],
        allow_insecure_http: bool = False,
    ) -> None:
        self.app = app
        self.router = getattr(app, "router", None)
        self._patterns = tuple(patterns)
        self._allow_insecure_http = bool(allow_insecure_http)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = list(scope.get("headers") or [])
        host_values = [value for name, value in headers if name.lower() == b"host"]
        if len(host_values) != 1:
            await _send_plain_error(send, 421, "Invalid Host header")
            return
        host_raw = host_values[0].decode("latin-1", errors="replace")
        parsed_host = _parse_host_authority(host_raw)
        if parsed_host is None or not _host_matches_patterns(
            self._patterns, parsed_host[0], parsed_host[1]
        ):
            await _send_plain_error(send, 421, "Invalid Host header")
            return

        origin_values = [value for name, value in headers if name.lower() == b"origin"]
        canonical_origin: bytes | None = None
        if len(origin_values) > 1:
            await _send_plain_error(send, 403, "Invalid Origin header")
            return
        if origin_values:
            origin_raw = origin_values[0].decode("latin-1", errors="replace")
            parsed_origin = _parse_origin_authority(origin_raw)
            if parsed_origin is None or not _origin_matches_patterns(
                self._patterns,
                allow_insecure_http=self._allow_insecure_http,
                scheme=parsed_origin[0],
                host=parsed_origin[1],
                port=parsed_origin[2],
            ):
                await _send_plain_error(send, 403, "Invalid Origin header")
                return
            scheme, origin_host, origin_port = parsed_origin
            canonical_origin = (
                f"{scheme}://{origin_host}:{origin_port}"
                if origin_port is not None
                else f"{scheme}://{origin_host}"
            ).encode("ascii")

        host, port = parsed_host
        canonical_host = (f"{host}:{port}" if port is not None else host).encode("ascii")
        new_headers: list[tuple[bytes, bytes]] = []
        for name, value in headers:
            lower_name = name.lower()
            if lower_name == b"host":
                new_headers.append((name, canonical_host))
            elif lower_name == b"origin" and canonical_origin is not None:
                new_headers.append((name, canonical_origin))
            else:
                new_headers.append((name, value))
        new_scope = dict(scope)
        new_scope["headers"] = new_headers
        await self.app(new_scope, receive, send)


def _dedup_preserve_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def build_authenticated_http_app(
    server: MCPServer,
    *,
    host: str = "127.0.0.1",
    allow_remote: bool = False,
    auth_token: str = "",
    no_auth: bool = False,
    has_tls: bool = False,
    trust_proxy: bool = False,
    allow_insecure_http: bool = False,
    public_url: str = "",
    allowed_hosts: Iterable[str] | None = None,
) -> Any:
    """Build Streamable HTTP ASGI app with default loopback auth and strict non-loopback guards."""
    bind_host = str(host or "").strip().strip("[]").strip()
    if "%" in bind_host:
        raise AppError(
            "invalid_host",
            f"Host 格式無效（不支援 IPv6 scope_id）：{host}",
            hint="請移除 IPv6 %zone 後綴，例如改用 `::1` 或 `::ffff:127.0.0.1`。",
        )
    token = (auth_token or os.environ.get(HTTP_TOKEN_ENV, "")).strip()
    loopback = is_loopback_host(host)

    if not loopback:
        if no_auth or not allow_remote:
            raise AppError(
                "remote_http_forbidden",
                f"拒絕將未授權的 HTTP MCP 綁定至非本機位址：{host}",
                hint=(
                    f"若確需遠端存取，請先設定至少 16 字元的 {HTTP_TOKEN_ENV}，加上 --allow-remote，"
                    "並置於 HTTPS 反向代理或傳入 --ssl-certfile / --ssl-keyfile 之後。"
                ),
            )
        _validate_http_token(token)
        if not has_tls and not trust_proxy and not allow_insecure_http:
            raise AppError(
                "tls_required",
                f"拒絕對非本機位址（{host}）啟動明文 HTTP。",
                hint=(
                    "請使用 --ssl-certfile / --ssl-keyfile，或在已配置 HTTPS 反向代理時傳入 "
                    "--trust-proxy；若明確接受明文風險，才使用 --insecure-http。"
                ),
            )
        if not has_tls and not trust_proxy:
            print(
                f"[cityu-tronclass-mcp] WARNING: 正在未啟用 TLS 的非本機位址（{host}）啟動明文 HTTP。"
                "Bearer Token 與所有回應都會以明文傳輸；請盡快改為 HTTPS。",
                file=sys.stderr,
            )
    elif not no_auth and not token:
        token = secrets.token_urlsafe(24)
        print(
            f"[cityu-tronclass-mcp] 本機 Streamable HTTP 已自動啟用 Bearer 驗證。本次暫時 Token：{token}",
            file=sys.stderr,
        )
    elif not no_auth:
        _validate_http_token(token)

    explicit_hosts = [item.strip() for item in (allowed_hosts or []) if item.strip()]
    public_origin = (
        _parse_public_url(public_url, allow_insecure_http=allow_insecure_http)
        if public_url
        else None
    )
    patterns: list[_AuthorityPattern] = []
    if loopback:
        patterns.extend(
            [
                _AuthorityPattern("127.0.0.1", None, True),
                _AuthorityPattern("localhost", None, True),
                _AuthorityPattern("[::1]", None, True),
            ]
        )
        bind_lit = _canonical_host_literal(host)
        if bind_lit:
            patterns.append(_AuthorityPattern(bind_lit, None, True))
        for item in explicit_hosts:
            patterns.extend(_expand_host_patterns(item))
        if public_origin is not None:
            _scheme, public_host, public_port = public_origin
            patterns.append(
                _AuthorityPattern(
                    public_host,
                    public_port,
                    wildcard_port=public_port is None,
                )
            )
    else:
        for item in explicit_hosts:
            patterns.extend(_expand_host_patterns(item))
        if public_origin is not None:
            _scheme, public_host, public_port = public_origin
            patterns.append(
                _AuthorityPattern(
                    public_host,
                    public_port,
                    wildcard_port=public_port is None,
                )
            )
        if not _is_unspecified_host(host):
            bind_lit = _canonical_host_literal(host)
            if bind_lit:
                patterns.append(_AuthorityPattern(bind_lit, None, True))
        if not patterns:
            raise AppError(
                "allowed_hosts_required",
                f"綁定至萬用位址（{host}）時必須指定允許的 Host 白名單。",
                hint=(
                    "請傳入 `--public-url https://your.domain` 或 `--allowed-hosts your.domain`；"
                    "若為本機容器埠映射（如 127.0.0.1:8765:8765），請設定 "
                    "`--allowed-hosts 127.0.0.1,localhost,[::1]`。"
                ),
            )
    patterns = _dedup_patterns(patterns)
    host_patterns = _dedup_preserve_order(
        item for pattern in patterns for item in _host_rule_strings(pattern)
    )
    origin_patterns = _dedup_preserve_order(
        item
        for pattern in patterns
        for item in _origin_rule_strings(pattern, allow_insecure_http)
    )
    security_settings = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=host_patterns,
        allowed_origins=origin_patterns,
    )
    app = server.streamable_http_app(host=host, transport_security=security_settings)
    from .download_links import attach_asgi_download_route, get_download_broker

    broker = get_download_broker(server)
    if broker is not None:
        broker.requires_bearer_token = False
        attach_asgi_download_route(app, broker)
    guarded_app = StrictAuthorityASGIApp(
        app,
        patterns=patterns,
        allow_insecure_http=allow_insecure_http,
    )
    if no_auth:
        return guarded_app
    return BearerTokenASGIApp(
        guarded_app,
        token,
        allow_download_paths=broker is not None,
    )
