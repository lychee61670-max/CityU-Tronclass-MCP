"""Encrypted local session storage using Fernet and OS keyring."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import keyring
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, Field

from .config import APP_NAME, BASE_URL, AppPaths, resolve_paths
from .errors import AppError

KEYRING_ACCOUNT = "vault-key"
_LOCKS_GUARD = threading.Lock()


class _VaultLockEntry:
    def __init__(self) -> None:
        self.rlock = threading.RLock()
        self.depth = 0


_VAULT_LOCKS: dict[Path, _VaultLockEntry] = {}


def _get_vault_lock(data_dir: Path) -> _VaultLockEntry:
    resolved = data_dir.resolve()
    with _LOCKS_GUARD:
        entry = _VAULT_LOCKS.get(resolved)
        if entry is None:
            entry = _VaultLockEntry()
            _VAULT_LOCKS[resolved] = entry
        return entry


@contextlib.contextmanager
def _cross_process_lock(lock_path: Path, timeout: float = 5.0):
    """Best-effort advisory cross-process lock using msvcrt (Windows) or flock (POSIX)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if sys.platform == "win32":
            import msvcrt

            if os.lseek(fd, 0, os.SEEK_END) == 0:
                os.write(fd, b"\0")
            deadline = time.monotonic() + timeout
            while True:
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise AppError("vault_locked", "無法取得本地會話鎖定，請稍後再試。") from exc
                    time.sleep(0.02)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
        yield
    finally:
        if locked:
            with contextlib.suppress(OSError):
                if sys.platform == "win32":
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)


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
    """Manage Fernet-encrypted session persistence with pinned key backend."""

    def __init__(self, paths: AppPaths | None = None) -> None:
        self.paths = paths or resolve_paths()
        self._lock = _get_vault_lock(self.paths.data_dir)

    @property
    def _meta_file(self) -> Path:
        return self.paths.data_dir / "vault.meta.json"

    def _keyring_disabled(self) -> bool:
        return os.environ.get("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }

    def _read_key_backend(self) -> str:
        if not self._meta_file.exists():
            return ""
        try:
            payload = json.loads(self._meta_file.read_text(encoding="utf-8"))
            backend = str(payload.get("key_backend") or "")
            return backend if backend in {"keyring", "fallback_file"} else ""
        except Exception:
            return ""

    @property
    def _lock_file(self) -> Path:
        return self.paths.data_dir / ".vault.lock"

    @contextlib.contextmanager
    def _locked(self):
        with self._lock.rlock:
            is_outer = self._lock.depth == 0
            stack = contextlib.ExitStack()
            if is_outer:
                stack.enter_context(_cross_process_lock(self._lock_file))
            self._lock.depth += 1
            try:
                yield
            finally:
                self._lock.depth -= 1
                stack.close()

    def _ensure_secure_data_dir(self) -> None:
        if sys.platform != "win32":
            os.makedirs(self.paths.data_dir, mode=0o700, exist_ok=True)
        else:
            self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        self._restrict_path_permissions(self.paths.data_dir)

    def _atomic_write_bytes(self, target: Path, data: bytes) -> None:
        self._ensure_secure_data_dir()
        fd, tmp_name = tempfile.mkstemp(prefix=".vault_", suffix=".tmp", dir=str(self.paths.data_dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            self._restrict_path_permissions(tmp_path)
            os.replace(tmp_path, target)
            self._restrict_path_permissions(target)
        except Exception:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise

    def _write_key_backend(self, backend: str) -> None:
        payload = (json.dumps({"key_backend": backend}, ensure_ascii=False) + "\n").encode("utf-8")
        self._atomic_write_bytes(self._meta_file, payload)

    def _load_or_create_key(self) -> bytes:
        pinned = self._read_key_backend()

        if pinned == "keyring":
            if self._keyring_disabled():
                raise AppError(
                    "vault_keyring_unavailable",
                    "此會話由系統憑證庫（keyring）保護，但目前環境停用了 keyring。",
                    hint="請啟用系統憑證庫，或執行 `cityu-tronclass-mcp logout` 清除後重新登入。",
                )
            try:
                existing = keyring.get_password(APP_NAME, KEYRING_ACCOUNT)
                if existing:
                    return existing.encode("utf-8")
            except Exception as exc:
                raise AppError(
                    "vault_keyring_unavailable",
                    "無法讀取系統憑證庫中的加密金鑰，已拒絕切換備用金鑰以避免覆蓋。",
                    hint="請確認系統憑證庫可用，或執行 `cityu-tronclass-mcp logout` 後重新登入。",
                ) from exc
            raise AppError(
                "vault_keyring_unavailable",
                "系統憑證庫找不到對應的加密金鑰。",
                hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
            )

        if pinned == "fallback_file":
            key_file = self.paths.fallback_key_file
            if key_file.exists():
                raw = key_file.read_bytes().strip()
                if raw:
                    return raw
            raise AppError(
                "vault_key_missing",
                "找不到本地加密金鑰檔案。",
                hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
            )

        if not self._keyring_disabled():
            try:
                existing = keyring.get_password(APP_NAME, KEYRING_ACCOUNT)
                if existing:
                    self._write_key_backend("keyring")
                    return existing.encode("utf-8")
                generated = Fernet.generate_key().decode("utf-8")
                keyring.set_password(APP_NAME, KEYRING_ACCOUNT, generated)
                verified = keyring.get_password(APP_NAME, KEYRING_ACCOUNT)
                if verified:
                    self._write_key_backend("keyring")
                    return verified.encode("utf-8")
            except Exception:
                pass

        key_file = self.paths.fallback_key_file
        if key_file.exists():
            raw = key_file.read_bytes().strip()
            if raw:
                self._write_key_backend("fallback_file")
                return raw

        generated_bytes = Fernet.generate_key()
        self._atomic_write_bytes(key_file, generated_bytes)
        self._write_key_backend("fallback_file")
        return generated_bytes

    def _get_existing_key(self) -> bytes | None:
        pinned = self._read_key_backend()

        if pinned == "keyring" or (not pinned and not self._keyring_disabled()):
            if self._keyring_disabled() and pinned == "keyring":
                raise AppError(
                    "vault_keyring_unavailable",
                    "此會話由系統憑證庫（keyring）保護，但目前環境停用了 keyring。",
                    hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
                )
            try:
                existing = keyring.get_password(APP_NAME, KEYRING_ACCOUNT)
                if existing:
                    return existing.encode("utf-8")
            except Exception as exc:
                if pinned == "keyring":
                    raise AppError(
                        "vault_keyring_unavailable",
                        "無法存取系統憑證庫中的加密金鑰。",
                        hint="請確認系統憑證庫狀態，或執行 `cityu-tronclass-mcp logout` 後重新登入。",
                    ) from exc
            if pinned == "keyring":
                return None

        key_file = self.paths.fallback_key_file
        if key_file.exists():
            raw = key_file.read_bytes().strip()
            if raw:
                return raw
        return None

    @staticmethod
    def _restrict_path_permissions(path: Path) -> None:
        if sys.platform == "win32":
            username = os.environ.get("USERNAME", "").strip()
            if not username:
                with contextlib.suppress(OSError):
                    username = os.getlogin()
            domain = os.environ.get("USERDOMAIN", "").strip()
            principal = f"{domain}\\{username}" if (domain and username and "\\" not in username) else username
            if principal:
                perm = f"{principal}:(OI)(CI)(F)" if path.is_dir() else f"{principal}:(F)"
                with contextlib.suppress(OSError):
                    subprocess.run(
                        ["icacls", str(path), "/inheritance:r", "/grant:r", perm],
                        check=False,
                        capture_output=True,
                    )
            return
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700 if path.is_dir() else 0o600)

    def save(self, record: SessionRecord) -> None:
        with self._locked():
            key = self._load_or_create_key()
            fernet = Fernet(key)
            encrypted = fernet.encrypt(record.model_dump_json().encode("utf-8"))
            self._atomic_write_bytes(self.paths.session_file, encrypted)

    def load(self) -> SessionRecord | None:
        with self._locked():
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

    def update_cookies(self, updater: Callable[[SessionRecord], SessionRecord | None]) -> bool:
        """Atomically update persisted cookies under process + thread locks."""
        with self._locked():
            current = self.load()
            if current is None:
                return False
            updated = updater(current)
            if updated is None:
                return False
            self.save(updated)
            return True

    def clear(self, *, clear_cache: bool = True) -> bool:
        with self._locked():
            removed = False
            for path in (self.paths.session_file, self.paths.fallback_key_file, self._meta_file):
                if path.exists():
                    path.unlink()
                    removed = True
            if clear_cache and self.paths.materials_cache_dir.exists():
                shutil.rmtree(self.paths.materials_cache_dir, ignore_errors=True)
                removed = True
            if not self._keyring_disabled():
                with contextlib.suppress(Exception):
                    if keyring.get_password(APP_NAME, KEYRING_ACCOUNT) is not None:
                        keyring.delete_password(APP_NAME, KEYRING_ACCOUNT)
                        removed = True
            return removed

    def status(self, *, include_local_path: bool = False) -> dict[str, Any]:
        backend = self._read_key_backend() or None
        base: dict[str, Any] = {
            "logged_in": False,
            "auth_method": None,
            "account_hint": "",
            "saved_at": None,
            "cookie_count": 0,
            "key_backend": backend,
        }
        if backend == "fallback_file":
            base["security_note"] = (
                "目前使用同目錄 `.vault.key` 儲存金鑰（常見於無系統憑證庫環境），安全性等同本機檔案權限隔離。"
            )
        if include_local_path:
            base["session_file"] = str(self.paths.session_file)

        if not self.paths.session_file.exists():
            return base
        try:
            record = self.load()
        except AppError as exc:
            return {**base, "error": exc.to_result()["error"]}
        if record is None:
            return base
        return {
            **base,
            "logged_in": bool(record.cookies),
            "auth_method": record.auth_method,
            "account_hint": record.account_hint,
            "saved_at": record.saved_at,
            "cookie_count": len(record.cookies),
        }
