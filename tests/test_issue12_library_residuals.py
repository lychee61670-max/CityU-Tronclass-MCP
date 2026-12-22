"""Regression tests for Issue #12 P1-12 Primo error message sanitization residuals."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import (
    LibraryAccountClient,
    _classify_primo_error,
    _primo_auth_failure,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="issue12-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _client_with_payload(payload: dict[str, Any]) -> LibraryAccountClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    return LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))


def test_p1_12_reply_text_is_plain_text_redacted_and_truncated() -> None:
    long_tail = "Extra account detail. " * 40
    payload = {
        "status": "FAILED",
        "reply-code": "9998",
        "reply-text": (
            "<div><p>Patron Name: Alice Chan (學號：B22000011 / 20220001) "
            "<b>陳大文</b> has reached maximum renewal limit.</p>"
            f"<p>{long_tail}</p></div>"
        ),
        "patronId": "B22000011",
        "patronName": "陳大文",
        "userName": "Alice Chan",
        "data": {},
    }

    failed, code, message = _classify_primo_error(payload)

    assert failed is True
    assert code == "9998"
    assert 0 < len(message) <= 400
    assert message.endswith("...")
    for raw_fragment in (
        "<div",
        "<p",
        "</",
        "<b>",
        "B22000011",
        "20220001",
        "陳大文",
        "Alice Chan",
    ):
        assert raw_fragment not in message
    assert "has reached maximum renewal limit" in message
    assert "<redacted>" in message


def test_p1_12_error_message_html_and_known_name_are_redacted() -> None:
    payload = {
        "status": "FAILED",
        "errorMessage": "<p>Alice Chan cannot renew item <i>QA76</i>.</p>",
        "patronName": "Alice Chan",
        "data": {},
    }

    failed, code, message = _classify_primo_error(payload)

    assert failed is True
    assert code == ""
    assert "Alice Chan" not in message
    assert "<p>" not in message
    assert "<i>" not in message
    assert "<redacted>" in message
    assert "cannot renew item" in message


def test_p1_12_inline_labeled_pii_and_long_message_are_sanitized() -> None:
    payload = {
        "status": "FAILED",
        "reply-text": f"<p>姓名：陳大文；學號：B22000011；{'reason ' * 100}</p>",
        "data": {},
    }

    failed, _, message = _classify_primo_error(payload)

    assert failed is True
    assert len(message) <= 400
    assert "陳大文" not in message
    assert "B22000011" not in message
    assert "姓名：<redacted>" in message
    assert "學號：<redacted>" in message
    assert "reason" in message


def test_p1_12_truncation_does_not_leak_pii_crossing_boundary() -> None:
    payload = {
        "status": "FAILED",
        "reply-text": "x" * 392 + " B22000011" + " tail",
        "data": {},
    }

    _, _, message = _classify_primo_error(payload)

    assert len(message) <= 400
    assert "B22000011" not in message
    assert "22000011" not in message


@pytest.mark.parametrize(
    "reply_text",
    [
        "<div>Patron <strong>B22000011</strong> (陳大文) has reached maximum renewal limit</div>",
        "<p>姓名：陳大文；學號：B22000011；Loan renewal period has expired</p>",
        "<p>Patron Name: Alice Chan; Loan renewal period has expired</p>",
    ],
)
def test_p1_12_get_loans_business_rejection_is_sanitized_not_login_required(
    reply_text: str,
) -> None:
    payload = {
        "status": "FAILED",
        "reply-code": "9998",
        "reply-text": reply_text,
        "patronId": "B22000011",
        "patronName": "陳大文",
        "data": {},
    }

    with pytest.raises(AppError) as exc_info:
        _client_with_payload(payload).get_loans()

    err = exc_info.value
    assert err.code == "library_request_failed"
    assert len(err.message) <= 400
    for raw_fragment in (
        "<div",
        "<p",
        "<strong>",
        "B22000011",
        "陳大文",
        "Alice Chan",
    ):
        assert raw_fragment not in err.message
    assert "<redacted>" in err.message
    assert (
        "maximum renewal limit" in err.message
        or "Loan renewal period has expired" in err.message
    )


@pytest.mark.parametrize(
    "payload",
    [
        {
            "status": "FAILED",
            "reply-code": "9999",
            "reply-text": (
                "<p>Your <b>session</b> has <i>expired</i> for "
                "<strong>B22000011</strong></p>"
            ),
            "patronId": "B22000011",
            "data": {},
        },
        {
            "errors": [
                {
                    "errorCode": "9999",
                    "errorMessage": "<div>Please <b>log in</b> again for B22000011</div>",
                }
            ],
            "patronId": "B22000011",
            "data": {},
        },
        {
            "status": "ok",
            "data": {
                "status": "FAILED",
                "reply-text": "<p>Session <b>expired</b></p>",
            },
        },
    ],
)
def test_p1_12_html_auth_expiry_still_requires_login(payload: dict[str, Any]) -> None:
    with pytest.raises(AppError) as exc_info:
        _client_with_payload(payload).get_loans()
    assert exc_info.value.code == "library_login_required"
    assert "login-library" in exc_info.value.hint


def test_p1_12_nested_data_error_redacts_enclosing_payload_pii() -> None:
    payload = {
        "status": "ok",
        "patronName": "陳大文",
        "data": {
            "status": "FAILED",
            "reply-code": "9998",
            "reply-text": "<p>Patron <b>陳大文</b> (B22000011) cannot renew.</p>",
        },
    }

    failed, code, message = _classify_primo_error(payload)

    assert (failed, code) == (True, "9998")
    assert "陳大文" not in message
    assert "B22000011" not in message
    assert "<p>" not in message
    assert "cannot renew" in message


def test_p1_12_plain_short_messages_and_business_auth_boundary_preserved() -> None:
    assert _classify_primo_error(
        {
            "status": "FAILED",
            "reply-code": "9998",
            "reply-text": "Patron has reached maximum renewal limit",
        }
    ) == (True, "9998", "Patron has reached maximum renewal limit")
    assert _classify_primo_error(
        {
            "status": "FAILED",
            "reply-code": "9998",
            "reply-text": "Loan renewal period has expired",
        }
    ) == (True, "9998", "Loan renewal period has expired")
    assert _primo_auth_failure("9998", "Loan renewal period has expired") is False
    assert _primo_auth_failure("9999", "Session expired") is True


@pytest.mark.parametrize(
    "phrase",
    [
        "Patron Is Not Logged In",
        "Student Not Authenticated",
    ],
)
def test_p1_12_title_case_auth_phrases_survive_pii_redaction(phrase: str) -> None:
    failed, code, message = _classify_primo_error(
        {
            "status": "FAILED",
            "reply-code": "9999",
            "reply-text": phrase,
            "data": {},
        }
    )
    assert failed is True
    assert code == "9999"
    assert message == phrase
    assert _primo_auth_failure(code, message) is True


def test_p1_12_title_case_business_phrase_is_not_mangled_as_a_name() -> None:
    phrase = "Patron Has Reached Maximum Renewal Limit"
    failed, code, message = _classify_primo_error(
        {
            "status": "FAILED",
            "reply-code": "9998",
            "reply-text": phrase,
            "data": {},
        }
    )
    assert failed is True
    assert code == "9998"
    assert message == phrase
    assert _primo_auth_failure(code, message) is False


@pytest.mark.parametrize(
    "phrase",
    [
        "Student Name: alice chan cannot renew",
        "Student Name: Alice van der Berg cannot renew",
        "Patron alice chan cannot renew",
        "Student Name: May Chan cannot renew",
        "Student Name: Will Chan cannot renew",
        "Patron May Chan cannot renew",
    ],
)
def test_p1_12_lowercase_and_particle_names_are_redacted(phrase: str) -> None:
    failed, code, message = _classify_primo_error(
        {
            "status": "FAILED",
            "reply-code": "9998",
            "reply-text": phrase,
            "data": {},
        }
    )
    assert failed is True
    assert code == "9998"
    lowered = message.casefold()
    for name_fragment in ("alice", "berg", "chan", "may", "will"):
        if name_fragment in phrase.casefold():
            assert name_fragment not in lowered
    assert "cannot renew" in message
    assert "<redacted>" in message


@pytest.mark.parametrize(
    "phrase",
    [
        "Patron may be blocked",
        "Patron will be blocked",
        "Student may be suspended",
        "Student will be suspended",
        "Patron may renew",
        "Patron Record Not Found",
    ],
)
def test_p1_12_patron_modal_and_business_phrases_are_preserved(phrase: str) -> None:
    failed, code, message = _classify_primo_error(
        {
            "status": "FAILED",
            "reply-code": "9998",
            "reply-text": phrase,
            "data": {},
        }
    )
    assert failed is True
    assert code == "9998"
    assert message == phrase
    assert _primo_auth_failure(code, message) is False
