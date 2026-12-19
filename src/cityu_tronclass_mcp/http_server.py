"""Authenticated ASGI wrapper for Streamable HTTP MCP transport."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import sys
from collections.abc import Iterable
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
    normalized = host.strip().lower().strip("[]")
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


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


def _canonical_host_literal(raw_host: str) -> str:
    cleaned = raw_host.strip().lower().strip("[]")
    if not cleaned:
        return ""
    try:
        parsed_ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return cleaned
    if isinstance(parsed_ip, ipaddress.IPv6Address):
        return f"[{parsed_ip.compressed}]"
    return str(parsed_ip)


def _is_unspecified_host(raw_host: str) -> bool:
    cleaned = raw_host.strip().lower().strip("[]")
    if cleaned in {"", "*", "0.0.0.0", "::"}:
        return True
    try:
        return ipaddress.ip_address(cleaned).is_unspecified
    except ValueError:
        return False


def _expand_host_entry(raw_entry: str) -> list[str]:
    entry = raw_entry.strip().lower()
    if not entry:
        return []
    if entry == "*" or entry.startswith("*.") or entry == "*:*":
        raise AppError(
            "invalid_allowed_hosts",
            f"不支援萬用字元 Host 設定：{raw_entry}",
            hint="請明確指定允許的主機名稱或 IP（例如 `mcp.example.com` 或 `127.0.0.1,localhost,[::1]`）。",
        )
    if entry.startswith("["):
        bracket_end = entry.find("]")
        if bracket_end == -1:
            raise AppError("invalid_allowed_hosts", f"IPv6 Host 格式無效：{raw_entry}")
        ipv6_lit = _canonical_host_literal(entry[1:bracket_end])
        rest = entry[bracket_end + 1 :]
        if not rest:
            return [f"{ipv6_lit}:*", ipv6_lit]
        if rest == ":*" or re.fullmatch(r":\d{1,5}", rest):
            return [f"{ipv6_lit}{rest}"]
        raise AppError("invalid_allowed_hosts", f"IPv6 Host 埠號格式無效：{raw_entry}")

    # Bare IPv6 address without brackets (contains >=2 colons)
    if entry.count(":") >= 2:
        ipv6_lit = _canonical_host_literal(entry)
        return [f"{ipv6_lit}:*", ipv6_lit]

    if ":" in entry:
        base, port_part = entry.rsplit(":", 1)
        host_lit = _canonical_host_literal(base)
        if not host_lit or (port_part != "*" and not port_part.isdigit()):
            raise AppError("invalid_allowed_hosts", f"Host 埠號格式無效：{raw_entry}")
        return [f"{host_lit}:{port_part}"]

    host_lit = _canonical_host_literal(entry)
    return [f"{host_lit}:*", host_lit] if host_lit else []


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
    parsed_public = urlparse(public_url) if public_url else None
    public_host_lit = (
        _canonical_host_literal(parsed_public.hostname)
        if parsed_public and parsed_public.hostname
        else ""
    )
    if loopback:
        host_patterns = [
            "127.0.0.1:*",
            "127.0.0.1",
            "localhost:*",
            "localhost",
            "[::1]:*",
            "[::1]",
        ]
        origin_patterns = [
            "http://127.0.0.1:*",
            "http://127.0.0.1",
            "https://127.0.0.1:*",
            "https://127.0.0.1",
            "http://localhost:*",
            "http://localhost",
            "https://localhost:*",
            "https://localhost",
            "http://[::1]:*",
            "http://[::1]",
            "https://[::1]:*",
            "https://[::1]",
        ]
    else:
        raw_host_patterns: list[str] = []
        for item in explicit_hosts:
            raw_host_patterns.extend(_expand_host_entry(item))
        if public_host_lit:
            raw_host_patterns.extend([f"{public_host_lit}:*", public_host_lit])
        if not _is_unspecified_host(host):
            bind_lit = _canonical_host_literal(host)
            if bind_lit:
                raw_host_patterns.extend([f"{bind_lit}:*", bind_lit])

        host_patterns = _dedup_preserve_order(raw_host_patterns)
        if not host_patterns:
            raise AppError(
                "allowed_hosts_required",
                f"綁定至萬用位址（{host}）時必須指定允許的 Host 白名單。",
                hint=(
                    "請傳入 `--public-url https://your.domain` 或 `--allowed-hosts your.domain`；"
                    "若為本機容器埠映射（如 127.0.0.1:8765:8765），請設定 "
                    "`--allowed-hosts 127.0.0.1,localhost,[::1]`。"
                ),
            )

        schemes: list[str] = ["https"]
        if allow_insecure_http or (parsed_public and parsed_public.scheme == "http"):
            schemes.append("http")
        raw_origins: list[str] = []
        if parsed_public and parsed_public.scheme in {"http", "https"} and parsed_public.netloc:
            raw_origins.append(f"{parsed_public.scheme}://{parsed_public.netloc.lower()}")
        for item in host_patterns:
            for scheme in schemes:
                raw_origins.append(f"{scheme}://{item}")
        origin_patterns = _dedup_preserve_order(raw_origins)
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
    if no_auth:
        return app
    return BearerTokenASGIApp(app, token, allow_download_paths=broker is not None)
