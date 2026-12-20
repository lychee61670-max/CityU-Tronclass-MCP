"""Regression tests for Issue #13 P2-03 and P2-04."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from cityu_tronclass_mcp import cli, http_server
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.vault import SessionVault

TOKEN = "p2-03-04-loopback-http-token-123456"
INIT_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "1.0"},
    },
}


def _headers(token: str, *, host: str, origin: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Host": host,
        "Origin": origin,
    }


@pytest.mark.parametrize(
    ("bind_host", "host_header", "origin"),
    [
        ("127.0.0.2", "127.0.0.2:8765", "http://127.0.0.2:8765"),
        ("127.0.1.1", "127.0.1.1:8765", "http://127.0.1.1:8765"),
        (
            "::ffff:127.0.0.1",
            "[::ffff:127.0.0.1]:8765",
            "http://[::ffff:127.0.0.1]:8765",
        ),
        (
            " [::ffff:127.0.0.1] ",
            "[::ffff:7f00:1]:8765",
            "http://[::ffff:7f00:1]:8765",
        ),
    ],
)
def test_p2_03_non_default_loopback_bind_is_allowed_in_host_whitelist(
    isolated_env: Path,
    bind_host: str,
    host_header: str,
    origin: str,
) -> None:
    paths = resolve_paths()
    srv = build_server(paths=paths, vault=SessionVault(paths))
    app = http_server.build_authenticated_http_app(srv, host=bind_host, auth_token=TOKEN)
    headers = _headers(TOKEN, host=host_header, origin=origin)

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        mcp_response = client.post("/mcp", headers=headers, json=INIT_BODY)
        assert mcp_response.status_code == 200

        download_response = client.get(
            "/downloads/" + "a" * 40,
            headers={"Host": host_header},
        )
        assert download_response.status_code == 404


def test_p2_03_non_default_loopback_does_not_open_unrelated_hosts(isolated_env: Path) -> None:
    paths = resolve_paths()
    srv = build_server(paths=paths, vault=SessionVault(paths))
    app = http_server.build_authenticated_http_app(srv, host="127.0.0.2", auth_token=TOKEN)
    headers = _headers(
        TOKEN,
        host="127.0.0.3:8765",
        origin="http://127.0.0.3:8765",
    )

    with TestClient(app, base_url="http://127.0.0.2:8765") as client:
        assert client.post("/mcp", headers=headers, json=INIT_BODY).status_code == 421
        assert (
            client.get(
                "/downloads/" + "a" * 40,
                headers={"Host": "127.0.0.3:8765"},
            ).status_code
            == 421
        )


@pytest.mark.parametrize(
    ("raw_host", "expected_host", "extra_args"),
    [
        ("[::1]", "::1", []),
        (" 127.0.0.1 ", "127.0.0.1", []),
        (" [::1] ", "::1", []),
        (
            "[::]",
            "::",
            ["--allow-remote", "--trust-proxy", "--allowed-hosts", "localhost"],
        ),
    ],
)
def test_p2_04_cli_normalizes_host_before_uvicorn(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw_host: str,
    expected_host: str,
    extra_args: list[str],
) -> None:
    captured_http: dict[str, Any] = {}
    captured_uvicorn: dict[str, Any] = {}

    monkeypatch.setattr(cli, "build_server", lambda **kwargs: object())
    monkeypatch.setattr(
        cli,
        "build_authenticated_http_app",
        lambda _server, **kwargs: (captured_http.update(kwargs), object())[1],
    )
    monkeypatch.setattr(
        "uvicorn.run",
        lambda _app, **kwargs: captured_uvicorn.update(kwargs),
    )

    rc = cli.main(
        [
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            raw_host,
            *extra_args,
        ]
    )

    assert rc == 0
    assert captured_http["host"] == raw_host
    assert captured_uvicorn["host"] == expected_host
