"""Authenticated ASGI wrapper for Streamable HTTP MCP transport."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import sys
from typing import Any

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

        headers = {k.lower(): v for k, v in (scope.get("headers") or [])}
        raw_auth = headers.get(b"authorization", b"").decode("latin-1").strip()
        provided = ""
        if raw_auth.lower().startswith("bearer "):
            provided = raw_auth[7:].strip()

        if not provided or not secrets.compare_digest(provided, self._token):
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

    security_settings = (
        TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
            allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
        )
        if loopback
        else None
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
