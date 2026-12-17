"""Tests for encrypted SessionVault and account masking."""

from __future__ import annotations

from pathlib import Path

import pytest

from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie, mask_account


def test_mask_account() -> None:
    assert mask_account("") == ""
    assert mask_account("ab") == "**"
    assert mask_account("B22091234") == "B22****34"


def test_vault_roundtrip_and_clear(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    assert vault.status()["logged_in"] is False
    assert vault.load() is None

    rec = SessionRecord(
        cookies=[StoredCookie(name="session", value="secret-cookie-value", domain="tronclass.cityu.edu.mo")],
        auth_method="keycloak_cas",
        account_hint="B22****34",
    )
    vault.save(rec)

    raw_bytes = vault.paths.session_file.read_bytes()
    assert b"secret-cookie-value" not in raw_bytes

    loaded = vault.load()
    assert loaded is not None
    assert loaded.cookies[0].value == "secret-cookie-value"
    assert vault.status()["logged_in"] is True
    assert vault.status()["cookie_count"] == 1

    browser_profile = vault.paths.data_dir / "browser-profile"
    browser_profile.mkdir(parents=True, exist_ok=True)
    (browser_profile / "Cookies").write_text("persistent-sso", encoding="utf-8")
    assert vault.clear() is True
    assert vault.load() is None
    assert vault.status()["logged_in"] is False
    assert not browser_profile.exists()


def test_vault_corrupted_raises(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    rec = SessionRecord(
        cookies=[StoredCookie(name="session", value="abc", domain="tronclass.cityu.edu.mo")],
        auth_method="cookie_import",
    )
    vault.save(rec)
    vault.paths.session_file.write_bytes(b"corrupted-token")
    with pytest.raises(AppError) as exc_info:
        vault.load()
    assert exc_info.value.code == "vault_corrupted"
