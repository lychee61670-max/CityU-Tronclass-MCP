"""Regression tests for Issue #16 library findings (LIB-03, LIB-05, LIB-08, XM-01)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config, library_account, library_login
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import (
    LibraryAccountClient,
    _classify_primo_error,
    _safe_url_host,
)
from cityu_tronclass_mcp.library_login import (
    _primo_http_status_text_indicates_error,
    _primo_payload_indicates_error,
    _primo_status_text_indicates_error,
    _primo_status_value_is_explicit_success,
    _select_library_page_ws,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

_UNICODE_DIGIT_VALUES = ("²", "①", "١٢٣", "１２３", "𝟙𝟚𝟛")


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="issue16-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _client_with_handler(handler: Any) -> LibraryAccountClient:
    return LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))


def _client_with_payload(payload: dict[str, Any]) -> LibraryAccountClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    return _client_with_handler(handler)


# --- LIB-03: specific error message fields outrank generic message -----------


@pytest.mark.parametrize(
    ("payload", "expected_message"),
    [
        (
            {
                "status": "FAILED",
                "message": "Loan request could not be completed",
                "errorMessage": "Session expired",
                "data": {},
            },
            "Session expired",
        ),
        (
            {
                "status": "FAILED",
                "message": "Loan request could not be completed",
                "errMessage": "Token expired",
                "data": {},
            },
            "Token expired",
        ),
        (
            {
                "status": "FAILED",
                "message": "Loan request could not be completed",
                "errMsg": "Session has expired",
                "data": {},
            },
            "Session has expired",
        ),
        (
            {
                "status": "FAILED",
                "detail": "Generic detail",
                "message": "Session expired",
                "data": {},
            },
            "Session expired",
        ),
        (
            {
                "status": "FAILED",
                "errMessage": "Session expired",
                "errMsg": "Token expired",
                "message": "Generic failure",
                "data": {},
            },
            "Session expired",
        ),
    ],
)
def test_lib03_specific_error_message_fields_outrank_generic_message(
    payload: dict[str, Any],
    expected_message: str,
) -> None:
    assert _classify_primo_error(payload) == (True, "", expected_message)


@pytest.mark.parametrize(
    "payload",
    [
        {
            "status": "FAILED",
            "message": "Loan request could not be completed",
            "errorMessage": "Session expired",
            "data": {},
        },
        {
            "status": "FAILED",
            "message": "Loan request could not be completed",
            "errMessage": "Session expired",
            "data": {},
        },
        {
            "status": "FAILED",
            "message": "Loan request could not be completed",
            "errMsg": "Session expired",
            "data": {},
        },
        {
            "status": "ok",
            "data": {
                "status": "FAILED",
                "message": "Loan request could not be completed",
                "errorMessage": "Session expired",
            },
        },
    ],
)
def test_lib03_get_loans_generic_message_does_not_hide_session_expiry(
    payload: dict[str, Any],
) -> None:
    client = _client_with_payload(payload)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_login_required"
    assert "login-library" in exc_info.value.hint


def test_lib03_business_rejection_remains_request_failure() -> None:
    payload = {
        "status": "FAILED",
        "message": "Renewal denied",
        "errorMessage": "Patron has reached maximum renewal limit",
        "data": {},
    }
    client = _client_with_payload(payload)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_request_failed"
    assert exc_info.value.message == "Patron has reached maximum renewal limit"


def test_lib03_specific_business_rejection_outranks_generic_session_message() -> None:
    payload = {
        "status": "FAILED",
        "message": "Session expired",
        "errorMessage": "Loan renewal period has expired",
        "data": {},
    }
    assert _classify_primo_error(payload) == (
        True,
        "",
        "Loan renewal period has expired",
    )
    client = _client_with_payload(payload)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_request_failed"
    assert exc_info.value.message == "Loan renewal period has expired"


# --- LIB-05: malformed redirect / CDP URLs never leak ValueError -------------


@pytest.mark.parametrize(
    "url",
    [
        "https://[invalid-ipv6]/login",
        "https://[bad]/x",
        "https://[::zz]/x",
        "https://[bad",
    ],
)
def test_lib05_safe_url_host_handles_malformed_urls(url: str) -> None:
    assert _safe_url_host(url) == ""
    assert _safe_url_host(url, base_url="https://primo.example/loans") == ""


def test_lib05_redirect_host_urlparse_value_error_becomes_login_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": f"https://{config.LIBRARY_CAS_HOST}/cas/login"},
        )

    def broken_urlparse(_url: str) -> Any:
        raise ValueError("invalid URL")

    monkeypatch.setattr(library_account, "urlparse", broken_urlparse)
    client = _client_with_handler(handler)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_login_required"
    assert "未提供" in exc_info.value.hint


def test_lib05_redirect_host_hostname_value_error_becomes_login_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": f"https://{config.LIBRARY_CAS_HOST}/cas/login"},
        )

    class BadHostnameParsedURL:
        @property
        def hostname(self) -> str:
            raise ValueError("invalid IPv6 host")

    monkeypatch.setattr(library_account, "urlparse", lambda _url: BadHostnameParsedURL())
    client = _client_with_handler(handler)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_login_required"
    assert "未提供" in exc_info.value.hint


def test_lib05_redirect_host_urljoin_value_error_becomes_login_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": f"https://{config.LIBRARY_CAS_HOST}/cas/login"},
        )

    def broken_urljoin(_base: str, _url: str) -> str:
        raise ValueError("invalid redirect target")

    monkeypatch.setattr(library_account, "urljoin", broken_urljoin)
    client = _client_with_handler(handler)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_login_required"
    assert "未提供" in exc_info.value.hint


def test_lib05_redirect_host_only_suppresses_value_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": f"https://{config.LIBRARY_CAS_HOST}/cas/login"},
        )

    def broken_urlparse(_url: str) -> Any:
        raise RuntimeError("unexpected parser failure")

    monkeypatch.setattr(library_account, "urlparse", broken_urlparse)
    client = _client_with_handler(handler)
    with pytest.raises(RuntimeError, match="unexpected parser failure"):
        client.get_loans()


def test_lib05_valid_redirect_hint_shows_resolved_host() -> None:
    def absolute_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": f"https://{config.LIBRARY_CAS_HOST}/cas/login"},
        )

    with pytest.raises(AppError) as absolute_exc:
        _client_with_handler(absolute_handler).get_loans()
    assert absolute_exc.value.code == "library_login_required"
    assert config.LIBRARY_CAS_HOST in absolute_exc.value.hint

    def relative_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/cas/login"})

    with pytest.raises(AppError) as relative_exc:
        _client_with_handler(relative_handler).get_loans()
    assert relative_exc.value.code == "library_login_required"
    assert config.PRIMO_HOST in relative_exc.value.hint


@pytest.mark.parametrize(
    "url",
    [
        "https://[bad]/x",
        "https://[::zz]/x",
        "https://exa\u2100mple.com/x",
        "https://[bad",
    ],
)
def test_lib05_select_library_page_ws_skips_malformed_cdp_urls(url: str) -> None:
    assert library_login._is_allowed_library_tab(url) is False
    assert _select_library_page_ws(
        [{"url": url, "webSocketDebuggerUrl": "ws://bad"}]
    ) == ("", False)

    good_url = f"https://{config.PRIMO_HOST}/discovery/account?vid=x"
    assert _select_library_page_ws(
        [
            {"url": url, "webSocketDebuggerUrl": "ws://bad"},
            {"url": good_url, "webSocketDebuggerUrl": "ws://good"},
        ]
    ) == ("ws://good", True)


def test_lib05_select_library_page_ws_hostname_value_error_is_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BadHostnameParsedURL:
        path = "/discovery/account"

        @property
        def hostname(self) -> str:
            raise ValueError("invalid IPv6 host")

    monkeypatch.setattr(library_login, "urlparse", lambda _url: BadHostnameParsedURL())
    assert _select_library_page_ws(
        [
            {
                "url": "https://[bad]/discovery/account",
                "webSocketDebuggerUrl": "ws://bad",
            }
        ]
    ) == ("", False)


def test_lib05_browser_login_malformed_cdp_page_raises_controlled_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class RunningProc:
        pid = 4242

        def poll(self) -> None:
            return None

    malformed_url = "https://[bad]/x"
    monkeypatch.setattr(library_login, "find_system_browser", lambda _p="": Path("/bin/echo"))
    monkeypatch.setattr(library_login, "_pick_free_port", lambda: 9557)
    monkeypatch.setattr(
        library_login,
        "_prepare_browser_profile",
        lambda **_kwargs: (tmp_path / "profile", True),
    )
    monkeypatch.setattr(
        library_login.subprocess,
        "Popen",
        lambda *_args, **_kwargs: RunningProc(),
    )
    monkeypatch.setattr(
        library_login,
        "_list_cdp_pages",
        lambda _port: [{"url": malformed_url, "webSocketDebuggerUrl": "ws://bad"}],
    )
    monkeypatch.setattr(library_login, "_get_cdp_browser_ws", lambda _port: "")
    monkeypatch.setattr(library_login, "_cdp_close_browser", lambda *_args: None)
    monkeypatch.setattr(library_login, "_terminate_browser_tree", lambda *_args: None)
    monkeypatch.setattr(library_login, "_cleanup_temp_dir", lambda *_args: None)

    with pytest.raises(AppError) as exc_info:
        library_login.login_library_via_browser(timeout_seconds=30, ephemeral=True)
    assert exc_info.value.code == "unexpected_browser_target"
    assert malformed_url in exc_info.value.message


# --- LIB-08: list-shaped data.loans still reads data-level metadata ----------


@pytest.mark.parametrize(
    ("show_more", "historic", "expected_more", "expected_historic"),
    [
        (["Y"], "Y", True, True),
        (["N"], "N", False, False),
        ("Y", "N", True, False),
    ],
)
def test_lib08_get_loans_list_shape_reads_data_level_metadata(
    show_more: Any,
    historic: str,
    expected_more: bool,
    expected_historic: bool,
) -> None:
    payload = {
        "status": "ok",
        "data": {
            "loans": [{"loanId": "L1", "title": "Book"}],
            "showMore": show_more,
            "historicLoans": historic,
            "timezone": "Asia/Macau",
        },
    }
    result = _client_with_payload(payload).get_loans()
    assert result["count"] == 1
    assert result["loans"][0]["loan_id"] == "L1"
    assert result["has_more"] is expected_more
    assert result["historic_loans_available"] is expected_historic
    assert result["timezone"] == "Asia/Macau"


def test_lib08_get_loans_empty_list_still_reads_data_metadata() -> None:
    payload = {
        "status": "ok",
        "data": {
            "loans": [],
            "showMore": ["N"],
            "historicLoans": "Y",
            "timezone": "Asia/Macau",
        },
    }
    result = _client_with_payload(payload).get_loans()
    assert result["count"] == 0
    assert result["loans"] == []
    assert result["has_more"] is False
    assert result["historic_loans_available"] is True
    assert result["timezone"] == "Asia/Macau"


def test_lib08_inner_loans_metadata_precedes_data_fallback() -> None:
    payload = {
        "status": "ok",
        "data": {
            "loans": {
                "loan": [{"loanId": "L1"}],
                "historicLoans": "N",
                "timezone": "UTC",
                "showMore": ["N"],
            },
            "historicLoans": "Y",
            "timezone": "Asia/Macau",
            "showMore": ["Y"],
        },
    }
    result = _client_with_payload(payload).get_loans()
    assert result["has_more"] is False
    assert result["historic_loans_available"] is False
    assert result["timezone"] == "UTC"


# --- XM-01: Unicode digits never reach int() --------------------------------


@pytest.mark.parametrize("field", ["status", "statusCode", "code", "errorCode"])
@pytest.mark.parametrize("value", _UNICODE_DIGIT_VALUES)
def test_xm01_unicode_digit_fields_do_not_raise(field: str, value: str) -> None:
    failed, code, message = _classify_primo_error({field: value, "data": {}})
    assert isinstance(failed, bool)
    assert isinstance(code, str)
    assert isinstance(message, str)
    assert isinstance(
        _primo_payload_indicates_error({field: value, "data": {"loans": 1}}),
        bool,
    )
    assert isinstance(_primo_status_text_indicates_error(value), bool)
    assert isinstance(_primo_http_status_text_indicates_error(value), bool)
    assert isinstance(_primo_status_value_is_explicit_success(value), bool)


@pytest.mark.parametrize("value", _UNICODE_DIGIT_VALUES)
def test_xm01_unicode_digits_are_not_parsed_as_ascii_status_codes(value: str) -> None:
    assert _classify_primo_error(
        {"status": value, "data": {"loans": [{"loanId": "L1"}]}}
    ) == (False, "", "")
    assert _primo_payload_indicates_error({"status": value, "data": {"loans": 1}}) is False
    assert _classify_primo_error(
        {"code": value, "data": {"loans": [{"loanId": "L1"}]}}
    ) == (False, "", "")

    failed, _, message = _classify_primo_error({"statusCode": value, "data": {}})
    assert failed is True
    assert message == value
    assert _primo_payload_indicates_error({"statusCode": value, "data": {"loans": 1}}) is True

    assert _classify_primo_error(
        {"status": "ok", "data": {"loans": {"loan": []}, "errorCode": value}}
    )[0] is True


@pytest.mark.parametrize("value", _UNICODE_DIGIT_VALUES)
def test_xm01_unicode_digits_in_login_payloads_do_not_raise(value: str) -> None:
    assert _primo_payload_indicates_error(
        {"status": "ok", "data": {"personalSettings": {"code": value, "id": "B22000011"}}}
    ) is False
    assert _primo_payload_indicates_error(
        {"data": {"code": value, "patronId": "B22000011"}}
    ) is False


def test_xm01_ascii_numeric_semantics_are_preserved() -> None:
    assert _classify_primo_error({"status": "401", "data": {}}) == (True, "401", "")
    assert _classify_primo_error({"status": "200", "data": {}}) == (False, "", "")
    assert _classify_primo_error({"statusCode": "401 Unauthorized", "data": {}})[0] is True
    assert _classify_primo_error({"statusCode": "200 OK", "data": {}}) == (False, "", "")
    assert _primo_payload_indicates_error({"status": "200", "data": {"loans": 1}}) is False
    assert _primo_payload_indicates_error({"status": "401", "data": {"loans": 1}}) is True


def test_xm01_get_loans_with_unicode_digit_status_returns_controlled_outcome() -> None:
    payload = {
        "status": "²",
        "data": {"loans": [{"loanId": "L1", "title": "Book"}]},
    }
    result = _client_with_payload(payload).get_loans()
    assert result["ok"] is True
    assert result["count"] == 1

    client = _client_with_payload({"statusCode": "²²²", "data": {}})
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_request_failed"
