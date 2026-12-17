"""Encrypted local session storage using Fernet and OS keyring."""

from __future__ import annotations

import contextlib
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import keyring
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, Field

from .config import APP_NAME, BASE_URL, AppPaths, resolve_paths
from .errors import AppError

KEYRING_ACCOUNT = "vault-key"


def mask_account(value: str) -> str:
    """Mask a student ID or username so only prefix/suffix hints remain."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 3:
        return "*" * len(cleaned)
    if len(cleaned) <= 5:
        return f"{cleaned[0]}{'*' * (len(cleaned) - 2)}{cleaned[-1]}"
    return f"{cleaned[:3]}{'*' * (len(cleaned) - 5)}{cleaned[-2:]}"


class StoredCookie(BaseModel):
    """Minimal cookie fields persisted inside the encrypted session vault."""

    name: str
    value: str
    domain: str
    path: str = "/"
    expires: int | None = None


class SessionRecord(BaseModel):
    """Encrypted session payload stored locally after authentication."""

    cookies: list[StoredCookie] = Field(default_factory=list)
    saved_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    auth_method: str
    account_hint: str = ""
    base_url: str = BASE_URL


class SessionVault:
    """Manage Fernet-encrypted session persistence."""

    def __init__(self, paths: AppPaths | None = None) -> None:
        self.paths = paths or resolve_paths()

    def _keyring_disabled(self) -> bool:
        return os.environ.get("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }

    def _load_or_create_key(self) -> bytes:
        if not self._keyring_disabled():
            try:
                existing = keyring.get_password(APP_NAME, KEYRING_ACCOUNT)
                if existing:
                    return existing.encode("utf-8")
                generated = Fernet.generate_key().decode("utf-8")
                keyring.set_password(APP_NAME, KEYRING_ACCOUNT, generated)
                verified = keyring.get_password(APP_NAME, KEYRING_ACCOUNT)
                if verified:
                    return verified.encode("utf-8")
            except Exception:
                pass

        key_file = self.paths.fallback_key_file
        if key_file.exists():
            raw = key_file.read_bytes().strip()
            if raw:
                return raw

        generated_bytes = Fernet.generate_key()
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        key_file.write_bytes(generated_bytes)
        self._restrict_file_permissions(key_file)
        return generated_bytes

    def _get_existing_key(self) -> bytes | None:
        if not self._keyring_disabled():
            try:
                existing = keyring.get_password(APP_NAME, KEYRING_ACCOUNT)
                if existing:
                    return existing.encode("utf-8")
            except Exception:
                pass

        key_file = self.paths.fallback_key_file
        if key_file.exists():
            raw = key_file.read_bytes().strip()
            if raw:
                return raw
        return None

    @staticmethod
    def _restrict_file_permissions(path: Path) -> None:
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)

    def save(self, record: SessionRecord) -> None:
        key = self._load_or_create_key()
        fernet = Fernet(key)
        encrypted = fernet.encrypt(record.model_dump_json().encode("utf-8"))
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        self.paths.session_file.write_bytes(encrypted)
        self._restrict_file_permissions(self.paths.session_file)

    def load(self) -> SessionRecord | None:
        session_file = self.paths.session_file
        if not session_file.exists():
            return None
        key = self._get_existing_key()
        if not key:
            raise AppError(
                "vault_key_missing",
                "找到本地會話檔案，但無法讀取加密金鑰。",
                hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
            )
        try:
            decrypted = Fernet(key).decrypt(session_file.read_bytes())
            return SessionRecord.model_validate_json(decrypted.decode("utf-8"))
        except InvalidToken as exc:
            raise AppError(
                "vault_corrupted",
                "本地加密會話已損壞或金鑰不匹配。",
                hint="請執行 `cityu-tronclass-mcp logout` 清除會話後重新登入。",
            ) from exc

    def clear(self) -> bool:
        removed = False
        if self.paths.session_file.exists():
            self.paths.session_file.unlink()
            removed = True
        return removed

    def status(self) -> dict[str, Any]:
        if not self.paths.session_file.exists():
            return {
                "logged_in": False,
                "auth_method": None,
                "account_hint": "",
                "saved_at": None,
                "cookie_count": 0,
                "session_file": str(self.paths.session_file),
            }
        try:
            record = self.load()
        except AppError as exc:
            return {
                "logged_in": False,
                "auth_method": None,
                "account_hint": "",
                "saved_at": None,
                "cookie_count": 0,
                "session_file": str(self.paths.session_file),
                "error": exc.to_result()["error"],
            }
        if record is None:
            return {
                "logged_in": False,
                "auth_method": None,
                "account_hint": "",
                "saved_at": None,
                "cookie_count": 0,
                "session_file": str(self.paths.session_file),
            }
        return {
            "logged_in": bool(record.cookies),
            "auth_method": record.auth_method,
            "account_hint": record.account_hint,
            "saved_at": record.saved_at,
            "cookie_count": len(record.cookies),
            "session_file": str(self.paths.session_file),
        }
