"""Offline tests for Primo VE personal library account and renewal support."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp.browser_login import filter_allowed_cdp_cookies
from cityu_tronclass_mcp.config import (
    LIBRARY_CAS_HOST,
    PRIMO_HOST,
    resolve_paths,
)
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import LibraryAccountClient
from cityu_tronclass_mcp.library_login import (
    attach_existing_library_cookies,
    merge_library_cookies,
)
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    account_key_from_identifier,
)


def _seed_vault(*, with_primo: bool = True) -> SessionVault:
    vault = SessionVault(resolve_paths())
    cookies = [
        StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo"),
        StoredCookie(name="ASP.NET_SessionId", value="urp", domain="urp.cityu.edu.mo"),
    ]
    if with_primo:
        cookies.append(StoredCookie(name="JSESSIONID", value="primo-session", domain=PRIMO_HOST))
    vault.save(SessionRecord(cookies=cookies, auth_method="browser_sso"))
    return vault


def test_library_account_requires_primo_cookies(isolated_env: Path) -> None:
    vault = _seed_vault(with_primo=False)
    client = LibraryAccountClient(vault)
    with pytest.raises(AppError) as exc_info:
        client.get_account()
    assert exc_info.value.code == "library_not_authenticated"
    assert "login-library" in exc_info.value.hint
    assert vault.status()["library_session"] is False


def test_library_account_reads_sanitized_sections(isolated_env: Path) -> None:
    vault = _seed_vault()
    assert vault.status()["library_session"] is True
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.url.params.get("vid") == "853CUM_INST:cityu"
        if request.url.path.endswith("/myaccount/loans"):
            assert request.url.params.get("type") == "active"
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "loans": {
                            "loan": [
                                {
                                    "id": "L1",
                                    "title": "Python 程式設計",
                                    "author": "Author",
                                    "dueDate": "2026-12-31",
                                    "loanDate": "2026-12-01",
                                    "subLocation": "Main Library",
                                    "callNumber": "QA76.73.P98",
                                    "canRenew": True,
                                    "patronId": "PRIVATE_PATRON",
                                    "barcode": "ITEM1",
                                }
                            ],
                            "showmore": ["N"],
                            "timezone": "Asia/Macau",
                            "historicloans": "Y",
                        },
                        "hasAlerts": False,
                    },
                },
            )
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(
                200,
                json={"status": "ok", "data": {"loans": 1, "requests": 0, "fines": 0}},
            )
        if request.url.path.endswith("/myaccount/requests"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "requests": {
                            "request": [
                                {
                                    "requestId": "R1",
                                    "title": "Operating Systems",
                                    "pickupLocation": "Taipa Library",
                                    "requestDate": "2026-12-10",
                                    "expiryDate": "2026-12-25",
                                    "placeInQueue": 2,
                                }
                            ]
                        }
                    },
                },
            )
        if request.url.path.endswith("/myaccount/fines"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "fines": {
                            "fine": [
                                {
                                    "fineId": "F1",
                                    "fineSum": "12.5",
                                    "fineType": "OVERDUE",
                                    "fineDate": "2026-12-05",
                                    "title": "Overdue",
                                }
                            ]
                        }
                    },
                },
            )
        if request.url.path.endswith("/myaccount/blocks_messages"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "blocksmessages": {
                            "blockmessage": [{"message": "Account notice"}]
                        }
                    },
                },
            )
        return httpx.Response(404)

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    summary = client.get_account(section="summary")
    assert summary["counters"]["counters"]["loans"] == 1
    loans = summary["loans"]["loans"]
    assert loans[0]["loan_id"] == "L1"
    assert loans[0]["title"] == "Python 程式設計"
    assert loans[0]["due_date"] == "2026-12-31"
    assert loans[0]["loan_date"] == "2026-12-01"
    assert loans[0]["location"] == "Main Library"
    assert loans[0]["call_number"] == "QA76.73.P98"
    assert loans[0]["can_renew"] is True
    assert "patronId" not in loans[0]["details"]
    assert "PRIVATE_PATRON" not in json.dumps(summary, ensure_ascii=False)

    all_sections = client.get_account(section="all")
    req_item = all_sections["requests"]["items"][0]
    assert req_item["id"] == "R1"
    assert req_item["request_id"] == "R1"
    assert req_item["pickup_location"] == "Taipa Library"
    assert req_item["request_date"] == "2026-12-10"
    assert req_item["expiry_date"] == "2026-12-25"
    assert req_item["place_in_queue"] == 2
    assert all_sections["fines"]["total_fines"] == 12.5
    assert all_sections["fines"]["items"][0]["fine_type"] == "OVERDUE"
    assert all_sections["fines"]["items"][0]["fine_date"] == "2026-12-05"
    assert all_sections["blocks"]["items"][0]["message"] == "Account notice"


def test_library_renew_never_retries_and_handles_auth_errors(isolated_env: Path) -> None:
    vault = _seed_vault()
    post_calls = 0
    status_code = 200

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        if request.url.path.endswith("/myaccount/renew_loans"):
            assert request.method == "POST"
            post_calls += 1
            body = json.loads(request.content.decode("utf-8"))
            assert body["id"] == "L1"
            return httpx.Response(
                status_code,
                json={
                    "status": "ok",
                    "data": {
                        "loans": {
                            "loan": [{"id": "L1", "title": "Book", "renewed": "Y"}]
                        }
                    },
                }
                if status_code == 200
                else {"message": "temporary"},
            )
        if request.url.path.endswith("/myaccount/renew_all_loans"):
            post_calls += 1
            return httpx.Response(
                200,
                json={"status": "ok", "data": {"loans": {"loan": [{"id": "L1", "renewed": "Y"}]}}},
            )
        return httpx.Response(404)

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    result = client.renew_loans(loan_id="L1")
    assert result["action"] == "renew_one"
    assert result["renewed_count"] == 1
    assert result["loans"][0]["renewed"] == "Y"
    assert post_calls == 1

    status_code = 503
    with pytest.raises(AppError) as failed:
        client.renew_loans(loan_id="L1")
    assert failed.value.code == "library_fetch_failed"
    assert post_calls == 2  # one more call, no retry

    # Expired cookies or redirects to CAS map to a clear re-login error.
    def redirect_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": f"https://{LIBRARY_CAS_HOST}/cas/login"},
        )

    redirect_client = LibraryAccountClient(vault, transport=httpx.MockTransport(redirect_handler))
    with pytest.raises(AppError) as login_err:
        redirect_client.get_account(section="loans")
    assert login_err.value.code == "library_login_required"
    assert "login-library" in login_err.value.hint


def test_library_cookie_merge_and_filter() -> None:
    existing = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo"),
            StoredCookie(name="JSESSIONID", value="old", domain=PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_key="same-account",
        library_account_key="same-account",
    )
    merged = merge_library_cookies(
        existing,
        [
            StoredCookie(name="JSESSIONID", value="new", domain=PRIMO_HOST),
            StoredCookie(name="CAS", value="cas-cookie", domain=LIBRARY_CAS_HOST),
        ],
        library_account_key="same-account",
    )
    by_domain = {c.domain: c.value for c in merged.cookies}
    assert by_domain["tronclass.cityu.edu.mo"] == "tc"
    assert by_domain[PRIMO_HOST] == "new"
    # CAS login cookies are login-only and must not be persisted in session.enc.
    assert LIBRARY_CAS_HOST not in by_domain

    filtered = filter_allowed_cdp_cookies(
        [
            {"name": "JSESSIONID", "value": "p", "domain": PRIMO_HOST, "path": "/"},
            {"name": "CAS", "value": "c", "domain": LIBRARY_CAS_HOST, "path": "/"},
            {"name": "_ga", "value": "g", "domain": ".google-analytics.com", "path": "/"},
        ],
        allowed_hosts={PRIMO_HOST, LIBRARY_CAS_HOST},
    )
    assert [(c.name, c.domain) for c in filtered] == [
        ("JSESSIONID", PRIMO_HOST),
        ("CAS", LIBRARY_CAS_HOST),
    ]


def test_login_browser_refresh_preserves_existing_library_cookies(isolated_env: Path) -> None:
    vault = _seed_vault(with_primo=True)
    existing = vault.load()
    assert existing is not None
    vault.save(
        existing.model_copy(
            update={
                "account_hint": "B22****01",
                "account_key": account_key_from_identifier("B22000001"),
                "library_account_key": account_key_from_identifier("B22000001"),
            }
        )
    )
    refreshed = SessionRecord(
        cookies=[StoredCookie(name="session", value="tc-new", domain="tronclass.cityu.edu.mo")],
        auth_method="browser_sso",
        account_hint="B22****01",
        account_key=account_key_from_identifier("B22000001"),
    )
    merged = attach_existing_library_cookies(vault, refreshed)
    by_host = {c.domain: c.value for c in merged.cookies}
    assert by_host["tronclass.cityu.edu.mo"] == "tc-new"
    assert by_host[PRIMO_HOST] == "primo-session"
    assert "urp.cityu.edu.mo" not in by_host
