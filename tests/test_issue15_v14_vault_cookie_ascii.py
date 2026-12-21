"""Regression tests for Issue #15 V-14: vault ASCII cookie filtering and domain scope."""

from __future__ import annotations

import base64
import json
import time

import pytest
from cryptography.fernet import Fernet

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp import vault as vault_mod
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import build_valid_cookies, is_valid_ascii_cookie
from cityu_tronclass_mcp.vault import (
    PORTABLE_BUNDLE_HEADER,
    SessionRecord,
    SessionVault,
    StoredCookie,
    export_portable_session,
    import_portable_session,
)

HOST = config.TRONCLASS_HOST
URP_HOST = config.URP_HOST
PRIMO_HOST = config.PRIMO_HOST


def _seed(cookies: list[StoredCookie]) -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(SessionRecord(cookies=cookies, auth_method="browser_sso"))
    return vault


def _make_bundle(record: SessionRecord, passphrase: str) -> str:
    salt = b"0123456789abcdef"
    token = Fernet(vault_mod._derive_passphrase_fernet_key(passphrase, salt)).encrypt(
        record.model_dump_json().encode("utf-8")
    )
    return json.dumps(
        {
            "format": PORTABLE_BUNDLE_HEADER,
            "salt": base64.urlsafe_b64encode(salt).decode("ascii"),
            "payload": token.decode("ascii"),
        }
    )


def test_status_ignores_non_ascii_chinese_cookies() -> None:
    vault = _seed([StoredCookie(name="sid", value="中文", domain=f".{HOST}")])
    status = vault.status()
    assert status["logged_in"] is False
    assert status["tronclass_session"] is False
    assert status["cookie_count"] == 0
    assert status["urp_session"] is False
    assert status["library_session"] is False

    # Illegal cookie names and control characters are excluded as well.
    vault = _seed(
        [
            StoredCookie(name="顯示", value="abc", domain=HOST),
            StoredCookie(name="bad name", value="abc", domain=HOST),
            StoredCookie(name="ctrl", value="a\x00b", domain=HOST),
        ]
    )
    status = vault.status()
    assert status["logged_in"] is False
    assert status["tronclass_session"] is False
    assert status["cookie_count"] == 0

    # Valid ASCII cookies still count, and illegal Chinese cookies never inflate cookie_count.
    vault = _seed(
        [
            StoredCookie(name="session", value="ascii-ok", domain=f".{HOST}"),
            StoredCookie(name="display", value="澳門城市大學", domain=HOST),
            StoredCookie(name="中文", value="ok", domain=HOST),
        ]
    )
    status = vault.status()
    assert status["logged_in"] is True
    assert status["tronclass_session"] is True
    assert status["cookie_count"] == 1

    # URP / library readiness is likewise unaffected by illegal cookies.
    vault = _seed(
        [
            StoredCookie(name="ASP.NET_SessionId", value="urp-ok", domain=f".{URP_HOST}"),
            StoredCookie(name="urp_display", value="中文", domain=URP_HOST),
            StoredCookie(name="JSESSIONID", value="primo-ok", domain=f".{PRIMO_HOST}"),
            StoredCookie(name="primo_display", value="中文", domain=PRIMO_HOST),
        ]
    )
    status = vault.status()
    assert status["logged_in"] is False
    assert status["tronclass_session"] is False
    assert status["urp_session"] is True
    assert status["library_session"] is True
    assert status["cookie_count"] == 2

    assert is_valid_ascii_cookie("session", "ascii-ok") is True
    assert is_valid_ascii_cookie("session", "中文") is False


def test_valid_session_cookies_filters_ascii_and_preserves_domain_scope() -> None:
    now = int(time.time())
    cookies = [
        StoredCookie(name="domain_session", value="ok", domain=f".{HOST}"),
        StoredCookie(name="host_session", value="ok", domain=HOST),
        StoredCookie(name="upper_domain", value="ok", domain=f".{HOST.upper()}"),
        StoredCookie(name="urp_cookie", value="urp", domain=f".{URP_HOST}"),
        StoredCookie(name="primo_cookie", value="primo", domain=f".{PRIMO_HOST}"),
        StoredCookie(name="chinese_value", value="中文", domain=f".{HOST}"),
        StoredCookie(name="中文", value="ok", domain=HOST),
        StoredCookie(name="bad name", value="ok", domain=HOST),
        StoredCookie(name="control", value="a\x00b", domain=HOST),
        StoredCookie(name="expired", value="old", domain=f".{HOST}", expires=now - 10),
        StoredCookie(name="evil", value="x", domain="evil.example.com"),
        StoredCookie(name="evil_domain", value="x", domain=".evil.example.com"),
    ]
    valid = vault_mod._valid_session_cookies(cookies)
    by_name = {cookie.name: cookie for cookie in valid}
    assert set(by_name) == {
        "domain_session",
        "host_session",
        "upper_domain",
        "urp_cookie",
        "primo_cookie",
    }
    assert by_name["domain_session"].domain == f".{HOST}"
    assert by_name["host_session"].domain == HOST
    assert by_name["upper_domain"].domain == f".{HOST}"
    assert by_name["urp_cookie"].domain == f".{URP_HOST}"
    assert by_name["primo_cookie"].domain == f".{PRIMO_HOST}"


def test_export_import_preserves_domain_cookie_and_filters_chinese() -> None:
    vault = _seed(
        [
            StoredCookie(name="session", value="ascii-ok", domain=f".{HOST}"),
            StoredCookie(name="host_cookie", value="host-ok", domain=HOST),
            StoredCookie(name="display", value="中文", domain=HOST),
            StoredCookie(name="urp", value="urp-ok", domain=f".{URP_HOST}"),
        ]
    )
    bundle = export_portable_session(vault, "strong-passphrase-123")

    parsed = json.loads(bundle)
    salt = base64.urlsafe_b64decode(parsed["salt"].encode("ascii"))
    raw = Fernet(vault_mod._derive_passphrase_fernet_key("strong-passphrase-123", salt)).decrypt(
        parsed["payload"].encode("ascii")
    )
    stored = SessionRecord.model_validate_json(raw.decode("utf-8"))
    assert [cookie.name for cookie in stored.cookies] == ["session", "host_cookie", "urp"]
    assert stored.cookies[0].domain == f".{HOST}"
    assert stored.cookies[1].domain == HOST
    assert stored.cookies[2].domain == f".{URP_HOST}"

    imported = import_portable_session(bundle, "strong-passphrase-123")
    by_name = {cookie.name: cookie for cookie in imported.cookies}
    assert set(by_name) == {"session", "host_cookie", "urp"}
    assert by_name["session"].domain == f".{HOST}"
    assert by_name["host_cookie"].domain == HOST
    assert by_name["urp"].domain == f".{URP_HOST}"

    jar_cookies = {cookie.name: cookie for cookie in build_valid_cookies(imported).jar}
    assert jar_cookies["session"].domain == f".{HOST}"
    assert jar_cookies["session"].domain_specified is True
    assert jar_cookies["session"].domain_initial_dot is True
    assert jar_cookies["host_cookie"].domain == HOST
    assert jar_cookies["host_cookie"].domain_specified is False
    assert jar_cookies["host_cookie"].domain_initial_dot is False


def test_export_import_error_codes_unchanged() -> None:
    invalid_vault = _seed([StoredCookie(name="sid", value="中文", domain=f".{HOST}")])
    with pytest.raises(AppError) as export_invalid:
        export_portable_session(invalid_vault, "strong-passphrase-123")
    assert export_invalid.value.code == "not_authenticated"

    with pytest.raises(AppError) as weak_passphrase:
        export_portable_session(invalid_vault, "short")
    assert weak_passphrase.value.code == "weak_passphrase"

    expired_vault = _seed(
        [
            StoredCookie(
                name="session",
                value="abc",
                domain=f".{HOST}",
                expires=int(time.time()) - 10,
            )
        ]
    )
    with pytest.raises(AppError) as export_expired:
        export_portable_session(expired_vault, "strong-passphrase-123")
    assert export_expired.value.code == "not_authenticated"

    invalid_record = SessionRecord(
        cookies=[
            StoredCookie(name="sid", value="中文", domain=f".{HOST}"),
            StoredCookie(name="中文", value="ok", domain=HOST),
        ],
        auth_method="browser_sso",
    )
    with pytest.raises(AppError) as import_invalid:
        import_portable_session(_make_bundle(invalid_record, "strong-passphrase-123"), "strong-passphrase-123")
    assert import_invalid.value.code == "invalid_session_bundle"

    expired_record = SessionRecord(
        cookies=[
            StoredCookie(
                name="session",
                value="abc",
                domain=f".{HOST}",
                expires=int(time.time()) - 10,
            )
        ],
        auth_method="browser_sso",
    )
    with pytest.raises(AppError) as import_expired:
        import_portable_session(_make_bundle(expired_record, "strong-passphrase-123"), "strong-passphrase-123")
    assert import_expired.value.code == "invalid_session_bundle"

    evil_record = SessionRecord(
        cookies=[StoredCookie(name="evil", value="x", domain="evil.example.com")],
        auth_method="browser_sso",
    )
    with pytest.raises(AppError) as import_evil:
        import_portable_session(_make_bundle(evil_record, "strong-passphrase-123"), "strong-passphrase-123")
    assert import_evil.value.code == "invalid_session_bundle"

    empty_record = SessionRecord(cookies=[], auth_method="browser_sso")
    with pytest.raises(AppError) as import_empty:
        import_portable_session(_make_bundle(empty_record, "strong-passphrase-123"), "strong-passphrase-123")
    assert import_empty.value.code == "invalid_session_bundle"

    valid_vault = _seed([StoredCookie(name="session", value="abc", domain=f".{HOST}")])
    good_bundle = export_portable_session(valid_vault, "strong-passphrase-123")
    with pytest.raises(AppError) as wrong_passphrase:
        import_portable_session(good_bundle, "wrong-passphrase-123")
    assert wrong_passphrase.value.code == "invalid_passphrase"

    with pytest.raises(AppError) as bad_bundle:
        import_portable_session("{not json", "strong-passphrase-123")
    assert bad_bundle.value.code == "invalid_session_bundle"
