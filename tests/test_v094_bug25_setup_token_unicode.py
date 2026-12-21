"""Regression tests for Issue #14 BUG-25: non-ASCII setup token comparisons."""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from cityu_tronclass_mcp import config, setup_web
from cityu_tronclass_mcp.vault import SessionVault


class _ExplodingAuth:
    """Fail loudly if a rejected setup token ever reaches an auth endpoint."""

    def login_with_password(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("login endpoint must not be reached with an invalid setup token")

    def import_cookie_header(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("cookie import endpoint must not be reached with an invalid setup token")


def _header_value(token: str) -> str:
    """Encode a Unicode token as raw UTF-8 bytes carried in a Latin-1 HTTP header."""
    return token.encode("utf-8").decode("latin-1")


def _start_server(
    *,
    setup_token: str,
) -> tuple[Any, threading.Thread, str, urllib.request.OpenerDirector]:
    server = setup_web._make_setup_server(
        vault=SessionVault(config.resolve_paths()),
        auth=_ExplodingAuth(),
        port=0,
        setup_token=setup_token,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return server, thread, base, opener


def _stop_server(server: Any, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5.0)


def _request(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    method: str = "GET",
    fields: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    data = None
    request_headers = dict(headers or {})
    if fields is not None:
        data = urllib.parse.urlencode(fields).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    request = urllib.request.Request(
        url,
        data=data,
        headers=request_headers,
        method=method,
    )
    try:
        with opener.open(request, timeout=5.0) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _post_form(
    opener: urllib.request.OpenerDirector,
    base: str,
    path: str,
    fields: dict[str, str] | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    merged_headers = {"Origin": base}
    merged_headers.update(headers or {})
    return _request(
        opener,
        base + path,
        method="POST",
        fields=fields if fields is not None else {},
        headers=merged_headers,
    )


def _session_auth_with_header(
    opener: urllib.request.OpenerDirector,
    base: str,
    setup_token: str,
) -> tuple[int, dict[str, Any]]:
    status, raw = _post_form(
        opener,
        base,
        "/api/session-auth",
        headers={"X-Setup-Token": setup_token},
    )
    return status, json.loads(raw.decode("utf-8"))


def _assert_html_unauthenticated(opener: urllib.request.OpenerDirector, base: str) -> None:
    status, raw = _request(opener, base + "/")
    assert status == 200
    assert 'const CSRF = "";' in raw.decode("utf-8")


def test_bug25_non_ascii_form_token_session_auth_returns_403_without_disconnect(
    isolated_env: Path,
) -> None:
    server, thread, base, opener = _start_server(setup_token="ascii-setup-token-123456")
    try:
        for wrong_token in ("測試無效權杖", "測試無效權杖-Ω", "café-已拒絕"):
            status, raw = _post_form(
                opener,
                base,
                "/api/session-auth",
                {"setup_token": wrong_token},
            )
            assert status == 403
            payload = json.loads(raw.decode("utf-8"))
            assert payload == {
                "ok": False,
                "error": {"message": "Invalid setup token"},
            }

        # The handler thread and server remain healthy after non-ASCII bad tokens.
        status, raw = _post_form(
            opener,
            base,
            "/api/session-auth",
            {"setup_token": "ascii-setup-token-123456"},
        )
        assert status == 200
        payload = json.loads(raw.decode("utf-8"))
        assert payload["ok"] is True
        assert payload["csrf_token"]

        status, raw = _post_form(
            opener,
            base,
            "/api/session-auth",
            {"setup_token": "another-無效-token"},
        )
        assert status == 403
        assert json.loads(raw.decode("utf-8"))["error"]["message"] == "Invalid setup token"
    finally:
        _stop_server(server, thread)


@pytest.mark.parametrize(
    "bad_header_token",
    [
        "café-ÿþ",
        _header_value("測試無效權杖"),
        _header_value("測試無效權杖-Ω"),
    ],
)
def test_bug25_non_ascii_header_token_rejected_on_get_and_session_auth(
    isolated_env: Path,
    bad_header_token: str,
) -> None:
    server, thread, base, opener = _start_server(setup_token="ascii-setup-token-123456")
    try:
        # Call site in do_GET: page still renders normally as unauthenticated.
        status, raw = _request(
            opener,
            base + "/",
            headers={"X-Setup-Token": bad_header_token},
        )
        assert status == 200
        page = raw.decode("utf-8")
        assert "CityU-Tronclass-MCP" in page
        assert 'const CSRF = "";' in page

        # Call site in do_POST for /api/session-auth.
        status, raw = _post_form(
            opener,
            base,
            "/api/session-auth",
            headers={"X-Setup-Token": bad_header_token},
        )
        assert status == 403
        assert json.loads(raw.decode("utf-8")) == {
            "ok": False,
            "error": {"message": "Invalid setup token"},
        }

        # Header token takes precedence over a valid form token as well.
        status, raw = _post_form(
            opener,
            base,
            "/api/session-auth",
            {"setup_token": "ascii-setup-token-123456"},
            headers={"X-Setup-Token": bad_header_token},
        )
        assert status == 403
        assert json.loads(raw.decode("utf-8"))["error"]["message"] == "Invalid setup token"
    finally:
        _stop_server(server, thread)


@pytest.mark.parametrize("path", ["/api/import-cookie", "/api/logout"])
@pytest.mark.parametrize("carrier", ["header", "form"])
def test_bug25_non_ascii_token_rejected_on_other_post_routes(
    isolated_env: Path,
    path: str,
    carrier: str,
) -> None:
    server, thread, base, opener = _start_server(setup_token="ascii-setup-token-123456")
    try:
        status, payload = _session_auth_with_header(
            opener,
            base,
            server.setup_token,
        )
        assert status == 200
        csrf = payload["csrf_token"]

        fields = {"csrf_token": csrf}
        headers: dict[str, str] = {}
        bad_token = "測試無效權杖-Ω"
        if carrier == "header":
            headers["X-Setup-Token"] = _header_value(bad_token)
        else:
            fields["setup_token"] = bad_token

        # Call site in do_POST after CSRF validation (shared by all other routes).
        status, raw = _post_form(opener, base, path, fields, headers=headers)
        assert status == 403
        assert json.loads(raw.decode("utf-8")) == {
            "ok": False,
            "error": {"message": "Invalid setup token"},
        }
    finally:
        _stop_server(server, thread)


def test_bug25_configured_non_ascii_token_accepted_on_all_routes(
    isolated_env: Path,
) -> None:
    token = "設定-測試-權杖-Ω"
    wrong_token = "設定-測試-權杖-Ψ"
    server, thread, base, opener = _start_server(setup_token=token)
    try:
        # GET page: a non-ASCII header token never crashes and stays unauthenticated.
        status, raw = _request(
            opener,
            base + "/",
            headers={"X-Setup-Token": _header_value(wrong_token)},
        )
        assert status == 200
        assert 'const CSRF = "";' in raw.decode("utf-8")

        # POST /api/session-auth: both header and form carriers with non-ASCII tokens.
        status, payload = _post_form(
            opener,
            base,
            "/api/session-auth",
            {"setup_token": wrong_token},
        )
        assert status == 403
        assert json.loads(payload.decode("utf-8"))["error"]["message"] == "Invalid setup token"

        status, raw = _post_form(
            opener,
            base,
            "/api/session-auth",
            {"setup_token": token},
        )
        assert status == 200
        payload = json.loads(raw.decode("utf-8"))
        assert payload["ok"] is True
        assert payload["csrf_token"]

        status, raw = _post_form(
            opener,
            base,
            "/api/session-auth",
            headers={"X-Setup-Token": _header_value(wrong_token)},
        )
        assert status == 403

        # POST other routes: a wrong non-ASCII header is rejected on the shared gate.
        status, payload = _post_form(
            opener,
            base,
            "/api/session-auth",
            {"setup_token": token},
        )
        assert status == 200
        csrf = json.loads(payload.decode("utf-8"))["csrf_token"]
        status, raw = _post_form(
            opener,
            base,
            "/api/logout",
            {"csrf_token": csrf},
            headers={"X-Setup-Token": _header_value(wrong_token)},
        )
        assert status == 403

        # Correct non-ASCII form token passes on the shared post-CSRF gate.
        status, raw = _post_form(
            opener,
            base,
            "/api/logout",
            {"csrf_token": csrf, "setup_token": token},
        )
        assert status == 200
        assert json.loads(raw.decode("utf-8"))["ok"] is True
    finally:
        _stop_server(server, thread)


def test_bug25_configured_latin1_non_ascii_token_accepted_via_header_all_routes(
    isolated_env: Path,
) -> None:
    token = "café-ÿþ-£¥"
    wrong_token = "café-ÿþ-£¤"
    server, thread, base, opener = _start_server(setup_token=token)
    try:
        status, raw = _request(
            opener,
            base + "/",
            headers={"X-Setup-Token": wrong_token},
        )
        assert status == 200
        assert 'const CSRF = "";' in raw.decode("utf-8")

        status, raw = _request(
            opener,
            base + "/",
            headers={"X-Setup-Token": token},
        )
        assert status == 200
        assert re.search(r'const CSRF = "([^"]+)";', raw.decode("utf-8")) is not None

        status, payload = _session_auth_with_header(opener, base, wrong_token)
        assert status == 403
        assert payload["error"]["message"] == "Invalid setup token"

        status, payload = _session_auth_with_header(opener, base, token)
        assert status == 200
        assert payload["ok"] is True
        assert payload["csrf_token"]

        status, raw = _post_form(
            opener,
            base,
            "/api/logout",
            {"csrf_token": payload["csrf_token"]},
            headers={"X-Setup-Token": wrong_token},
        )
        assert status == 403

        status, payload = _session_auth_with_header(opener, base, token)
        assert status == 200
        status, raw = _post_form(
            opener,
            base,
            "/api/logout",
            {"csrf_token": payload["csrf_token"]},
            headers={"X-Setup-Token": token},
        )
        assert status == 200
        assert json.loads(raw.decode("utf-8"))["ok"] is True

        status, payload = _session_auth_with_header(opener, base, token)
        assert status == 200
        status, raw = _post_form(
            opener,
            base,
            "/api/logout",
            {"csrf_token": payload["csrf_token"], "setup_token": token},
        )
        assert status == 200
        assert json.loads(raw.decode("utf-8"))["ok"] is True
    finally:
        _stop_server(server, thread)


def test_bug25_empty_token_rejected_and_correct_ascii_token_accepted(
    isolated_env: Path,
) -> None:
    token = "ascii-setup-token-123456"
    server, thread, base, opener = _start_server(setup_token=token)
    try:
        # Empty / missing token is rejected on GET.
        _assert_html_unauthenticated(opener, base)
        status, raw = _request(
            opener,
            base + "/",
            headers={"X-Setup-Token": ""},
        )
        assert status == 200
        assert 'const CSRF = "";' in raw.decode("utf-8")

        # Empty / missing / whitespace token is rejected on session-auth.
        for fields in ({}, {"setup_token": ""}, {"setup_token": "   "}):
            status, raw = _post_form(opener, base, "/api/session-auth", fields)
            assert status == 403
            assert json.loads(raw.decode("utf-8"))["error"]["message"] == "Invalid setup token"

        # Correct ASCII token passes on GET and session-auth.
        status, raw = _request(
            opener,
            base + "/",
            headers={"X-Setup-Token": token},
        )
        assert status == 200
        assert re.search(r'const CSRF = "([^"]+)";', raw.decode("utf-8")) is not None

        status, payload = _session_auth_with_header(opener, base, token)
        assert status == 200
        assert payload["ok"] is True

        status, raw = _post_form(
            opener,
            base,
            "/api/session-auth",
            {"setup_token": token},
        )
        assert status == 200
        csrf = json.loads(raw.decode("utf-8"))["csrf_token"]

        # Empty token is rejected on the shared post-CSRF gate.
        for fields, headers in (
            ({"csrf_token": csrf}, {}),
            ({"csrf_token": csrf, "setup_token": ""}, {}),
            ({"csrf_token": csrf}, {"X-Setup-Token": ""}),
        ):
            status, raw = _post_form(
                opener,
                base,
                "/api/logout",
                fields,
                headers=headers,
            )
            assert status == 403
            assert json.loads(raw.decode("utf-8"))["error"]["message"] == "Invalid setup token"

        # Correct token passes on the shared post-CSRF gate via header and form.
        status, raw = _post_form(
            opener,
            base,
            "/api/logout",
            {"csrf_token": csrf},
            headers={"X-Setup-Token": token},
        )
        assert status == 200
        assert json.loads(raw.decode("utf-8"))["ok"] is True

        status, payload = _session_auth_with_header(opener, base, token)
        assert status == 200
        status, raw = _post_form(
            opener,
            base,
            "/api/logout",
            {"csrf_token": payload["csrf_token"], "setup_token": token},
        )
        assert status == 200
        assert json.loads(raw.decode("utf-8"))["ok"] is True
    finally:
        _stop_server(server, thread)


def test_bug25_setup_token_comparison_uses_constant_time_compare_digest_on_utf8_bytes(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = "café-ÿþ-£¥"
    wrong_token = "café-ÿþ-£¤"
    server, thread, base, opener = _start_server(setup_token=token)
    calls: list[tuple[Any, Any]] = []
    real_compare_digest = setup_web.secrets.compare_digest

    def spy_compare_digest(left: Any, right: Any) -> bool:
        calls.append((left, right))
        return real_compare_digest(left, right)

    monkeypatch.setattr(setup_web.secrets, "compare_digest", spy_compare_digest)
    try:
        status, _raw = _request(
            opener,
            base + "/",
            headers={"X-Setup-Token": wrong_token},
        )
        assert status == 200
        status, _raw = _request(
            opener,
            base + "/",
            headers={"X-Setup-Token": token},
        )
        assert status == 200

        status, raw = _post_form(
            opener,
            base,
            "/api/session-auth",
            {"setup_token": wrong_token},
        )
        assert status == 403
        status, raw = _post_form(
            opener,
            base,
            "/api/session-auth",
            {"setup_token": token},
        )
        assert status == 200
        csrf = json.loads(raw.decode("utf-8"))["csrf_token"]

        status, raw = _post_form(
            opener,
            base,
            "/api/logout",
            {"csrf_token": csrf, "setup_token": wrong_token},
        )
        assert status == 403

        calls_before_empty = len(calls)
        status, raw = _post_form(
            opener,
            base,
            "/api/logout",
            {"csrf_token": csrf, "setup_token": ""},
        )
        assert status == 403
        assert len(calls) == calls_before_empty

        status, raw = _post_form(
            opener,
            base,
            "/api/logout",
            {"csrf_token": csrf},
            headers={"X-Setup-Token": token},
        )
        assert status == 200
    finally:
        _stop_server(server, thread)

    assert len(calls) == 6
    expected_bytes = token.encode("utf-8")
    for left, right in calls:
        assert isinstance(left, bytes)
        assert isinstance(right, bytes)
        assert right == expected_bytes
        left.decode("utf-8")
    assert sum(1 for left, right in calls if left == right) == 3
