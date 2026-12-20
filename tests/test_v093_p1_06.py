"""Regression tests for Issue #13 P1-06: Cookie headers with trailing newlines."""

from __future__ import annotations

import io
import json
import threading
import urllib.parse
import urllib.request
from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import cli, config, setup_web
from cityu_tronclass_mcp.auth import KeycloakCasAuth, parse_cookie_header
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.vault import SessionVault, account_key_from_identifier


@pytest.mark.parametrize(
    ("raw_header", "expected"),
    [
        ("session=abc123\n", [("session", "abc123")]),
        ("session=abc123\r\n", [("session", "abc123")]),
        (" session=abc123 \r\n", [("session", "abc123")]),
        (
            "\r\nCookie: session=abc123; _cap_global=xyz\r\n\r\n",
            [("session", "abc123"), ("_cap_global", "xyz")],
        ),
    ],
)
def test_parse_cookie_header_allows_surrounding_newlines(
    raw_header: str,
    expected: list[tuple[str, str]],
) -> None:
    cookies = parse_cookie_header(raw_header)
    assert [(cookie.name, cookie.value) for cookie in cookies] == expected


@pytest.mark.parametrize(
    "raw_header",
    [
        "session=abc123\nother=1",
        "session=abc123\r\nother=1",
        "session=abc123\rX-Evil: 1",
        "session=abc123\tother=1",
        "session=abc123\t",
        "session=abc123\x00",
        "session=abc123\x7f",
        "\r\n   \n",
    ],
)
def test_parse_cookie_header_still_rejects_controls_and_blank_input(
    raw_header: str,
) -> None:
    with pytest.raises(AppError) as exc_info:
        parse_cookie_header(raw_header)
    assert exc_info.value.code == "invalid_cookie"


def test_import_cookie_header_accepts_pasted_trailing_newline() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(200, json={"username": "B22091234"})
        return httpx.Response(404)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    record = auth.import_cookie_header(
        "Cookie: session=pasted123; _cap_global=xyz\r\n",
        verify=True,
    )

    assert record.account_key == account_key_from_identifier("B22091234")
    assert [(cookie.name, cookie.value) for cookie in record.cookies] == [
        ("session", "pasted123"),
        ("_cap_global", "xyz"),
    ]


def test_cli_login_cookie_stdin_accepts_trailing_newline(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        KeycloakCasAuth,
        "_verify_session",
        lambda self, client: {"username": "B22091234"},
    )
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("Cookie: session=abc123; _cap_global=xyz\r\n"))

    assert cli.main(["login", "--cookie-stdin"]) == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert captured.err == ""

    reloaded = SessionVault(config.resolve_paths()).load()
    assert reloaded is not None
    assert reloaded.account_key == account_key_from_identifier("B22091234")
    assert [(cookie.name, cookie.value) for cookie in reloaded.cookies] == [
        ("session", "abc123"),
        ("_cap_global", "xyz"),
    ]


def test_setup_web_paste_cookie_accepts_trailing_newline(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        KeycloakCasAuth,
        "_verify_session",
        lambda self, client: {"username": "B22091234"},
    )
    vault = SessionVault(config.resolve_paths())
    auth = KeycloakCasAuth()
    srv = setup_web._make_setup_server(vault=vault, auth=auth, port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        auth_req = urllib.request.Request(
            base + "/api/session-auth",
            data=b"",
            headers={"Origin": base, "X-Setup-Token": srv.setup_token},
            method="POST",
        )
        with opener.open(auth_req, timeout=5.0) as resp:
            csrf = json.loads(resp.read().decode("utf-8"))["csrf_token"]
        import_req = urllib.request.Request(
            base + "/api/import-cookie",
            data=urllib.parse.urlencode(
                {
                    "csrf_token": csrf,
                    "cookie_header": "Cookie: session=pasted123; _cap_global=xyz\r\n",
                }
            ).encode("utf-8"),
            headers={
                "Origin": base,
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Setup-Token": srv.setup_token,
            },
            method="POST",
        )
        with opener.open(import_req, timeout=5.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5.0)

    reloaded = vault.load()
    assert reloaded is not None
    assert reloaded.account_key == account_key_from_identifier("B22091234")
    assert [(cookie.name, cookie.value) for cookie in reloaded.cookies] == [
        ("session", "pasted123"),
        ("_cap_global", "xyz"),
    ]
