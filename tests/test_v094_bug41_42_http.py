"""Regression tests for Issue #14 BUG-41 (cookie lineage merge) and BUG-42 (probe/SSO hosts)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    TronClassHttpClient,
    build_valid_cookies,
    is_login_redirect_url,
    persist_cookie_jar_updates,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _vault_with(record: SessionRecord) -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(record)
    return vault


def test_bug41_same_library_lineage_keeps_concurrent_primo_rotation(
    isolated_env: Any,
) -> None:
    old_record = SessionRecord(
        cookies=[StoredCookie(name="JSESSIONID", value="primo-OLD", domain=config.PRIMO_HOST)],
        auth_method="browser_sso",
        saved_at="2026-12-19T00:00:00+00:00",
        login_lineage_id="login-A",
        library_lineage_id="lib-A",
    )
    vault = _vault_with(old_record)
    latest = old_record.model_copy(
        update={
            "saved_at": "2026-12-19T00:05:00+00:00",
            "auth_method": "cookie_import",
            "login_lineage_id": "login-B",
        }
    )
    vault.save(latest)

    rotated = old_record.model_copy(
        update={"cookies": [StoredCookie(name="JSESSIONID", value="primo-ROTATED", domain=config.PRIMO_HOST)]}
    )
    persist_cookie_jar_updates(vault, old_record, build_valid_cookies(rotated).jar)

    current = vault.load()
    assert current is not None
    assert [c.value for c in current.cookies] == ["primo-ROTATED"]
    assert current.saved_at == latest.saved_at
    assert current.auth_method == latest.auth_method

    # A stale request from the same lineage still cannot roll back a newer rotation.
    vault.save(
        latest.model_copy(
            update={
                "cookies": [StoredCookie(name="JSESSIONID", value="primo-ROTATED", domain=config.PRIMO_HOST)]
            }
        )
    )
    stale = old_record.model_copy(
        update={"cookies": [StoredCookie(name="JSESSIONID", value="primo-STALE", domain=config.PRIMO_HOST)]}
    )
    persist_cookie_jar_updates(vault, old_record, build_valid_cookies(stale).jar)
    current_after_stale = vault.load()
    assert current_after_stale is not None
    assert [c.value for c in current_after_stale.cookies] == ["primo-ROTATED"]


def test_bug41_same_tronclass_lineage_keeps_rotation_across_metadata_change(
    isolated_env: Any,
) -> None:
    old_record = SessionRecord(
        cookies=[StoredCookie(name="session", value="tc-OLD", domain=config.TRONCLASS_HOST)],
        auth_method="browser_sso",
        saved_at="2026-12-19T00:00:00+00:00",
        login_lineage_id="login-A",
        tronclass_lineage_id="tc-A",
    )
    vault = _vault_with(old_record)
    latest = old_record.model_copy(
        update={
            "saved_at": "2026-12-19T00:05:00+00:00",
            "auth_method": "keycloak_cas",
        }
    )
    vault.save(latest)
    rotated = old_record.model_copy(
        update={"cookies": [StoredCookie(name="session", value="tc-NEW", domain=config.TRONCLASS_HOST)]}
    )

    persist_cookie_jar_updates(vault, old_record, build_valid_cookies(rotated).jar)

    current = vault.load()
    assert current is not None
    assert [c.value for c in current.cookies] == ["tc-NEW"]


@pytest.mark.parametrize(
    ("saved_at", "auth_method"),
    [
        ("2026-12-19T00:05:00+00:00", "browser_sso"),
        ("2026-12-19T00:00:00+00:00", "cookie_import"),
    ],
)
def test_bug41_missing_lineage_falls_back_to_saved_at_and_auth_method(
    isolated_env: Any,
    saved_at: str,
    auth_method: str,
) -> None:
    old_record = SessionRecord(
        cookies=[StoredCookie(name="session", value="tc-OLD", domain=config.TRONCLASS_HOST)],
        auth_method="browser_sso",
        saved_at="2026-12-19T00:00:00+00:00",
    )
    vault = _vault_with(old_record)
    vault.save(old_record.model_copy(update={"saved_at": saved_at, "auth_method": auth_method}))
    rotated = old_record.model_copy(
        update={"cookies": [StoredCookie(name="session", value="tc-NEW", domain=config.TRONCLASS_HOST)]}
    )

    persist_cookie_jar_updates(vault, old_record, build_valid_cookies(rotated).jar)

    current = vault.load()
    assert current is not None
    assert [c.value for c in current.cookies] == ["tc-OLD"]


def test_bug41_missing_lineage_allows_merge_when_metadata_matches(
    isolated_env: Any,
) -> None:
    old_record = SessionRecord(
        cookies=[StoredCookie(name="session", value="tc-OLD", domain=config.TRONCLASS_HOST)],
        auth_method="browser_sso",
        saved_at="2026-12-19T00:00:00+00:00",
    )
    vault = _vault_with(old_record)
    rotated = old_record.model_copy(
        update={"cookies": [StoredCookie(name="session", value="tc-NEW", domain=config.TRONCLASS_HOST)]}
    )

    persist_cookie_jar_updates(vault, old_record, build_valid_cookies(rotated).jar)

    current = vault.load()
    assert current is not None
    assert [c.value for c in current.cookies] == ["tc-NEW"]


def test_bug41_mismatched_lineage_is_still_rejected_even_with_same_metadata(
    isolated_env: Any,
) -> None:
    old_record = SessionRecord(
        cookies=[StoredCookie(name="JSESSIONID", value="primo-OLD", domain=config.PRIMO_HOST)],
        auth_method="browser_sso",
        saved_at="2026-12-19T00:00:00+00:00",
        login_lineage_id="login-A",
        library_lineage_id="lib-A",
    )
    vault = _vault_with(old_record)
    vault.save(old_record.model_copy(update={"library_lineage_id": "lib-B"}))
    rotated = old_record.model_copy(
        update={"cookies": [StoredCookie(name="JSESSIONID", value="primo-ROTATED", domain=config.PRIMO_HOST)]}
    )

    persist_cookie_jar_updates(vault, old_record, build_valid_cookies(rotated).jar)

    current = vault.load()
    assert current is not None
    assert [c.value for c in current.cookies] == ["primo-OLD"]


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 401, "semesters": []},
        {"code": "401", "semesters": []},
        {"status": 401, "semesters": []},
        {"success": False, "semesters": []},
        {"error": "unauthorized", "semesters": []},
        {"semesters": "not-a-list"},
        {"ok": True},
    ],
)
def test_bug42_probe_rejects_error_or_non_semester_payloads(payload: dict[str, Any]) -> None:
    probe = httpx.Response(200, json=payload)
    assert TronClassHttpClient._probe_confirms_session(probe) is False


@pytest.mark.parametrize(
    "probe",
    [
        httpx.Response(403, json={"code": 401, "semesters": []}),
        httpx.Response(403, json={"semesters": []}),
        httpx.Response(200, text="<html>login</html>", headers={"Content-Type": "text/html"}),
        httpx.Response(200, text="not json"),
    ],
)
def test_bug42_probe_rejects_non_200_html_and_non_json(probe: httpx.Response) -> None:
    assert TronClassHttpClient._probe_confirms_session(probe) is False


def test_bug42_probe_accepts_valid_session_payload() -> None:
    assert TronClassHttpClient._probe_confirms_session(httpx.Response(200, json={"semesters": []}))
    assert TronClassHttpClient._probe_confirms_session(httpx.Response(200, json={"semesters": [{"id": 1}]}))


def test_bug42_403_with_expired_probe_envelope_is_not_authenticated(
    isolated_env: Any,
) -> None:
    vault = _vault_with(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/forbidden":
            return httpx.Response(403)
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"code": 401, "semesters": []})
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.get_raw("/api/forbidden")
    assert exc_info.value.code == "not_authenticated"


@pytest.mark.parametrize(
    "url",
    [
        "https://login.live.com/oauth20_authorize.srf",
        "https://account.live.com/Consent/Update",
        "https://login.msftauth.net/oauth2/v2.0/authorize",
        "https://foo.msftauth.net/login",
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "https://login.microsoftonline.com./common/oauth2/v2.0/authorize",
        "https://foo.microsoftonline.com/login",
        "https://login.msauth.net/login",
        "https://tcidentity.cityu.edu.mo/auth/realms/cityu",
        "https://tronclass.cityu.edu.mo/login",
    ],
)
def test_bug42_login_redirect_url_covers_external_sso_hosts(url: str) -> None:
    assert is_login_redirect_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "https://live.com/",
        "https://msftauth.net/",
        "https://notlive.com/oauth20_authorize.srf",
        "https://evil-live.com/oauth20_authorize.srf",
        "https://login.live.com.evil.example/oauth20_authorize.srf",
        "https://login.live.com/logout",
        "https://login.live.com/signout",
        "https://login.microsoftonline.com/common/oauth2/v2.0/logout",
    ],
)
def test_bug42_login_redirect_url_rejects_unrelated_and_logout_hosts(url: str) -> None:
    assert is_login_redirect_url(url) is False


@pytest.mark.parametrize(
    "location",
    [
        "https://login.live.com/oauth20_authorize.srf",
        "https://account.live.com/Consent/Update",
        "https://login.msftauth.net/oauth2/v2.0/authorize",
    ],
)
def test_bug42_get_raw_redirect_to_external_sso_is_not_authenticated(
    isolated_env: Any,
    location: str,
) -> None:
    vault = _vault_with(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/api/data":
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(500)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.get_raw("/api/data")

    assert exc_info.value.code == "not_authenticated"
    assert len(requested) == 1
