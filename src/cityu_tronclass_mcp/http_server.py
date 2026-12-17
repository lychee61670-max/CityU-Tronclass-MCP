"""Authenticated ASGI wrapper for Streamable HTTP MCP transport."""

from __future__ import annotations

import ipaddress
import json
import os
import secrets
import sys
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from .errors import AppError

HTTP_TOKEN_ENV = "CITYU_TRONCLASS_MCP_HTTP_TOKEN"


def is_loopback_host(host: str) -> bool:
    """Return True if `host` binds strictly to a loopback interface."""
    normalized = host.strip().lower().strip("[]")
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


class BearerTokenASGIApp:
    """ASGI 3.0 middleware enforcing `Authorization: Bearer <token>` on HTTP requests."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self._token = token
        self.auth_token = token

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
        if len(token) < 16:
            raise AppError(
                "http_auth_required",
                "非本機 HTTP 監聽必須提供至少 16 字元的 Bearer Token。",
                hint=f"請設定環境變數 {HTTP_TOKEN_ENV}（至少 16 字元）後重試。",
            )
        if not has_tls and not trust_proxy:
            print(
                f"[cityu-tronclass-mcp] WARNING: 正在未啟用 TLS 的非本機位址（{host}）啟動明文 HTTP。"
                "請在前面部署 HTTPS 反向代理（並加上 --trust-proxy）或傳入 --ssl-certfile / --ssl-keyfile。",
                file=sys.stderr,
            )
    elif not no_auth and not token:
        token = secrets.token_urlsafe(24)
        print(
            f"[cityu-tronclass-mcp] 本機 Streamable HTTP 已自動啟用 Bearer 驗證。本次暫時 Token：{token}",
            file=sys.stderr,
        )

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
    if no_auth:
        return app
    return BearerTokenASGIApp(app, token)
