"""Regression tests for Issue #13 library/account/auth findings."""

from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config, library_login
from cityu_tronclass_mcp.auth import (
    KeycloakCasAuth,
    _extract_account_identifier,
    parse_cookie_header,
)
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import get_shared_circuit_breaker
from cityu_tronclass_mcp.library_account import LibraryAccountClient, _format_loan
from cityu_tronclass_mcp.library_login import (
    _extract_primo_reader_id,
    _fetch_primo_reader_id,
    _remember_primo_identity,
    _verify_primo_cookies,
    merge_library_cookies,
    save_preserving_library,
)
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    account_key_from_identifier,
)

_REAL_HTTPX_CLIENT = httpx.Client


def _primo_vault(*, value: str = "primo-session") -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="JSESSIONID", value=value, domain=config.PRIMO_HOST)],
            auth_method="browser_sso",
        )
    )
    return vault


def _patch_httpx_client(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(library_login.httpx, "Client", factory)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"data": {"personalSettings": {"patronId": "B22000011"}}}, "B22000011"),
        ({"data": {"userName": "B22000011"}}, "B22000011"),
        ({"data": {"user_id": "B22000011"}}, "B22000011"),
        ({"data": {"readerId": "B22000011"}}, "B22000011"),
        ({"data": {"student_id": "B22000011"}}, "B22000011"),
        ({"data": {"personalSettings": {"barcode": "B22000011"}}}, "B22000011"),
        ({"data": {"personalSettings": {"id": "B22000011"}}}, "B22000011"),
        ({"data": {"displayName": "Some Name"}}, ""),
        ({"errors": [{"errorCode": "401"}]}, ""),
        ([], ""),
    ],
)
def test_p0_01_extract_primo_reader_id_fields(payload: object, expected: str) -> None:
    assert _extract_primo_reader_id(payload) == expected


def test_p0_01_personal_settings_request_and_failed_envelope_are_conservative() -> None:
    paths: list[str] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(
            200,
            json={"status": "ok", "data": {"personalSettings": {"patronId": "B22000011"}}},
        )

    with httpx.Client(transport=httpx.MockTransport(ok_handler)) as client:
        assert _fetch_primo_reader_id(client) == "B22000011"
    assert paths == ["/primaws/rest/priv/myaccount/personal_settings"]

    def failed_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"Status": "FAILED", "patronId": "B22000011"})

    with httpx.Client(transport=httpx.MockTransport(failed_handler)) as client:
        assert _fetch_primo_reader_id(client) == ""

    def broken_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    with httpx.Client(transport=httpx.MockTransport(broken_handler)) as client:
        assert _fetch_primo_reader_id(client) == ""


def test_p0_01_verify_primo_cookies_extracts_identity_and_keeps_breaker_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(200, json={"status": "ok", "data": {"loans": 1}})
        if request.url.path.endswith("/myaccount/personal_settings"):
            return httpx.Response(
                200,
                json={"status": "ok", "data": {"personalSettings": {"patronId": "B22000011"}}},
            )
        return httpx.Response(404)

    _patch_httpx_client(monkeypatch, handler)
    cookies = [StoredCookie(name="JSESSIONID", value="primo-ok", domain=config.PRIMO_HOST)]
    assert _verify_primo_cookies(cookies) is True
    assert _verify_primo_cookies(cookies) is True
    assert library_login._cached_primo_identity(cookies) == account_key_from_identifier(
        "B22000011"
    )
    assert "/primaws/rest/priv/myaccount/personal_settings" in paths

    # Personal-settings failure still verifies login but yields no trusted library key.
    def settings_fail(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(200, json={"status": "ok", "data": {"loans": 1}})
        return httpx.Response(403)

    _patch_httpx_client(monkeypatch, settings_fail)
    fallback_cookies = [
        StoredCookie(name="JSESSIONID", value="primo-no-id", domain=config.PRIMO_HOST)
    ]
    assert _verify_primo_cookies(fallback_cookies) is True
    assert library_login._cached_primo_identity(fallback_cookies) == ""

    def forbidden(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "not logged in"})

    _patch_httpx_client(monkeypatch, forbidden)
    denied_cookies = [StoredCookie(name="JSESSIONID", value="primo-403", domain=config.PRIMO_HOST)]
    for _ in range(5):
        assert _verify_primo_cookies(denied_cookies) is False
    snapshot = get_shared_circuit_breaker(config.PRIMO_HOST).snapshot()
    assert snapshot["state"] == "closed"
    assert snapshot["consecutive_failures"] == 0


def test_p0_01_jwt_cookie_identity_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = base64.urlsafe_b64encode(
        json.dumps({"sub": "B22000011"}).encode("utf-8")
    ).decode("ascii").rstrip("=")
    jwt_cookie = f"eyJhbGciOiJub25lIn0.{payload}.sig"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(200, json={"status": "ok", "data": {"loans": 1}})
        return httpx.Response(404)

    _patch_httpx_client(monkeypatch, handler)
    cookies = [StoredCookie(name="JWT", value=jwt_cookie, domain=config.PRIMO_HOST)]
    assert _verify_primo_cookies(cookies) is True
    assert library_login._cached_primo_identity(cookies) == account_key_from_identifier(
        "B22000011"
    )


def test_p0_01_merge_library_cookies_never_pins_new_library_under_old_account() -> None:
    account_a = account_key_from_identifier("B22000011")
    account_b = account_key_from_identifier("B22000022")
    existing = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="tc-a", domain=config.TRONCLASS_HOST),
            StoredCookie(name="ASP.NET_SessionId", value="urp-a", domain=config.URP_HOST),
            StoredCookie(name="OLD_PRIMO", value="old", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_hint="B22****11",
        account_key=account_a,
        tronclass_lineage_id="tc-lineage-a",
        library_account_key=account_a,
    )
    new_primo = [StoredCookie(name="JSESSIONID", value="primo-b", domain=config.PRIMO_HOST)]

    mismatched = merge_library_cookies(
        existing,
        new_primo,
        library_account_key=account_b,
    )
    assert {c.domain for c in mismatched.cookies} == {config.PRIMO_HOST}
    assert mismatched.account_key == ""
    assert mismatched.account_hint == ""
    assert mismatched.tronclass_lineage_id == ""
    assert mismatched.library_account_key == account_b

    unknown_identity = merge_library_cookies(existing, new_primo)
    assert {c.domain for c in unknown_identity.cookies} == {config.PRIMO_HOST}
    assert unknown_identity.account_key == ""
    assert unknown_identity.library_account_key == ""

    same = merge_library_cookies(existing, new_primo, library_account_key=account_a)
    domains = {c.domain for c in same.cookies}
    assert domains == {config.TRONCLASS_HOST, config.URP_HOST, config.PRIMO_HOST}
    assert same.account_key == account_a
    assert same.account_hint == "B22****11"
    assert same.library_account_key == account_a
    assert any(c.name == "JSESSIONID" and c.value == "primo-b" for c in same.cookies)


def test_p0_01_library_first_then_tronclass_requires_exact_library_account_key(
    isolated_env: Path,
) -> None:
    account_a = account_key_from_identifier("B22000011")
    account_b = account_key_from_identifier("B22000022")
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="JSESSIONID", value="primo-a", domain=config.PRIMO_HOST)],
            auth_method="browser_sso",
            library_account_key=account_a,
        )
    )
    merged = save_preserving_library(
        vault,
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-a", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
            account_hint="B22****11",
            account_key=account_a,
            tronclass_lineage_id="tc-lineage-a",
        ),
    )
    by_host = {c.domain: c.value for c in merged.cookies}
    assert by_host[config.TRONCLASS_HOST] == "tc-a"
    assert by_host[config.PRIMO_HOST] == "primo-a"
    assert merged.library_account_key == account_a
    assert merged.account_key == account_a

    # A different TronClass account must not inherit the Primo session.
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="JSESSIONID", value="primo-a", domain=config.PRIMO_HOST)],
            auth_method="browser_sso",
            library_account_key=account_a,
        )
    )
    merged_b = save_preserving_library(
        vault,
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-b", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
            account_hint="B22****22",
            account_key=account_b,
        ),
    )
    assert {c.domain for c in merged_b.cookies} == {config.TRONCLASS_HOST}
    assert merged_b.library_account_key == ""

    # Legacy records with account_key but no verified library_account_key fail closed.
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="JSESSIONID", value="legacy-primo", domain=config.PRIMO_HOST)],
            auth_method="browser_sso",
            account_hint="B22****11",
            account_key=account_a,
        )
    )
    legacy_merged = save_preserving_library(
        vault,
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-a2", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
            account_hint="B22****11",
            account_key=account_a,
        ),
    )
    assert {c.domain for c in legacy_merged.cookies} == {config.TRONCLASS_HOST}


def test_p0_01_reverse_login_library_b_clears_account_a_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_a = account_key_from_identifier("B22000011")
    account_b = account_key_from_identifier("B22000022")
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="session", value="tc-a", domain=config.TRONCLASS_HOST),
                StoredCookie(name="JSESSIONID", value="primo-a", domain=config.PRIMO_HOST),
            ],
            auth_method="browser_sso",
            account_hint="B22****11",
            account_key=account_a,
            tronclass_lineage_id="tc-lineage-a",
            library_account_key=account_a,
        )
    )

    class RunningProc:
        pid = 54321

        def poll(self) -> None:
            return None

    running_subprocess = type(
        "RunningSubprocessModule",
        (),
        {"DEVNULL": subprocess.DEVNULL, "Popen": staticmethod(lambda *_a, **_k: RunningProc())},
    )
    monkeypatch.setattr(library_login, "find_system_browser", lambda _p="": Path("/bin/echo"))
    monkeypatch.setattr(library_login, "_pick_free_port", lambda: 9555)
    monkeypatch.setattr(library_login, "subprocess", running_subprocess)
    monkeypatch.setattr(library_login, "_terminate_browser_tree", lambda _p: None)
    monkeypatch.setattr(library_login, "_cdp_close_browser", lambda *_a: None)
    monkeypatch.setattr(library_login, "_get_cdp_browser_ws", lambda _port: "")
    monkeypatch.setattr(
        library_login,
        "_list_cdp_pages",
        lambda _port: [
            {
                "url": f"https://{config.PRIMO_HOST}/discovery/account",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9555/devtools/page/PRIMO",
            }
        ],
    )
    monkeypatch.setattr(
        library_login,
        "_cdp_get_cookies",
        lambda _ws: [
            {
                "name": "JSESSIONID",
                "value": "primo-b",
                "domain": config.PRIMO_HOST,
                "path": "/",
            }
        ],
    )

    def fake_verify(cookies: list[StoredCookie]) -> bool:
        _remember_primo_identity(cookies, "B22000022")
        return True

    monkeypatch.setattr(library_login, "_verify_primo_cookies", fake_verify)
    record = library_login.login_library_via_browser(
        timeout_seconds=30,
        ephemeral=True,
        vault=vault,
    )
    assert {c.domain for c in record.cookies} == {config.PRIMO_HOST}
    assert any(c.value == "primo-b" for c in record.cookies)
    assert record.account_key == ""
    assert record.account_hint == ""
    assert record.tronclass_lineage_id == ""
    assert record.library_account_key == account_b
    assert record.library_lineage_id
    reloaded = vault.load()
    assert reloaded is not None
    assert reloaded.library_account_key == account_b
    assert reloaded.account_key == ""


def test_p0_03_renew_one_counts_only_target_loan_id() -> None:
    vault = _primo_vault()
    loans = [
        {"loanId": "L1", "title": "Other", "renewed": "Y"},
        {"loanId": "L2", "title": "Target", "renewed": "N"},
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"status": "ok", "data": {"loans": {"loan": loans}}},
        )

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    result = client.renew_loans(loan_id="L2", submit=True)
    assert result["renewed_count"] == 0
    assert result["not_renewed_count"] == 1
    assert result["all_renewed"] is False
    assert "續借成功" not in result["message"]
    assert [loan["loan_id"] for loan in result["loans"]] == ["L2"]


def test_p0_03_renew_case_and_underscore_insensitive_and_truthy() -> None:
    vault = _primo_vault()
    assert _format_loan({"ID": "L1", "Renewed": "yes"})["renewed"] == "yes"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "Status": "OK",
                "Data": {
                    "Loans": {
                        "Loan": [
                            {"LoanId": "L1", "Renewed": "YES"},
                            {"loan_id": "L2", "renewed": True},
                        ]
                    }
                },
            },
        )

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    result = client.renew_loans(loan_id="L1", submit=True)
    assert result["renewed_count"] == 1
    assert result["not_renewed_count"] == 0
    assert result["all_renewed"] is True
    assert result["loans"][0]["loan_id"] == "L1"

    renew_all = client.renew_loans(renew_all=True, submit=True, expected_loan_ids=["L1", "L2"])
    assert renew_all["renewed_count"] == 2
    assert renew_all["all_renewed"] is True
    assert len(renew_all["loans"]) == 2


def test_p0_03_renew_one_missing_target_id_raises() -> None:
    vault = _primo_vault()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {"loans": {"loan": [{"loanId": "L1", "renewed": "Y"}]}},
            },
        )

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.renew_loans(loan_id="L2", submit=True)
    assert exc_info.value.code == "library_renew_result_unknown"
    assert "L2" in exc_info.value.message


def test_p0_03_renew_all_stats_preserved() -> None:
    vault = _primo_vault()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "loans": {
                        "loan": [
                            {"loanId": "L1", "renewed": "Y"},
                            {"loanId": "L2", "renewed": "N"},
                        ]
                    }
                },
            },
        )

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    result = client.renew_loans(renew_all=True, submit=True, expected_loan_ids=["L1", "L2"])
    assert result["renewed_count"] == 1
    assert result["not_renewed_count"] == 1
    assert result["all_renewed"] is False
    assert "1 項續借成功" in result["message"]


def test_p1_12_library_request_403_does_not_open_shared_breaker() -> None:
    vault = _primo_vault()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "forbidden"})

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    for _ in range(4):
        with pytest.raises(AppError) as exc_info:
            client.get_loans()
        assert exc_info.value.code == "library_login_required"
    snapshot = get_shared_circuit_breaker(config.PRIMO_HOST).snapshot()
    assert snapshot["state"] == "closed"
    assert snapshot["consecutive_failures"] == 0

    for _ in range(4):
        with pytest.raises(AppError) as exc_info:
            client.renew_loans(loan_id="L1", submit=True)
        assert exc_info.value.code == "library_login_required"
    snapshot = get_shared_circuit_breaker(config.PRIMO_HOST).snapshot()
    assert snapshot["state"] == "closed"
    assert snapshot["consecutive_failures"] == 0


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        (
            {"Status": "FAILED", "reply-code": "0002", "reply-text": "Patron not logged in"},
            "library_login_required",
        ),
        (
            {"errors": [{"errorCode": "401", "errorMessage": "JWT expired"}]},
            "library_login_required",
        ),
        (
            {"status": "FAILED", "reply-code": "9999", "reply-text": "Server refused"},
            "library_request_failed",
        ),
        ({"status": "ok"}, "unexpected_upstream_schema"),
        ({"status": "ok", "data": []}, "unexpected_upstream_schema"),
        ({"status": "ok", "data": "oops"}, "unexpected_upstream_schema"),
        ({}, "unexpected_upstream_schema"),
    ],
)
def test_p1_13_http_200_error_or_schema_envelopes_must_raise(
    payload: dict[str, Any],
    expected_code: str,
) -> None:
    vault = _primo_vault()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == expected_code
    with pytest.raises(AppError) as fines_exc:
        client.get_fines()
    assert fines_exc.value.code == expected_code


def test_p1_13_fines_parse_currency_and_fallback_amount() -> None:
    vault = _primo_vault()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "Status": "OK",
                "Data": {
                    "Fines": {
                        "Fine": [
                            {"fineId": "F1", "fineSum": "", "amount": "25.00"},
                            {"fineId": "F2", "fineSum": "MOP 15.50"},
                            {"fineId": "F3", "fineSum": "N/A", "amount": "7.25"},
                            {"fineId": "F4", "fineSum": ""},
                        ]
                    }
                },
            },
        )

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    result = client.get_fines()
    assert result["count"] == 4
    assert result["items"][0]["amount"] == 25.0
    assert result["items"][1]["amount"] == 15.5
    assert result["items"][3]["amount"] is None
    assert result["total_fines"] == 47.75


def test_p1_07_renew_all_preview_paginates_and_rejects_incomplete(
    isolated_env: Path,
) -> None:
    vault = _primo_vault()
    requested_offsets: list[int] = []

    def paged_handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params.get("offset", "1"))
        requested_offsets.append(offset)
        if offset == 1:
            loans = [{"loanId": f"L{i}", "canRenew": "Y"} for i in range(1, 101)]
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {"loans": {"loan": loans, "showMore": ["Y"]}},
                },
            )
        if offset == 2:
            loans = [{"loanId": f"L{i}", "canRenew": "Y"} for i in range(101, 106)]
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {"loans": {"loan": loans, "showMore": ["N"]}},
                },
            )
        return httpx.Response(404)

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(paged_handler))
    preview = client.renew_loans(renew_all=True, submit=False)
    assert requested_offsets == [1, 2]
    assert len(preview["loans"]) == 105
    assert preview["loans"][0]["loan_id"] == "L1"
    assert preview["loans"][-1]["loan_id"] == "L105"

    def stuck_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "loans": {
                        "loan": [{"loanId": "L1", "canRenew": True}],
                        "showMore": ["Y"],
                    }
                },
            },
        )

    stuck_client = LibraryAccountClient(vault, transport=httpx.MockTransport(stuck_handler))
    with pytest.raises(AppError) as stuck_exc:
        stuck_client.renew_loans(renew_all=True, submit=False)
    assert stuck_exc.value.code == "library_renew_preview_incomplete"

    def missing_id_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "loans": {
                        "loan": [{"title": "No ID", "canRenew": "Y"}],
                        "showMore": ["N"],
                    }
                },
            },
        )

    missing_client = LibraryAccountClient(vault, transport=httpx.MockTransport(missing_id_handler))
    with pytest.raises(AppError) as missing_exc:
        missing_client.renew_loans(renew_all=True, submit=False)
    assert missing_exc.value.code == "library_renew_preview_incomplete"


def test_p2_04_library_login_prefers_vault_paths(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_paths = config.AppPaths(
        data_dir=isolated_env / "custom-data",
        cache_dir=isolated_env / "custom-cache",
    )
    vault = SessionVault(custom_paths)
    captured: dict[str, Any] = {}

    def fake_prepare(*, ephemeral: bool | None = None, paths: Any = None) -> tuple[Path, bool]:
        captured["paths"] = paths
        raise AppError("stop", "stop")

    monkeypatch.setattr(library_login, "find_system_browser", lambda _p="": Path("/bin/echo"))
    monkeypatch.setattr(library_login, "_pick_free_port", lambda: 9556)
    monkeypatch.setattr(library_login, "_prepare_browser_profile", fake_prepare)
    with pytest.raises(AppError):
        library_login.login_library_via_browser(vault=vault)
    assert captured["paths"] == custom_paths


def test_p2_06_parse_cookie_header_rejects_controls_and_invalid_names() -> None:
    for bad in (
        "session=abc\r\nX-Evil: 1",
        "session=abc\nother=1",
        "session=abc\x00",
        "session=abc\x7f",
        "bad name=value",
        "bad@name=value",
        "foo(bar)=value",
        "no_equals",
    ):
        with pytest.raises(AppError) as exc_info:
            parse_cookie_header(bad)
        assert exc_info.value.code == "invalid_cookie"

    cookies = parse_cookie_header("Cookie: session=abc123; _cap_global=xyz")
    assert [(c.name, c.value) for c in cookies] == [
        ("session", "abc123"),
        ("_cap_global", "xyz"),
    ]


def test_p2_06_auth_uid_fallback_parses_nested_and_me_endpoints() -> None:
    assert (
        _extract_account_identifier({"data": {"user": {"user_no": "B22091234"}}})
        == "B22091234"
    )
    assert _extract_account_identifier({"username": "B22091234"}) == "B22091234"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(404)
        if request.url.path == "/api/users/me":
            return httpx.Response(200, json={"data": {"user": {"code": "B22091234"}}})
        return httpx.Response(404)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    record = auth.import_cookie_header("session=tc-cookie")
    assert record.account_key == account_key_from_identifier("B22091234")
    assert record.account_hint == "B22****34"
    assert json.loads(record.model_dump_json())["auth_method"] == "cookie_import"
