"""Encrypted local session storage using Fernet and OS keyring."""

from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import json
import os
import secrets
import shutil
import stat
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

from .config import (
    ALLOWED_SESSION_COOKIE_HOSTS,
    APP_NAME,
    BASE_URL,
    PRIMO_HOST,
    TRONCLASS_HOST,
    URP_HOST,
    VAULT_KEY_ENV,
    AppPaths,
    resolve_paths,
)
from .errors import AppError

KEYRING_ACCOUNT = "vault-key"
MIN_ENV_KEY_LENGTH = 16
_ENV_KEY_SALT = b"cityu-tronclass-mcp-env-key-v1"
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
    """Best-effort bounded advisory cross-process lock (Windows msvcrt / POSIX flock)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.is_symlink():
        raise AppError("vault_locked", "拒絕使用符號連結作為本地鎖定檔。")
    flags = os.O_CREAT | os.O_RDWR
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow:
        flags |= nofollow
    try:
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError as exc:
        if getattr(exc, "errno", None) in {errno.ELOOP, errno.EISDIR}:
            raise AppError("vault_locked", "本地鎖定檔不是安全的一般檔案。") from exc
        raise
    locked = False
    deadline = time.monotonic() + max(0.01, float(timeout))
    try:
        if sys.platform == "win32":
            import msvcrt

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
            if os.lseek(fd, 0, os.SEEK_END) == 0:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b"\0")
                os.fsync(fd)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise AppError("vault_locked", "無法取得本地會話鎖定，請稍後再試。") from exc
                    time.sleep(0.02)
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
    account_key: str = ""
    base_url: str = BASE_URL
    urp_warning: str = ""
    login_lineage_id: str = ""


def new_login_lineage_id() -> str:
    """Return an immutable lineage identifier for a new login/import event."""
    return secrets.token_urlsafe(16)


def account_key_from_identifier(identifier: str) -> str:
    """Return an irreversible exact-account key (avoids masked-hint collisions)."""
    cleaned = str(identifier or "").strip().lower()
    if not cleaned:
        return ""
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def _derive_env_fernet_key(raw: str) -> bytes:
    cleaned_text = raw.strip()
    cleaned = cleaned_text.encode("utf-8")
    try:
        Fernet(cleaned)
        return cleaned
    except Exception:
        pass
    if len(cleaned_text) < MIN_ENV_KEY_LENGTH:
        raise AppError(
            "vault_key_invalid",
            f"環境變數金鑰長度不足（至少需要 {MIN_ENV_KEY_LENGTH} 個字元，或提供合法的 Fernet 金鑰）。",
            hint=f"請設定高熵的 {VAULT_KEY_ENV}，或使用 `Fernet.generate_key()` 產生金鑰。",
        )
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_ENV_KEY_SALT,
        iterations=120_000,
    )
    return base64.urlsafe_b64encode(kdf.derive(cleaned))


def _legacy_env_fernet_key(raw: str) -> bytes:
    """Legacy unsalted derivation kept only for decrypting existing env-key sessions."""
    return base64.urlsafe_b64encode(hashlib.sha256(raw.strip().encode("utf-8")).digest())


def _keyring_account_for(data_dir: Path) -> str:
    digest = hashlib.sha256(str(data_dir.resolve()).encode("utf-8")).hexdigest()[:16]
    return f"{KEYRING_ACCOUNT}-{digest}"


def _file_stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


SAFE_KEYRING_MODULE_PREFIXES = (
    "keyring.backends.macos",
    "keyring.backends.windows",
    "keyring.backends.secretservice",
    "keyring.backends.kwallet",
    "keyring.backends.libsecret",
)
UNSAFE_KEYRING_CLASS_MARKERS = ("plaintext", "encryptedkeyring", "filekeyring", "fail", "null")


def _unwrap_safe_keyring_backend(backend: Any, *, depth: int = 0) -> Any | None:
    if backend is None or depth > 4:
        return None
    module = type(backend).__module__.lower()
    class_name = type(backend).__name__.lower()
    if module == "keyring.backends.chainer" or class_name == "chainerbackend":
        try:
            sub_backends = list(getattr(backend, "backends", ()) or ())
        except Exception:
            return None
        for sub in sub_backends:
            allowed = _unwrap_safe_keyring_backend(sub, depth=depth + 1)
            if allowed is not None:
                return allowed
        return None
    if any(marker in class_name for marker in UNSAFE_KEYRING_CLASS_MARKERS):
        return None
    if any(
        module == prefix or module.startswith(f"{prefix}.")
        for prefix in SAFE_KEYRING_MODULE_PREFIXES
    ):
        return backend
    return None


def _resolve_safe_keyring_backend() -> Any | None:
    """Return the concrete allowlisted native backend, never the mutable chain wrapper."""
    try:
        backend = keyring.get_keyring()
    except Exception:
        return None
    return _unwrap_safe_keyring_backend(backend)


def _is_allowed_keyring_backend(backend: Any, *, depth: int = 0) -> bool:
    return _unwrap_safe_keyring_backend(backend, depth=depth) is not None


def _keyring_backend_is_safe() -> bool:
    """Allow only native OS keyring backends (unwrapping ChainerBackend safely)."""
    return _resolve_safe_keyring_backend() is not None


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
        self._keyring_account = _keyring_account_for(self.paths.data_dir)
        self._used_keyring_account: str | None = None
        self._cached_key: tuple[str, bytes] | None = None
        self._cached_key_stamp: tuple[Any, ...] | None = None
        self._cached_record: tuple[tuple[int, int, int], SessionRecord] | None = None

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
        payload = self._read_meta_payload()
        backend = str(payload.get("key_backend") or "")
        return backend if backend in {"keyring", "fallback_file"} else ""

    def _read_meta_payload(self) -> dict[str, Any]:
        if os.environ.get(VAULT_KEY_ENV, "").strip():
            return {"key_backend": "env_key"}
        if not self._meta_file.exists():
            return {}
        try:
            payload = json.loads(self._meta_file.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else {}
        except Exception:
            return {}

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

    def _validate_regular_file(self, path: Path, *, allow_missing: bool = True) -> None:
        try:
            st = path.lstat()
        except FileNotFoundError:
            if allow_missing:
                return
            raise AppError("vault_key_missing", f"找不到必要檔案：{path.name}") from None
        except OSError as exc:
            raise AppError("vault_permissions_failed", f"無法檢查檔案：{path.name}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise AppError(
                "vault_permissions_failed",
                f"拒絕透過符號連結存取：{path.name}",
                hint="請移除該符號連結並改用一般檔案。",
            )
        if not stat.S_ISREG(st.st_mode):
            raise AppError("vault_permissions_failed", f"檔案類型不安全：{path.name}")
        if sys.platform != "win32":
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                raise AppError("vault_permissions_failed", f"檔案擁有者不符：{path.name}")
            if st.st_nlink > 1:
                raise AppError(
                    "vault_permissions_failed",
                    f"拒絕使用具有多個硬連結的檔案：{path.name}",
                )

    def _atomic_write_bytes(self, target: Path, data: bytes) -> None:
        self._ensure_secure_data_dir()
        self._validate_regular_file(target, allow_missing=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".vault_", suffix=".tmp", dir=str(self.paths.data_dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            if not self._restrict_path_permissions(tmp_path):
                raise AppError("vault_permissions_failed", "無法限制本地會話暫存檔的存取權限。")
            self._validate_regular_file(target, allow_missing=True)
            os.replace(tmp_path, target)
            if not self._restrict_path_permissions(target):
                raise AppError("vault_permissions_failed", "無法限制本地會話檔案的存取權限。")
        except Exception:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise

    def _write_key_backend(self, backend: str, *, keyring_account: str = "") -> None:
        data: dict[str, Any] = {"key_backend": backend}
        if backend == "keyring":
            data["keyring_account"] = keyring_account or self._keyring_account
        payload = (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")
        self._atomic_write_bytes(self._meta_file, payload)

    def _key_cache_stamp(self, backend: str) -> tuple[Any, ...]:
        parts: list[Any] = [backend, _file_stamp(self._meta_file)]
        if backend == "fallback_file":
            parts.append(_file_stamp(self.paths.fallback_key_file))
        elif backend == "env_key":
            parts.append(hashlib.sha256(os.environ.get(VAULT_KEY_ENV, "").encode("utf-8")).hexdigest())
        return tuple(parts)

    def _allow_legacy_keyring_account(self) -> bool:
        if os.environ.get("CITYU_TRONCLASS_MCP_HOME", "").strip():
            return False
        try:
            from platformdirs import user_data_dir

            default_dir = Path(user_data_dir(APP_NAME, appauthor=False)).resolve()
            return self.paths.data_dir.resolve() == default_dir
        except Exception:
            return False

    def _read_keyring_key(self) -> bytes | None:
        backend = _resolve_safe_keyring_backend()
        if backend is None:
            raise AppError(
                "vault_keyring_unavailable",
                "偵測到非原生的 keyring 後端（可能以明文檔案保存金鑰），已拒絕使用。",
                hint="請改用系統內建憑證庫，或設定 CITYU_TRONCLASS_MCP_DISABLE_KEYRING=1 後使用受限權限的備用金鑰。",
            )
        candidate_accounts: tuple[str, ...] = (
            (self._keyring_account, KEYRING_ACCOUNT)
            if self._allow_legacy_keyring_account()
            else (self._keyring_account,)
        )
        for account in candidate_accounts:
            existing = backend.get_password(APP_NAME, account)
            if existing:
                self._used_keyring_account = account
                return existing.encode("utf-8")
        return None

    def _load_or_create_key(self) -> bytes:
        env_raw = os.environ.get(VAULT_KEY_ENV, "").strip()
        if env_raw:
            derived = _derive_env_fernet_key(env_raw)
            self._cached_key = ("env_key", derived)
            self._cached_key_stamp = self._key_cache_stamp("env_key")
            return derived

        pinned = self._read_key_backend()
        stamp = self._key_cache_stamp(pinned)
        if (
            self._cached_key is not None
            and self._cached_key[0] == pinned
            and self._cached_key_stamp == stamp
            and pinned in {"keyring", "fallback_file"}
        ):
            return self._cached_key[1]

        if pinned == "keyring":
            if self._keyring_disabled():
                raise AppError(
                    "vault_keyring_unavailable",
                    "此會話由系統憑證庫（keyring）保護，但目前環境停用了 keyring。",
                    hint="請啟用系統憑證庫，或執行 `cityu-tronclass-mcp logout` 清除後重新登入。",
                )
            try:
                key_bytes = self._read_keyring_key()
                if key_bytes:
                    self._cached_key = ("keyring", key_bytes)
                    self._cached_key_stamp = stamp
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
            self._validate_regular_file(key_file, allow_missing=True)
            if key_file.exists():
                raw = key_file.read_bytes().strip()
                if raw:
                    self._cached_key = ("fallback_file", raw)
                    self._cached_key_stamp = stamp
                    return raw
            raise AppError(
                "vault_key_missing",
                "找不到本地加密金鑰檔案。",
                hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
            )

        if not self._keyring_disabled():
            try:
                key_bytes = self._read_keyring_key()
                if key_bytes:
                    self._write_key_backend(
                        "keyring",
                        keyring_account=self._used_keyring_account or self._keyring_account,
                    )
                    self._cached_key = ("keyring", key_bytes)
                    self._cached_key_stamp = self._key_cache_stamp("keyring")
                    return key_bytes
                backend = _resolve_safe_keyring_backend()
                if backend is None:
                    raise AppError("vault_keyring_unavailable", "No safe keyring backend.")
                generated = Fernet.generate_key().decode("utf-8")
                backend.set_password(APP_NAME, self._keyring_account, generated)
                verified = backend.get_password(APP_NAME, self._keyring_account)
                if verified:
                    self._write_key_backend("keyring", keyring_account=self._keyring_account)
                    key_bytes = verified.encode("utf-8")
                    self._cached_key = ("keyring", key_bytes)
                    self._cached_key_stamp = self._key_cache_stamp("keyring")
                    return key_bytes
            except Exception:
                pass

        key_file = self.paths.fallback_key_file
        self._validate_regular_file(key_file, allow_missing=True)
        if key_file.exists():
            raw = key_file.read_bytes().strip()
            if raw:
                self._write_key_backend("fallback_file")
                self._cached_key = ("fallback_file", raw)
                self._cached_key_stamp = self._key_cache_stamp("fallback_file")
                return raw

        generated_bytes = Fernet.generate_key()
        self._atomic_write_bytes(key_file, generated_bytes)
        self._write_key_backend("fallback_file")
        self._cached_key = ("fallback_file", generated_bytes)
        self._cached_key_stamp = self._key_cache_stamp("fallback_file")
        return generated_bytes

    def _get_existing_key(self, *, force_refresh: bool = False) -> bytes | None:
        if force_refresh:
            self._cached_key = None
            self._cached_key_stamp = None
        env_raw = os.environ.get(VAULT_KEY_ENV, "").strip()
        if env_raw:
            derived = _derive_env_fernet_key(env_raw)
            self._cached_key = ("env_key", derived)
            self._cached_key_stamp = self._key_cache_stamp("env_key")
            return derived

        pinned = self._read_key_backend()
        stamp = self._key_cache_stamp(pinned)
        if (
            self._cached_key is not None
            and self._cached_key[0] == pinned
            and self._cached_key_stamp == stamp
            and pinned in {"keyring", "fallback_file"}
        ):
            return self._cached_key[1]

        if pinned == "keyring" or (not pinned and not self._keyring_disabled()):
            if self._keyring_disabled() and pinned == "keyring":
                raise AppError(
                    "vault_keyring_unavailable",
                    "此會話由系統憑證庫（keyring）保護，但目前環境停用了 keyring。",
                    hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
                )
            try:
                key_bytes = self._read_keyring_key()
                if key_bytes:
                    self._cached_key = ("keyring", key_bytes)
                    self._cached_key_stamp = stamp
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
        self._validate_regular_file(key_file, allow_missing=True)
        if key_file.exists():
            raw = key_file.read_bytes().strip()
            if raw:
                self._cached_key = ("fallback_file", raw)
                self._cached_key_stamp = self._key_cache_stamp("fallback_file")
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
            self._cached_record = ((st.st_ino, st.st_mtime_ns, st.st_size), record)

    def load(self) -> SessionRecord | None:
        with self._locked():
            session_file = self.paths.session_file
            if not session_file.exists():
                self._cached_record = None
                return None
            self._validate_regular_file(session_file, allow_missing=False)
            st = session_file.stat()
            stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
            if self._cached_record is not None and self._cached_record[0] == stamp:
                return self._cached_record[1]
            encrypted = session_file.read_bytes()
            candidate_keys: list[bytes] = []
            for force_refresh in (False, True):
                key = self._get_existing_key(force_refresh=force_refresh)
                if key and key not in candidate_keys:
                    candidate_keys.append(key)
            env_raw = os.environ.get(VAULT_KEY_ENV, "").strip()
            if env_raw:
                try:
                    Fernet(env_raw.encode("utf-8"))
                except Exception:
                    legacy = _legacy_env_fernet_key(env_raw)
                    if legacy not in candidate_keys:
                        candidate_keys.append(legacy)
            if not candidate_keys:
                raise AppError(
                    "vault_key_missing",
                    "找到本地會話檔案，但無法讀取加密金鑰。",
                    hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
                )
            for key in candidate_keys:
                try:
                    decrypted = Fernet(key).decrypt(encrypted)
                    record = SessionRecord.model_validate_json(decrypted.decode("utf-8"))
                    self._cached_record = (stamp, record)
                    return record
                except InvalidToken:
                    continue
            raise AppError(
                "vault_corrupted",
                "本地加密會話已損壞或金鑰不匹配。",
                hint="請執行 `cityu-tronclass-mcp logout` 清除會話後重新登入。",
            )

    def merge_and_save(self, merger: Callable[[SessionRecord | None], SessionRecord]) -> SessionRecord:
        """Atomically load any existing record (ignoring corruption), transform, and save under lock."""
        with self._locked():
            try:
                existing = self.load()
            except Exception:
                existing = None
            merged = merger(existing)
            self.save(merged)
            return merged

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
            self._cached_key_stamp = None
            self._cached_record = None
            removed = False
            for path in (self.paths.session_file, self.paths.fallback_key_file, self._meta_file):
                if path.is_symlink():
                    path.unlink()
                    removed = True
                    continue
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
            agent_downloads = self.paths.cache_dir / "agent_downloads"
            if clear_cache and agent_downloads.exists():
                shutil.rmtree(agent_downloads, ignore_errors=True)
                removed = True
            if not self._keyring_disabled():
                backend = _resolve_safe_keyring_backend()
                if backend is not None:
                    allow_legacy = self._allow_legacy_keyring_account()
                    accounts = {self._keyring_account}
                    if allow_legacy:
                        accounts.add(KEYRING_ACCOUNT)
                    if self._used_keyring_account and self._used_keyring_account in accounts:
                        accounts.add(self._used_keyring_account)
                    for account in accounts:
                        with contextlib.suppress(Exception):
                            if backend.get_password(APP_NAME, account) is not None:
                                backend.delete_password(APP_NAME, account)
                                removed = True
                self._used_keyring_account = None
            return removed

    def status(self, *, include_local_path: bool = False) -> dict[str, Any]:
        from .http_client import get_circuit_breaker_status

        backend = self._read_key_backend() or None
        base: dict[str, Any] = {
            "logged_in": False,
            "tronclass_session": False,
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
        tronclass_ready = any(
            c.domain.lstrip(".").lower() == TRONCLASS_HOST and (c.expires is None or c.expires > now)
            for c in record.cookies
            if c.name and c.value
        )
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
        if tronclass_ready and not urp_ready and not urp_warning:
            urp_warning = "目前會話僅含 TronClass Cookie（缺少 urp.cityu.edu.mo 會話），URP 課表/成績工具需要透過 `login-browser` 或 `import-session` 登入。"
        return {
            **base,
            "logged_in": tronclass_ready,
            "tronclass_session": tronclass_ready,
            "auth_method": record.auth_method,
            "account_hint": record.account_hint,
            "saved_at": record.saved_at,
            "cookie_count": len(record.cookies),
            "urp_session": urp_ready,
            "urp_warning": urp_warning,
            "library_session": library_ready,
        }


def _valid_session_cookies(cookies: list[StoredCookie]) -> list[StoredCookie]:
    now = time.time()
    valid: list[StoredCookie] = []
    for cookie in cookies:
        name = str(cookie.name or "").strip()
        value = str(cookie.value or "")
        domain = (cookie.domain or "").lstrip(".").lower()
        if not name or not value or domain not in ALLOWED_SESSION_COOKIE_HOSTS:
            continue
        if cookie.expires is not None and cookie.expires <= now:
            continue
        valid.append(cookie.model_copy(update={"name": name, "domain": domain}))
    return valid


def export_portable_session(vault: SessionVault, passphrase: str) -> str:
    """Export the encrypted vault session into a passphrase-protected portable bundle."""
    if len(passphrase.strip()) < 8:
        raise AppError("weak_passphrase", "匯出會話口令長度至少需要 8 個字元。")
    record = vault.load()
    if record is None or not record.cookies:
        raise AppError("not_authenticated", "目前沒有可匯出的本地登入會話。")
    valid_cookies = _valid_session_cookies(record.cookies)
    if not valid_cookies:
        raise AppError("not_authenticated", "目前沒有未過期的有效登入會話可匯出。")
    record = record.model_copy(update={"cookies": valid_cookies})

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
    valid_cookies = _valid_session_cookies(record.cookies)
    if not valid_cookies:
        raise AppError(
            "invalid_session_bundle",
            "會話套件不包含有效且未過期的 Cookie。",
        )
    return record.model_copy(
        update={
            "cookies": valid_cookies,
            "login_lineage_id": new_login_lineage_id(),
        }
    )
