"""Regression tests for Issue #18 RC-2: ambiguous library renewal POST results."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import LibraryAccountClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="issue18-rc2-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _client_with_response(
    *,
    status: int,
    body: bytes,
    headers: dict[str, str] | None = None,
) -> tuple[LibraryAccountClient, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, content=body, headers=headers)

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    return client, calls


_AMBIGUOUS_RENEW_RESPONSES: list[Any] = [
    pytest.param(
        502,
        b'{"message":"bad gateway"}',
        {"content-type": "application/json"},
        id="http-502",
    ),
    pytest.param(
        504,
        b'{"message":"gateway timeout"}',
        {"content-type": "application/json"},
        id="http-504",
    ),
    pytest.param(200, b"", {"content-type": "application/json"}, id="empty-body"),
    pytest.param(200, b"<html>timeout</html>", {"content-type": "text/html"}, id="html-body"),
    pytest.param(200, b"[]", {"content-type": "application/json"}, id="json-array"),
    pytest.param(200, b"123", {"content-type": "application/json"}, id="json-number"),
    pytest.param(
        200,
        b'{"status":"ok"}',
        {"content-type": "application/json"},
        id="missing-data",
    ),
    pytest.param(
        200,
        b'{"status":"ok","data":[]}',
        {"content-type": "application/json"},
        id="data-not-dict",
    ),
]


@pytest.mark.parametrize("renew_all", [False, True], ids=["renew-one", "renew-all"])
@pytest.mark.parametrize(("status", "body", "headers"), _AMBIGUOUS_RENEW_RESPONSES)
def test_renew_post_ambiguous_response_is_unknown(
    status: int,
    body: bytes,
    headers: dict[str, str],
    renew_all: bool,
) -> None:
    client, calls = _client_with_response(status=status, body=body, headers=headers)

    with pytest.raises(AppError) as exc_info:
        if renew_all:
            client.renew_loans(renew_all=True, submit=True, expected_loan_ids=["L1"])
        else:
            client.renew_loans(loan_id="L1", submit=True)

    error = exc_info.value
    assert error.code == "library_renew_result_unknown"
    assert "勿立即重複續借" in error.hint
    assert len(calls) == 1
    assert calls[0].method == "POST"
    assert calls[0].url.path.endswith(
        "/myaccount/renew_all_loans" if renew_all else "/myaccount/renew_loans"
    )


_GET_CLASSIFICATION_RESPONSES: list[Any] = [
    pytest.param(
        502,
        b'{"message":"bad gateway"}',
        {"content-type": "application/json"},
        "library_fetch_failed",
        id="http-502",
    ),
    pytest.param(
        504,
        b'{"message":"gateway timeout"}',
        {"content-type": "application/json"},
        "library_fetch_failed",
        id="http-504",
    ),
    pytest.param(200, b"", {"content-type": "application/json"}, "invalid_json", id="empty-body"),
    pytest.param(
        200,
        b"<html>timeout</html>",
        {"content-type": "text/html"},
        "invalid_json",
        id="html-body",
    ),
    pytest.param(
        200,
        b"[]",
        {"content-type": "application/json"},
        "unexpected_upstream_schema",
        id="json-array",
    ),
    pytest.param(
        200,
        b"123",
        {"content-type": "application/json"},
        "unexpected_upstream_schema",
        id="json-number",
    ),
    pytest.param(
        200,
        b'{"status":"ok"}',
        {"content-type": "application/json"},
        "unexpected_upstream_schema",
        id="missing-data",
    ),
    pytest.param(
        200,
        b'{"status":"ok","data":[]}',
        {"content-type": "application/json"},
        "unexpected_upstream_schema",
        id="data-not-dict",
    ),
]


@pytest.mark.parametrize(
    ("status", "body", "headers", "expected_code"), _GET_CLASSIFICATION_RESPONSES
)
def test_get_loans_keeps_existing_classification_for_same_responses(
    status: int,
    body: bytes,
    headers: dict[str, str],
    expected_code: str,
) -> None:
    client, calls = _client_with_response(status=status, body=body, headers=headers)

    with pytest.raises(AppError) as exc_info:
        client.get_loans()

    assert exc_info.value.code == expected_code
    assert calls
    assert all(request.method == "GET" for request in calls)


@pytest.mark.parametrize(
    ("status", "headers", "expected_code"),
    [
        pytest.param(
            503, {"content-type": "application/json"}, "library_fetch_failed", id="http-503"
        ),
        pytest.param(
            500, {"content-type": "application/json"}, "library_fetch_failed", id="http-500"
        ),
        pytest.param(
            400, {"content-type": "application/json"}, "library_fetch_failed", id="http-400"
        ),
        pytest.param(
            401, {"content-type": "application/json"}, "library_login_required", id="http-401"
        ),
        pytest.param(
            403, {"content-type": "application/json"}, "library_login_required", id="http-403"
        ),
        pytest.param(
            302,
            {"location": f"https://{config.LIBRARY_CAS_HOST}/cas/login"},
            "library_login_required",
            id="http-302",
        ),
    ],
)
def test_renew_post_non_ambiguous_http_errors_keep_existing_classification(
    status: int,
    headers: dict[str, str],
    expected_code: str,
) -> None:
    client, calls = _client_with_response(status=status, body=b'{"message":"error"}', headers=headers)

    with pytest.raises(AppError) as exc_info:
        client.renew_loans(loan_id="L1", submit=True)

    assert exc_info.value.code == expected_code
    assert len(calls) == 1
    assert calls[0].method == "POST"


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        pytest.param(
            {"status": "401", "data": {"loans": {"loan": []}}},
            "library_login_required",
            id="business-auth-error",
        ),
        pytest.param(
            {"status": "error", "data": {}},
            "library_request_failed",
            id="business-request-error",
        ),
    ],
)
def test_renew_post_business_errors_keep_existing_classification(
    payload: dict[str, Any],
    expected_code: str,
) -> None:
    client, calls = _client_with_response(
        status=200,
        body=json.dumps(payload).encode("utf-8"),
        headers={"content-type": "application/json"},
    )

    with pytest.raises(AppError) as exc_info:
        client.renew_loans(loan_id="L1", submit=True)

    assert exc_info.value.code == expected_code
    assert len(calls) == 1
    assert calls[0].method == "POST"
