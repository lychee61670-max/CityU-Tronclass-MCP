"""Encrypted local session storage using Fernet and OS keyring."""

from __future__ import annotations

import base64
import contextlib
import hashlib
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
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from pydantic import BaseModel, Field

from .config import APP_NAME, BASE_URL, PRIMO_HOST, URP_HOST, VAULT_KEY_ENV, AppPaths, resolve_paths
from .errors import AppError

KEYRING_ACCOUNT = "vault-key"
PORTABLE_BUNDLE_HEADER = "CITYU-MCP-SESSION-V1"
_LOCKS_GUARD = threading.Lock()
_ACL_LOCK = threading.Lock()
_ACL_APPLIED_DIRS: set[Path] = set()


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
    urp_warning: str = ""


def _derive_env_fernet_key(raw: str) -> bytes:
    cleaned = raw.strip().encode("utf-8")
    try:
        Fernet(cleaned)
        return cleaned
    except Exception:
        return base64.urlsafe_b64encode(hashlib.sha256(cleaned).digest())


def _derive_passphrase_fernet_key(passphrase: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=480_000,
    )
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


class SessionVault:
    """Manage Fernet-encrypted session persistence with pinned key backend and in-memory mtime cache."""

    def __init__(self, paths: AppPaths | None = None) -> None:
        self.paths = paths or resolve_paths()
        self._lock = _get_vault_lock(self.paths.data_dir)
        self._cached_key: tuple[str, bytes] | None = None
        self._cached_record: tuple[tuple[int, int], SessionRecord] | None = None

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
        if os.environ.get(VAULT_KEY_ENV, "").strip():
            return "env_key"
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
        if not self._restrict_path_permissions(self.paths.data_dir):
            raise AppError(
                "vault_permissions_failed",
                "無法將本地會話目錄限制為僅目前使用者可存取。",
                hint="請將 CITYU_TRONCLASS_MCP_HOME 指向本機 NTFS/ext4 等支援權限的目錄，避免 FAT、共享目錄或網路磁碟。",
            )

    def _atomic_write_bytes(self, target: Path, data: bytes) -> None:
        self._ensure_secure_data_dir()
        fd, tmp_name = tempfile.mkstemp(prefix=".vault_", suffix=".tmp", dir=str(self.paths.data_dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            if not self._restrict_path_permissions(tmp_path):
                raise AppError("vault_permissions_failed", "無法限制本地會話暫存檔的存取權限。")
            os.replace(tmp_path, target)
            if not self._restrict_path_permissions(target):
                raise AppError("vault_permissions_failed", "無法限制本地會話檔案的存取權限。")
        except Exception:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise

    def _write_key_backend(self, backend: str) -> None:
        payload = (json.dumps({"key_backend": backend}, ensure_ascii=False) + "\n").encode("utf-8")
        self._atomic_write_bytes(self._meta_file, payload)

    def _load_or_create_key(self) -> bytes:
        env_raw = os.environ.get(VAULT_KEY_ENV, "").strip()
        if env_raw:
            derived = _derive_env_fernet_key(env_raw)
            self._cached_key = ("env_key", derived)
            return derived

        pinned = self._read_key_backend()
        if self._cached_key is not None and self._cached_key[0] == pinned and pinned in {"keyring", "fallback_file"}:
            return self._cached_key[1]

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
                    key_bytes = existing.encode("utf-8")
                    self._cached_key = ("keyring", key_bytes)
                    return key_bytes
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
                    self._cached_key = ("fallback_file", raw)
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
                    key_bytes = existing.encode("utf-8")
                    self._cached_key = ("keyring", key_bytes)
                    return key_bytes
                generated = Fernet.generate_key().decode("utf-8")
                keyring.set_password(APP_NAME, KEYRING_ACCOUNT, generated)
                verified = keyring.get_password(APP_NAME, KEYRING_ACCOUNT)
                if verified:
                    self._write_key_backend("keyring")
                    key_bytes = verified.encode("utf-8")
                    self._cached_key = ("keyring", key_bytes)
                    return key_bytes
            except Exception:
                pass

        key_file = self.paths.fallback_key_file
        if key_file.exists():
            raw = key_file.read_bytes().strip()
            if raw:
                self._write_key_backend("fallback_file")
                self._cached_key = ("fallback_file", raw)
                return raw

        generated_bytes = Fernet.generate_key()
        self._atomic_write_bytes(key_file, generated_bytes)
        self._write_key_backend("fallback_file")
        self._cached_key = ("fallback_file", generated_bytes)
        return generated_bytes

    def _get_existing_key(self) -> bytes | None:
        env_raw = os.environ.get(VAULT_KEY_ENV, "").strip()
        if env_raw:
            derived = _derive_env_fernet_key(env_raw)
            self._cached_key = ("env_key", derived)
            return derived

        pinned = self._read_key_backend()
        if self._cached_key is not None and self._cached_key[0] == pinned and pinned in {"keyring", "fallback_file"}:
            return self._cached_key[1]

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
                    key_bytes = existing.encode("utf-8")
                    self._cached_key = ("keyring", key_bytes)
                    return key_bytes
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
                self._cached_key = ("fallback_file", raw)
                return raw
        return None

    @staticmethod
    def _restrict_path_permissions(path: Path) -> bool:
        if sys.platform == "win32":
            resolved = path.resolve()
            # Apply inheritable owner-only ACL once per directory; child files inherit automatically.
            dir_target = resolved if path.is_dir() else resolved.parent
            with _ACL_LOCK:
                if dir_target in _ACL_APPLIED_DIRS or (not path.is_dir() and resolved in _ACL_APPLIED_DIRS):
                    return True
            username = os.environ.get("USERNAME", "").strip()
            if not username:
                with contextlib.suppress(OSError):
                    username = os.getlogin()
            domain = os.environ.get("USERDOMAIN", "").strip()
            principal = f"{domain}\\{username}" if (domain and username and "\\" not in username) else username
            if not principal:
                return False
            target_str = str(dir_target)
            perm = f"{principal}:(OI)(CI)(F)"
            try:
                completed = subprocess.run(
                    ["icacls", target_str, "/inheritance:r", "/grant:r", perm],
                    check=False,
                    capture_output=True,
                    timeout=10,
                )
            except (OSError, subprocess.SubprocessError):
                return False
            if completed.returncode != 0:
                return False
            with _ACL_LOCK:
                _ACL_APPLIED_DIRS.add(dir_target)
            return True
        try:
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        except OSError:
            return False
        return True

    def save(self, record: SessionRecord) -> None:
        with self._locked():
            key = self._load_or_create_key()
            fernet = Fernet(key)
            encrypted = fernet.encrypt(record.model_dump_json().encode("utf-8"))
            self._atomic_write_bytes(self.paths.session_file, encrypted)
            st = self.paths.session_file.stat()
            self._cached_record = ((st.st_mtime_ns, st.st_size), record)

    def load(self) -> SessionRecord | None:
        with self._locked():
            session_file = self.paths.session_file
            if not session_file.exists():
                self._cached_record = None
                return None
            st = session_file.stat()
            stamp = (st.st_mtime_ns, st.st_size)
            if self._cached_record is not None and self._cached_record[0] == stamp:
                return self._cached_record[1]
            key = self._get_existing_key()
            if not key:
                raise AppError(
                    "vault_key_missing",
                    "找到本地會話檔案，但無法讀取加密金鑰。",
                    hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
                )
            try:
                decrypted = Fernet(key).decrypt(session_file.read_bytes())
                record = SessionRecord.model_validate_json(decrypted.decode("utf-8"))
                self._cached_record = (stamp, record)
                return record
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
            self._cached_key = None
            self._cached_record = None
            removed = False
            for path in (self.paths.session_file, self.paths.fallback_key_file, self._meta_file):
                if path.exists():
                    path.unlink()
                    removed = True
            browser_profile_dir = self.paths.data_dir / "browser-profile"
            if browser_profile_dir.exists():
                for _ in range(5):
                    shutil.rmtree(browser_profile_dir, ignore_errors=True)
                    if not browser_profile_dir.exists():
                        break
                    time.sleep(0.2)
                if browser_profile_dir.exists():
                    raise AppError(
                        "browser_profile_in_use",
                        "瀏覽器登入配置仍被佔用，無法完成登出。",
                        hint="請先關閉 CityU-Tronclass-MCP 的登入瀏覽器，再執行一次 `logout`。",
                    )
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
        from .http_client import get_circuit_breaker_status

        backend = self._read_key_backend() or None
        base: dict[str, Any] = {
            "logged_in": False,
            "auth_method": None,
            "account_hint": "",
            "saved_at": None,
            "cookie_count": 0,
            "urp_session": False,
            "urp_warning": "",
            "library_session": False,
            "key_backend": backend,
            "circuit_breakers": get_circuit_breaker_status(),
        }
        if backend == "fallback_file":
            base["security_note"] = (
                "目前使用同目錄 `.vault.key` 儲存金鑰（常見於無系統憑證庫或容器環境），安全性等同本機檔案權限隔離；"
                f"容器部署亦可改用環境變數 `{VAULT_KEY_ENV}` 注入金鑰。"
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
        now = time.time()
        urp_ready = any(
            c.domain.lstrip(".").lower() == URP_HOST and (c.expires is None or c.expires > now)
            for c in record.cookies
            if c.name and c.value
        )
        library_ready = any(
            c.domain.lstrip(".").lower() == PRIMO_HOST and (c.expires is None or c.expires > now)
            for c in record.cookies
            if c.name and c.value
        )
        urp_warning = record.urp_warning
        if record.cookies and not urp_ready and not urp_warning:
            urp_warning = "目前會話僅含 TronClass Cookie（缺少 urp.cityu.edu.mo 會話），URP 課表/成績工具需要透過 `login-browser` 或 `import-session` 登入。"
        return {
            **base,
            "logged_in": bool(record.cookies),
            "auth_method": record.auth_method,
            "account_hint": record.account_hint,
            "saved_at": record.saved_at,
            "cookie_count": len(record.cookies),
            "urp_session": urp_ready,
            "urp_warning": urp_warning,
            "library_session": library_ready,
        }


def export_portable_session(vault: SessionVault, passphrase: str) -> str:
    """Export the encrypted vault session into a passphrase-protected portable bundle."""
    if len(passphrase.strip()) < 8:
        raise AppError("weak_passphrase", "匯出會話口令長度至少需要 8 個字元。")
    record = vault.load()
    if record is None or not record.cookies:
        raise AppError("not_authenticated", "目前沒有可匯出的本地登入會話。")

    salt = os.urandom(16)
    token = Fernet(_derive_passphrase_fernet_key(passphrase.strip(), salt)).encrypt(
        record.model_dump_json().encode("utf-8")
    )
    bundle = {
        "format": PORTABLE_BUNDLE_HEADER,
        "salt": base64.urlsafe_b64encode(salt).decode("ascii"),
        "payload": token.decode("ascii"),
    }
    return json.dumps(bundle, ensure_ascii=False)


def import_portable_session(bundle_text: str, passphrase: str) -> SessionRecord:
    """Decrypt and validate a passphrase-protected portable session bundle."""
    if not passphrase.strip():
        raise AppError("invalid_passphrase", "請提供匯入口令。")
    try:
        bundle = json.loads(bundle_text.strip())
    except ValueError as exc:
        raise AppError("invalid_session_bundle", "無法解析會話匯入套件（非合法 JSON）。") from exc

    if not isinstance(bundle, dict) or bundle.get("format") != PORTABLE_BUNDLE_HEADER:
        raise AppError("invalid_session_bundle", "不支援的會話匯入套件格式。")
    try:
        salt = base64.urlsafe_b64decode(str(bundle.get("salt") or "").encode("ascii"))
        payload = str(bundle.get("payload") or "").encode("ascii")
        raw = Fernet(_derive_passphrase_fernet_key(passphrase.strip(), salt)).decrypt(payload)
        record = SessionRecord.model_validate_json(raw.decode("utf-8"))
    except InvalidToken as exc:
        raise AppError("invalid_passphrase", "解密會話套件失敗：口令不正確或內容已損壞。") from exc
    except Exception as exc:
        raise AppError("invalid_session_bundle", f"會話套件內容無效：{type(exc).__name__}") from exc

    if not record.cookies:
        raise AppError("invalid_session_bundle", "會話套件中不包含任何 Cookie。")
    return record
