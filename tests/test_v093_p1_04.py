"""Regression tests for Issue #13 P1-04: empty/corrupted vault library conflict checks."""

from __future__ import annotations

import json
import threading
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from cityu_tronclass_mcp import cli, config, setup_web
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_login import (
    attach_existing_library_cookies,
    save_preserving_library,
)
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    account_key_from_identifier,
    export_portable_session,
)

ACCOUNT_A = account_key_from_identifier("B22000011")
ACCOUNT_B = account_key_from_identifier("B22000022")


def _cookies_by_domain(record: SessionRecord) -> dict[str, str]:
    return {(c.domain or "").lstrip(".").lower(): c.value for c in record.cookies}


def _conflict_record() -> SessionRecord:
    return SessionRecord(
        cookies=[
            StoredCookie(name="session", value="tc-a", domain=config.TRONCLASS_HOST),
            StoredCookie(name="ASP.NET_SessionId", value="urp-a", domain=config.URP_HOST),
            StoredCookie(name="JSESSIONID", value="primo-b", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_hint="B22****11",
        account_key=ACCOUNT_A,
        tronclass_lineage_id="tc-lineage-a",
        library_account_key=ACCOUNT_B,
        library_lineage_id="library-lineage-b",
    )


def _same_account_record() -> SessionRecord:
    return SessionRecord(
        cookies=[
            StoredCookie(name="session", value="tc-a", domain=config.TRONCLASS_HOST),
            StoredCookie(name="JSESSIONID", value="primo-a", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_hint="B22****11",
        account_key=ACCOUNT_A,
        tronclass_lineage_id="tc-lineage-a",
        library_account_key=ACCOUNT_A,
        library_lineage_id="library-lineage-a",
    )


def test_p1_04_empty_vault_conflicting_bundle_strips_primo_and_library_state() -> None:
    vault = SessionVault(config.resolve_paths())
    assert vault.load() is None

    merged = save_preserving_library(vault, _conflict_record())

    by_domain = _cookies_by_domain(merged)
    assert set(by_domain) == {config.TRONCLASS_HOST, config.URP_HOST}
    assert config.PRIMO_HOST not in by_domain
    assert merged.account_key == ACCOUNT_A
    assert merged.account_hint == "B22****11"
    assert merged.tronclass_lineage_id == "tc-lineage-a"
    assert merged.library_account_key == ""
    assert merged.library_lineage_id == ""
    assert merged.login_lineage_id

    reloaded = vault.load()
    assert reloaded is not None
    assert _cookies_by_domain(reloaded) == by_domain
    assert reloaded.library_account_key == ""
    assert reloaded.library_lineage_id == ""


def test_p1_04_empty_vault_pure_primo_conflict_is_rejected() -> None:
    vault = SessionVault(config.resolve_paths())
    conflict = SessionRecord(
        cookies=[StoredCookie(name="JSESSIONID", value="primo-b", domain=config.PRIMO_HOST)],
        auth_method="browser_sso",
        account_key=ACCOUNT_A,
        library_account_key=ACCOUNT_B,
        library_lineage_id="library-lineage-b",
    )

    with pytest.raises(AppError) as exc_info:
        save_preserving_library(vault, conflict)

    assert exc_info.value.code == "invalid_session_bundle"
    assert vault.load() is None


def test_p1_04_empty_vault_legitimate_bundle_keeps_same_account_primo() -> None:
    vault = SessionVault(config.resolve_paths())

    merged = save_preserving_library(vault, _same_account_record())

    assert _cookies_by_domain(merged) == {
        config.TRONCLASS_HOST: "tc-a",
        config.PRIMO_HOST: "primo-a",
    }
    assert merged.account_key == ACCOUNT_A
    assert merged.library_account_key == ACCOUNT_A
    assert merged.library_lineage_id == "library-lineage-a"
    assert merged.login_lineage_id

    # Library-only first import has no TronClass identity to conflict with.
    vault.clear()
    library_only = SessionRecord(
        cookies=[StoredCookie(name="JSESSIONID", value="primo-only", domain=config.PRIMO_HOST)],
        auth_method="browser_sso",
        library_account_key=ACCOUNT_A,
        library_lineage_id="library-only-lineage",
    )
    merged_library = save_preserving_library(vault, library_only)
    assert _cookies_by_domain(merged_library) == {config.PRIMO_HOST: "primo-only"}
    assert merged_library.library_account_key == ACCOUNT_A
    assert merged_library.library_lineage_id == "library-only-lineage"

    # TronClass-bound import with unverified library identity still fails closed.
    vault.clear()
    unverified = _conflict_record().model_copy(update={"library_account_key": ""})
    merged_unverified = save_preserving_library(vault, unverified)
    assert set(_cookies_by_domain(merged_unverified)) == {
        config.TRONCLASS_HOST,
        config.URP_HOST,
    }
    assert merged_unverified.library_account_key == ""
    assert merged_unverified.library_lineage_id == ""


def test_p1_04_import_session_into_empty_vault_enforces_conflict_check(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_vault = SessionVault(
        config.AppPaths(data_dir=tmp_path / "src-data", cache_dir=tmp_path / "src-cache")
    )
    source_vault.save(_conflict_record())
    bundle_file = tmp_path / "conflict.bundle"
    bundle_file.write_text(
        export_portable_session(source_vault, "strong-passphrase-123"),
        encoding="utf-8",
    )
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE", "strong-passphrase-123")

    target = SessionVault(config.resolve_paths())
    assert target.load() is None
    assert cli.main(["import-session", "--in", str(bundle_file)]) == 0

    reloaded = target.load()
    assert reloaded is not None
    assert set(_cookies_by_domain(reloaded)) == {config.TRONCLASS_HOST, config.URP_HOST}
    assert reloaded.account_key == ACCOUNT_A
    assert reloaded.library_account_key == ""
    assert reloaded.library_lineage_id == ""

    # A legitimate same-account portable bundle survives a first import with Primo intact.
    target.clear()
    source_ok = SessionVault(
        config.AppPaths(data_dir=tmp_path / "ok-data", cache_dir=tmp_path / "ok-cache")
    )
    source_ok.save(_same_account_record())
    ok_bundle = tmp_path / "ok.bundle"
    ok_bundle.write_text(
        export_portable_session(source_ok, "strong-passphrase-123"),
        encoding="utf-8",
    )
    assert cli.main(["import-session", "--in", str(ok_bundle)]) == 0
    reloaded_ok = target.load()
    assert reloaded_ok is not None
    assert _cookies_by_domain(reloaded_ok) == {
        config.TRONCLASS_HOST: "tc-a",
        config.PRIMO_HOST: "primo-a",
    }
    assert reloaded_ok.library_account_key == ACCOUNT_A
    assert reloaded_ok.library_lineage_id


def test_p1_04_setup_web_import_cookie_into_empty_vault_cleans_conflict(
    isolated_env: Path,
) -> None:
    conflict = _conflict_record()

    class FakeAuth:
        def import_cookie_header(self, cookie_header: str, *, verify: bool = True) -> SessionRecord:
            assert cookie_header == "session=tc-a"
            assert verify is True
            return conflict

    vault = SessionVault(config.resolve_paths())
    assert vault.load() is None
    srv = setup_web._make_setup_server(vault=vault, auth=FakeAuth(), port=0)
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
                {"csrf_token": csrf, "cookie_header": "session=tc-a"}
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
    assert set(_cookies_by_domain(reloaded)) == {config.TRONCLASS_HOST, config.URP_HOST}
    assert reloaded.library_account_key == ""
    assert reloaded.library_lineage_id == ""


def test_p1_04_corrupted_vault_attach_and_save_use_same_cleaning_logic(
    isolated_env: Path,
) -> None:
    class DamagedVault:
        def load(self) -> SessionRecord | None:
            raise AppError("vault_corrupted", "本地加密會話已損壞或金鑰不匹配。")

    raw = _conflict_record().model_copy(
        update={
            "cookies": [
                *_conflict_record().cookies,
                StoredCookie(name="evil", value="x", domain="evil.example.com"),
                StoredCookie(
                    name="EXPIRED",
                    value="drop",
                    domain=config.TRONCLASS_HOST,
                    expires=1,
                ),
            ],
            "login_lineage_id": "",
        }
    )
    cleaned = attach_existing_library_cookies(DamagedVault(), raw)  # type: ignore[arg-type]
    assert set(_cookies_by_domain(cleaned)) == {config.TRONCLASS_HOST, config.URP_HOST}
    assert cleaned.account_key == ACCOUNT_A
    assert cleaned.tronclass_lineage_id == "tc-lineage-a"
    assert cleaned.library_account_key == ""
    assert cleaned.library_lineage_id == ""
    assert cleaned.login_lineage_id

    # A legitimate same-account record survives a damaged vault, still sanitized.
    raw_ok = _same_account_record().model_copy(
        update={
            "cookies": [
                *_same_account_record().cookies,
                StoredCookie(name="evil", value="x", domain="evil.example.com"),
            ],
            "login_lineage_id": "",
        }
    )
    cleaned_ok = attach_existing_library_cookies(DamagedVault(), raw_ok)  # type: ignore[arg-type]
    assert _cookies_by_domain(cleaned_ok) == {
        config.TRONCLASS_HOST: "tc-a",
        config.PRIMO_HOST: "primo-a",
    }
    assert cleaned_ok.library_account_key == ACCOUNT_A
    assert cleaned_ok.library_lineage_id == "library-lineage-a"
    assert cleaned_ok.login_lineage_id

    # Pure-Primo conflict on a damaged vault fails closed instead of returning raw record.
    pure_conflict = SessionRecord(
        cookies=[StoredCookie(name="JSESSIONID", value="primo-b", domain=config.PRIMO_HOST)],
        auth_method="browser_sso",
        account_key=ACCOUNT_A,
        library_account_key=ACCOUNT_B,
    )
    with pytest.raises(AppError) as exc_info:
        attach_existing_library_cookies(DamagedVault(), pure_conflict)  # type: ignore[arg-type]
    assert exc_info.value.code == "invalid_session_bundle"

    # Fallback vault without merge_and_save goes through the same cleaning path.
    saved: list[SessionRecord] = []

    class FallbackVault(DamagedVault):
        def save(self, record: SessionRecord) -> None:
            saved.append(record)

    merged = save_preserving_library(FallbackVault(), raw)  # type: ignore[arg-type]
    assert saved == [merged]
    assert set(_cookies_by_domain(saved[0])) == {config.TRONCLASS_HOST, config.URP_HOST}
    assert saved[0].library_account_key == ""
    assert saved[0].library_lineage_id == ""

    # A real corrupted session file is replaced with the cleaned record, not the raw one.
    real_vault = SessionVault(config.resolve_paths())
    real_vault.paths.session_file.parent.mkdir(parents=True, exist_ok=True)
    real_vault.paths.session_file.write_bytes(b"corrupted-token")
    merged_real = save_preserving_library(real_vault, _conflict_record())
    assert set(_cookies_by_domain(merged_real)) == {config.TRONCLASS_HOST, config.URP_HOST}
    reloaded = real_vault.load()
    assert reloaded is not None
    assert set(_cookies_by_domain(reloaded)) == {config.TRONCLASS_HOST, config.URP_HOST}
    assert reloaded.library_account_key == ""
    assert reloaded.library_lineage_id == ""
