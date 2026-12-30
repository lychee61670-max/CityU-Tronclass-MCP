"""Encrypted local session storage using Fernet and OS keyring."""

from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import hmac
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
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from http.cookiejar import Cookie
from pathlib import Path
from typing import Any

import keyring
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from pydantic import BaseModel, Field, ValidationError, field_validator

from .config import (
    _ACL_APPLIED_DIRS,
    _ACL_LOCK,
    ALLOWED_SESSION_COOKIE_HOSTS,
    APP_NAME,
    BASE_URL,
    PRIMO_HOST,
    TRONCLASS_HOST,
    URP_HOST,
    VAULT_KEY_ENV,
    AppPaths,
    _apply_owner_only_permissions,
    resolve_paths,
)
from .errors import AppError

KEYRING_ACCOUNT = "vault-key"
MIN_ENV_KEY_LENGTH = 16
_ENV_KEY_SALT = b"cityu-tronclass-mcp-env-key-v1"
PORTABLE_BUNDLE_HEADER = "CITYU-MCP-SESSION-V1"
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
    # A zero timeout is a single non-blocking attempt for opportunistic cleanup.
    deadline = time.monotonic() + max(0.0, float(timeout))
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
    tronclass_lineage_id: str = ""

    @field_validator("cookies")
    @classmethod
    def _drop_retired_cookies(cls, cookies: list[StoredCookie]) -> list[StoredCookie]:
        return [c for c in cookies if c.domain.strip().lstrip(".").lower() != PRIMO_HOST]


def session_identity_digest(record: SessionRecord | None, *domains: str) -> str:
    """Stable confirmation binding for the login that owns the request cookies."""
    if record is None:
        return "anonymous"
    normalized_domains = sorted({d.lower() for d in domains if d})
    lineage = record.tronclass_lineage_id.strip() or record.login_lineage_id.strip()
    if lineage:
        return f"lineage:{lineage}"
    account_key = record.account_key
    raw = json.dumps(
        {
            "account_hint": record.account_hint,
            "account_key": (account_key or "").strip(),
            "auth_method": record.auth_method,
            "saved_at": record.saved_at,
            "base_url": record.base_url,
            "domains": normalized_domains,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return "legacy:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _change_account(record: SessionRecord) -> bytes:
    """Only an exact account key permits continuity through a fresh login."""
    login = session_identity_digest(record, TRONCLASS_HOST, URP_HOST)
    if record.account_key.strip():
        identity = "account:" + record.account_key.strip()
    elif login.startswith("lineage:"):
        identity = login
    else:
        # Never link two legacy sessions using a masked account hint.
        identity = "legacy:" + hashlib.sha256(record.model_dump_json().encode()).hexdigest()
    return json.dumps([record.base_url, identity]).encode()


@dataclass(frozen=True)
class ChangeSession:
    """Opaque local bindings. These must never be returned through MCP."""

    owner: str
    cipher: Fernet
    fingerprint: Callable[[bytes], str]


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
        st = path.lstat()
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


def _collect_safe_keyring_backends(backend: Any, *, depth: int = 0) -> list[Any]:
    if backend is None or depth > 4:
        return []
    module = type(backend).__module__.lower()
    class_name = type(backend).__name__.lower()
    if module == "keyring.backends.chainer" or class_name == "chainerbackend":
        try:
            sub_backends = list(getattr(backend, "backends", ()) or ())
        except Exception:
            return []
        allowed: list[Any] = []
        seen: set[int] = set()
        for sub in sub_backends:
            for item in _collect_safe_keyring_backends(sub, depth=depth + 1):
                marker = id(item)
                if marker not in seen:
                    seen.add(marker)
                    allowed.append(item)
        return allowed
    if any(marker in class_name for marker in UNSAFE_KEYRING_CLASS_MARKERS):
        return []
    if any(
        module == prefix or module.startswith(f"{prefix}.")
        for prefix in SAFE_KEYRING_MODULE_PREFIXES
    ):
        return [backend]
    return []


def _unwrap_safe_keyring_backend(backend: Any, *, depth: int = 0) -> Any | None:
    allowed = _collect_safe_keyring_backends(backend, depth=depth)
    return allowed[0] if allowed else None


def _resolve_safe_keyring_backends() -> list[Any]:
    """Return every allowlisted native backend, never the mutable chain wrapper itself."""
    try:
        backend = keyring.get_keyring()
    except Exception:
        return []
    return _collect_safe_keyring_backends(backend)


def _resolve_safe_keyring_backend() -> Any | None:
    """Return the first concrete allowlisted native backend."""
    allowed = _resolve_safe_keyring_backends()
    return allowed[0] if allowed else None


def _is_allowed_keyring_backend(backend: Any, *, depth: int = 0) -> bool:
    return _unwrap_safe_keyring_backend(backend, depth=depth) is not None


def _keyring_backend_is_safe() -> bool:
    """Allow only native OS keyring backends (unwrapping ChainerBackend safely)."""
    return bool(_resolve_safe_keyring_backends())


def _validate_fernet_key(key: bytes) -> bytes:
    failed = False
    try:
        Fernet(key)
    except Exception:
        failed = True
    if failed:
        raise AppError(
            "vault_corrupted",
            "本地加密金鑰格式無效或已損壞，已拒絕載入會話。",
            hint="請執行 `cityu-tronclass-mcp logout` 清除會話後重新登入。",
        )
    return key


def _parse_session_record(decrypted: bytes) -> SessionRecord:
    parse_failed = False
    record: SessionRecord | None = None
    try:
        record = SessionRecord.model_validate_json(decrypted.decode("utf-8"))
    except (UnicodeDecodeError, ValidationError, ValueError):
        parse_failed = True
    if parse_failed or record is None:
        raise AppError(
            "vault_corrupted",
            "本地加密會話內容格式無效或已損壞。",
            hint="請執行 `cityu-tronclass-mcp logout` 清除會話後重新登入。",
        )
    return record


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
        # Keep online observations local to this client, never in the portable vault.
        self._session_checks: dict[tuple[str, str, str], bool] = {}
        self._cached_key: tuple[str, bytes] | None = None
        self._cached_key_stamp: tuple[Any, ...] | None = None
        self._cached_record: tuple[tuple[int, int, int], tuple[Any, ...], SessionRecord] | None = None

    @property
    def _meta_file(self) -> Path:
        return self.paths.data_dir / "vault.meta.json"

    @property
    def changes_file(self) -> Path:
        return self.paths.data_dir / "changes.enc"

    @contextlib.contextmanager
    def change_session(self, host: str = "") -> Iterator[ChangeSession]:
        """Bind one local transaction to an account, login and vault key.

        Do not hold this lock during an upstream fetch. Compare the opaque
        transaction owner again before returning data or storing a snapshot.
        """
        with self._locked():
            record = self.load()
            if record is None or self._cached_key is None:
                raise AppError("not_authenticated", "請先在本機登入校園系統。")
            if host and self._session_state(record, host, record.cookies) in {
                "missing",
                "invalid",
                "expired",
            }:
                raise AppError("not_authenticated", "此資料來源的登入狀態已失效，請重新登入後查詢。")
            # Keep the session encryption key and change-baseline key distinct.
            key = self._cached_key[1]
            context = _change_account(record) + b"\0" + self.logout_epoch().encode()
            login = session_identity_digest(record, TRONCLASS_HOST, URP_HOST).encode()
            secret = hmac.digest(key, b"cityu-changes-v1\0" + context, "sha256")
            owner = hmac.digest(key, b"cityu-owner-v1\0" + context + b"\0" + login, "sha256")
            field_key = hmac.digest(key, b"cityu-change-fields-v1\0" + context, "sha256")
            yield ChangeSession(
                owner.hex(),
                Fernet(base64.urlsafe_b64encode(secret)),
                lambda raw: hmac.digest(field_key, raw, "sha256").hex(),
            )

    def _changes_need_reset(self, record: SessionRecord, fernet: Fernet) -> bool:
        """Compare against the on-disk session before replacing it, under lock."""
        if not self.changes_file.exists():
            return False
        self._validate_regular_file(self.changes_file)
        self._validate_regular_file(self.paths.session_file)
        try:
            previous = _parse_session_record(fernet.decrypt(self.paths.session_file.read_bytes()))
        except (FileNotFoundError, InvalidToken, AppError):
            return True
        return _change_account(record) != _change_account(previous)

    def _keyring_disabled(self) -> bool:
        return os.environ.get("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }

    def _read_key_backend(self) -> str:
        payload = self._read_meta_payload()
        if os.environ.get(VAULT_KEY_ENV, "").strip():
            return "env_key"
        if not payload:
            return ""
        backend = payload.get("key_backend")
        return backend if isinstance(backend, str) else ""

    def _read_meta_payload(self) -> dict[str, Any]:
        meta_file = self._meta_file
        self._validate_regular_file(meta_file, allow_missing=True)
        try:
            meta_file.lstat()
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise AppError(
                "vault_corrupted",
                "本地金鑰中繼資料無法讀取。",
                hint="請檢查本地會話目錄權限，或執行 `cityu-tronclass-mcp logout` 清除後重新登入。",
            ) from exc
        try:
            raw = meta_file.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeDecodeError) as exc:
            raise AppError(
                "vault_corrupted",
                "本地金鑰中繼資料無法讀取或已損壞。",
                hint="請執行 `cityu-tronclass-mcp logout` 清除會話後重新登入。",
            ) from exc
        try:
            payload = json.loads(raw)
        except ValueError:
            raise AppError(
                "vault_corrupted",
                "本地金鑰中繼資料已損壞（非合法 JSON）。",
                hint="請執行 `cityu-tronclass-mcp logout` 清除會話後重新登入。",
            ) from None
        if not isinstance(payload, dict):
            raise AppError(
                "vault_corrupted",
                "本地金鑰中繼資料格式不正確。",
                hint="請執行 `cityu-tronclass-mcp logout` 清除會話後重新登入。",
            )
        backend = payload.get("key_backend")
        if not isinstance(backend, str) or backend not in {"keyring", "fallback_file"}:
            raise AppError(
                "vault_corrupted",
                "本地金鑰中繼資料的 key_backend 無效，已拒絕降級至備用金鑰。",
                hint="請執行 `cityu-tronclass-mcp logout` 清除會話後重新登入。",
            )
        return payload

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

    def _keyring_cache_state(self) -> tuple[str, tuple[str, ...]]:
        """Return a live fingerprint of keyring availability and stored key material."""
        if self._keyring_disabled():
            return ("disabled", ())
        try:
            keys = self._iter_safe_keyring_keys()
        except Exception:
            return ("unavailable", ())
        return ("keys", tuple(hashlib.sha256(key).hexdigest() for key in keys))

    def _key_cache_stamp(
        self,
        backend: str,
        *,
        keyring_state: tuple[str, tuple[str, ...]] | None = None,
    ) -> tuple[Any, ...]:
        parts: list[Any] = [backend, _file_stamp(self._meta_file)]
        if backend in {"fallback_file", ""}:
            parts.append(_file_stamp(self.paths.fallback_key_file))
        elif backend == "env_key":
            parts.append(hashlib.sha256(os.environ.get(VAULT_KEY_ENV, "").encode("utf-8")).hexdigest())
        elif backend == "keyring":
            # Keyring keys can be rotated or disabled outside this process, so
            # never reuse an in-memory key based on metadata file stamps alone.
            state = keyring_state if keyring_state is not None else self._keyring_cache_state()
            parts.append(self._keyring_disabled())
            parts.append(state)
        return tuple(parts)

    def _record_cache_stamp(self) -> tuple[Any, ...]:
        backend = self._read_key_backend()
        keyring_state = self._keyring_cache_state() if backend in {"keyring", ""} else None
        base = self._key_cache_stamp(backend, keyring_state=keyring_state)
        keyring_fp: Any = None
        fallback_fp: Any = None
        if backend == "keyring":
            keyring_fp = keyring_state
        elif backend in {"fallback_file", ""}:
            key_file = self.paths.fallback_key_file
            try:
                self._validate_regular_file(key_file, allow_missing=True)
                if key_file.exists():
                    fallback_fp = hashlib.sha256(key_file.read_bytes()).hexdigest()
            except Exception:
                fallback_fp = "invalid"
        if backend == "":
            keyring_fp = keyring_state
        return (backend, base, keyring_fp, fallback_fp)

    def _allow_legacy_keyring_account(self) -> bool:
        if os.environ.get("CITYU_TRONCLASS_MCP_HOME", "").strip():
            return False
        try:
            from platformdirs import user_data_dir

            default_dir = Path(user_data_dir(APP_NAME, appauthor=False)).resolve()
            return self.paths.data_dir.resolve() == default_dir
        except Exception:
            return False

    def _iter_safe_keyring_keys(self) -> list[bytes]:
        backends = _resolve_safe_keyring_backends()
        if not backends:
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
        saw_success = False
        last_error: Exception | None = None
        keys: list[bytes] = []
        for backend in backends:
            for account in candidate_accounts:
                try:
                    existing = backend.get_password(APP_NAME, account)
                except Exception as exc:
                    last_error = exc
                    continue
                saw_success = True
                if existing:
                    self._used_keyring_account = account
                    raw = (
                        existing
                        if isinstance(existing, bytes)
                        else str(existing).strip().encode("utf-8")
                    )
                    if raw and raw not in keys:
                        keys.append(raw)
        if not saw_success and last_error is not None:
            raise last_error
        return keys

    def _read_keyring_key(self) -> bytes | None:
        for key in self._iter_safe_keyring_keys():
            try:
                return _validate_fernet_key(key)
            except AppError:
                continue
        return None

    def _load_or_create_key(self) -> bytes:
        env_raw = os.environ.get(VAULT_KEY_ENV, "").strip()
        if env_raw:
            # Validate any pinned metadata file even when an environment key is
            # supplied, so corruption is never silently ignored on save.
            self._read_key_backend()
            derived = _validate_fernet_key(_derive_env_fernet_key(env_raw))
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
            return _validate_fernet_key(self._cached_key[1])

        if pinned == "keyring":
            if self._keyring_disabled():
                raise AppError(
                    "vault_keyring_unavailable",
                    "此會話由系統憑證庫（keyring）保護，但目前環境停用了 keyring。",
                    hint="請啟用系統憑證庫，或執行 `cityu-tronclass-mcp logout` 清除後重新登入。",
                )
            try:
                raw_keys = self._iter_safe_keyring_keys()
            except AppError:
                raise
            except Exception as exc:
                raise AppError(
                    "vault_keyring_unavailable",
                    "無法讀取系統憑證庫中的加密金鑰，已拒絕切換備用金鑰以避免覆蓋。",
                    hint="請確認系統憑證庫可用，或執行 `cityu-tronclass-mcp logout` 後重新登入。",
                ) from exc
            if not raw_keys:
                raise AppError(
                    "vault_keyring_unavailable",
                    "系統憑證庫找不到對應的加密金鑰。",
                    hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
                )
            for raw_key in raw_keys:
                try:
                    key_bytes = _validate_fernet_key(raw_key)
                except AppError:
                    continue
                self._cached_key = ("keyring", key_bytes)
                self._cached_key_stamp = stamp
                return key_bytes
            raise AppError(
                "vault_corrupted",
                "系統憑證庫中的加密金鑰格式無效。",
                hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
            )

        if pinned == "fallback_file":
            key_file = self.paths.fallback_key_file
            self._validate_regular_file(key_file, allow_missing=True)
            if key_file.exists():
                raw = key_file.read_bytes().strip()
                if raw:
                    raw = _validate_fernet_key(raw)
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
            except AppError as exc:
                if exc.code == "vault_corrupted":
                    raise
                key_bytes = None
            except Exception:
                key_bytes = None
            if key_bytes:
                key_bytes = _validate_fernet_key(key_bytes)
                self._write_key_backend(
                    "keyring",
                    keyring_account=self._used_keyring_account or self._keyring_account,
                )
                self._cached_key = ("keyring", key_bytes)
                self._cached_key_stamp = self._key_cache_stamp("keyring")
                return key_bytes
            for backend in _resolve_safe_keyring_backends():
                generated = Fernet.generate_key().decode("utf-8")
                try:
                    backend.set_password(APP_NAME, self._keyring_account, generated)
                    verified = backend.get_password(APP_NAME, self._keyring_account)
                except Exception:
                    continue
                verified_bytes = (
                    verified
                    if isinstance(verified, bytes)
                    else str(verified).strip().encode("utf-8")
                    if verified
                    else b""
                )
                if verified_bytes != generated.encode("utf-8"):
                    with contextlib.suppress(Exception):
                        backend.delete_password(APP_NAME, self._keyring_account)
                    continue
                try:
                    key_bytes = _validate_fernet_key(verified_bytes)
                except AppError:
                    with contextlib.suppress(Exception):
                        backend.delete_password(APP_NAME, self._keyring_account)
                    continue
                self._write_key_backend("keyring", keyring_account=self._keyring_account)
                self._cached_key = ("keyring", key_bytes)
                self._cached_key_stamp = self._key_cache_stamp("keyring")
                return key_bytes

        key_file = self.paths.fallback_key_file
        self._validate_regular_file(key_file, allow_missing=True)
        if key_file.exists():
            raw = key_file.read_bytes().strip()
            if raw:
                raw = _validate_fernet_key(raw)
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
            derived = _validate_fernet_key(_derive_env_fernet_key(env_raw))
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
            return _validate_fernet_key(self._cached_key[1])

        if pinned == "keyring":
            if self._keyring_disabled():
                raise AppError(
                    "vault_keyring_unavailable",
                    "此會話由系統憑證庫（keyring）保護，但目前環境停用了 keyring。",
                    hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
                )
            try:
                key_bytes = self._read_keyring_key()
            except AppError:
                raise
            except Exception as exc:
                raise AppError(
                    "vault_keyring_unavailable",
                    "無法存取系統憑證庫中的加密金鑰。",
                    hint="請確認系統憑證庫狀態，或執行 `cityu-tronclass-mcp logout` 後重新登入。",
                ) from exc
            if key_bytes:
                key_bytes = _validate_fernet_key(key_bytes)
                self._cached_key = ("keyring", key_bytes)
                self._cached_key_stamp = stamp
                return key_bytes
            return None

        if not pinned and not self._keyring_disabled():
            try:
                key_bytes = self._read_keyring_key()
            except AppError as exc:
                if exc.code == "vault_corrupted":
                    raise
                key_bytes = None
            except Exception:
                key_bytes = None
            if key_bytes:
                key_bytes = _validate_fernet_key(key_bytes)
                self._cached_key = ("keyring", key_bytes)
                self._cached_key_stamp = stamp
                return key_bytes

        key_file = self.paths.fallback_key_file
        self._validate_regular_file(key_file, allow_missing=True)
        if key_file.exists():
            raw = key_file.read_bytes().strip()
            if raw:
                raw = _validate_fernet_key(raw)
                self._cached_key = ("fallback_file", raw)
                self._cached_key_stamp = self._key_cache_stamp("fallback_file")
                return raw
        return None

    @staticmethod
    def _restrict_path_permissions(path: Path) -> bool:
        return _apply_owner_only_permissions(
            path,
            applied_dirs=_ACL_APPLIED_DIRS,
            lock=_ACL_LOCK,
            subprocess_module=subprocess,
        )

    def save(self, record: SessionRecord) -> None:
        with self._locked():
            # Never keep a cached record paired with a different key if a
            # rotation or write fails partway through.
            self._cached_record = None
            key = self._load_or_create_key()
            fernet = Fernet(_validate_fernet_key(key))
            encrypted = fernet.encrypt(record.model_dump_json().encode("utf-8"))
            reset_changes = self._changes_need_reset(record, fernet)
            self._atomic_write_bytes(self.paths.session_file, encrypted)
            if reset_changes:
                self.changes_file.unlink(missing_ok=True)
            st = self.paths.session_file.stat()
            session_stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
            try:
                record_key_stamp = self._record_cache_stamp()
            except Exception:
                self._cached_record = None
            else:
                self._cached_record = (session_stamp, record_key_stamp, record)

    def load(self) -> SessionRecord | None:
        with self._locked():
            session_file = self.paths.session_file
            if not session_file.exists():
                self._cached_record = None
                return None
            self._validate_regular_file(session_file, allow_missing=False)
            st = session_file.stat()
            stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
            key_stamp = self._record_cache_stamp()
            if (
                self._cached_record is not None
                and self._cached_record[0] == stamp
                and self._cached_record[1] == key_stamp
            ):
                return self._cached_record[2]
            self._cached_record = None
            encrypted = session_file.read_bytes()
            candidate_keys: list[bytes] = []
            keyring_candidates: set[bytes] = set()
            key_source = ""
            for force_refresh in (False, True):
                key = self._get_existing_key(force_refresh=force_refresh)
                if key and key not in candidate_keys:
                    candidate_keys.append(_validate_fernet_key(key))
            env_raw = os.environ.get(VAULT_KEY_ENV, "").strip()
            if env_raw:
                try:
                    Fernet(env_raw.encode("utf-8"))
                except Exception:
                    legacy = _legacy_env_fernet_key(env_raw)
                    if legacy not in candidate_keys:
                        candidate_keys.append(_validate_fernet_key(legacy))
            if not env_raw:
                key_source = self._read_key_backend()
                if not self._keyring_disabled() and key_source in {"keyring", ""}:
                    try:
                        extra_keys = self._iter_safe_keyring_keys()
                    except Exception:
                        extra_keys = []
                    for extra_key in extra_keys:
                        try:
                            validated_extra = _validate_fernet_key(extra_key)
                        except AppError:
                            continue
                        keyring_candidates.add(validated_extra)
                        if validated_extra not in candidate_keys:
                            candidate_keys.append(validated_extra)
            if not candidate_keys:
                raise AppError(
                    "vault_key_missing",
                    "找到本地會話檔案，但無法讀取加密金鑰。",
                    hint="請執行 `cityu-tronclass-mcp logout` 後重新登入。",
                )
            for key in candidate_keys:
                try:
                    fernet_key = _validate_fernet_key(key)
                except AppError:
                    continue
                try:
                    decrypted = Fernet(fernet_key).decrypt(encrypted)
                except InvalidToken:
                    continue
                record = _parse_session_record(decrypted)
                if env_raw:
                    cache_backend = "env_key"
                elif fernet_key in keyring_candidates or key_source == "keyring":
                    cache_backend = "keyring"
                else:
                    cache_backend = "fallback_file"
                self._cached_key = (cache_backend, fernet_key)
                self._cached_key_stamp = self._key_cache_stamp(cache_backend)
                self._cached_record = (stamp, key_stamp, record)
                return record
            raise AppError(
                "vault_corrupted",
                "本地加密會話已損壞或金鑰不匹配。",
                hint="請執行 `cityu-tronclass-mcp logout` 清除會話後重新登入。",
            )

    def merge_and_save(
        self,
        merger: Callable[[SessionRecord | None], SessionRecord],
        *,
        expected_logout_epoch: str | None = None,
    ) -> SessionRecord:
        """Atomically load an existing record, transform, and save under lock.

        Only a genuinely absent session file is treated as an empty vault. Vault
        key/permission/corruption errors must propagate so a broken session is
        never silently overwritten.
        """
        with self._locked():
            if (
                expected_logout_epoch is not None
                and self.logout_epoch() != expected_logout_epoch
            ):
                raise AppError(
                    "login_superseded",
                    "登出後已忽略先前的登入結果，請重新登入。",
                )
            try:
                session_stat = self.paths.session_file.lstat()
            except FileNotFoundError:
                existing = None
            except OSError as exc:
                raise AppError(
                    "vault_permissions_failed",
                    f"無法檢查檔案：{self.paths.session_file.name}",
                ) from exc
            else:
                if not stat.S_ISREG(session_stat.st_mode):
                    self._validate_regular_file(self.paths.session_file, allow_missing=False)
                existing = self.load()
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
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                _cross_process_lock(self.paths.data_dir / ".browser-profile.lock")
            )
            stack.enter_context(self._locked())
            self._cached_key = None
            self._cached_key_stamp = None
            self._cached_record = None
            removed = False
            # Change baselines are private state, even with logout --keep-cache.
            for path in (self.paths.session_file, self.paths.fallback_key_file, self._meta_file, self.changes_file):
                try:
                    path.lstat()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise AppError(
                        "vault_permissions_failed",
                        f"無法檢查檔案：{path.name}",
                    ) from exc
                try:
                    path.unlink()
                    removed = True
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise AppError(
                        "vault_permissions_failed",
                        f"無法刪除檔案：{path.name}",
                    ) from exc
            browser_profile_error: AppError | None = None
            browser_profile_dir = self.paths.data_dir / "browser-profile"
            try:
                profile_stat = browser_profile_dir.lstat()
            except FileNotFoundError:
                profile_stat = None
            except OSError:
                profile_stat = None
            if profile_stat is not None:
                if stat.S_ISLNK(profile_stat.st_mode) or not stat.S_ISDIR(profile_stat.st_mode):
                    try:
                        browser_profile_dir.unlink()
                        removed = True
                    except FileNotFoundError:
                        pass
                    except OSError:
                        browser_profile_error = AppError(
                            "browser_profile_in_use",
                            "瀏覽器登入配置無法清理。",
                            hint="請先關閉 CityU-Tronclass-MCP 的登入瀏覽器，再執行一次 `logout`。",
                        )
                else:
                    for _ in range(5):
                        with contextlib.suppress(OSError):
                            shutil.rmtree(browser_profile_dir, ignore_errors=True)
                        if not browser_profile_dir.exists() and not browser_profile_dir.is_symlink():
                            break
                        time.sleep(0.2)
                    if browser_profile_dir.exists() or browser_profile_dir.is_symlink():
                        browser_profile_error = AppError(
                            "browser_profile_in_use",
                            "瀏覽器登入配置仍被佔用，無法完成登出。",
                            hint="請先關閉 CityU-Tronclass-MCP 的登入瀏覽器，再執行一次 `logout`。",
                        )
                    else:
                        removed = True
            if clear_cache and self.paths.materials_cache_dir.exists():
                if self.paths.materials_cache_dir.is_symlink():
                    with contextlib.suppress(OSError):
                        self.paths.materials_cache_dir.unlink(missing_ok=True)
                else:
                    with contextlib.suppress(OSError):
                        shutil.rmtree(self.paths.materials_cache_dir, ignore_errors=True)
                removed = True
            agent_downloads = self.paths.cache_dir / "agent_downloads"
            if clear_cache and agent_downloads.exists():
                if agent_downloads.is_symlink():
                    with contextlib.suppress(OSError):
                        agent_downloads.unlink(missing_ok=True)
                else:
                    with contextlib.suppress(OSError):
                        shutil.rmtree(agent_downloads, ignore_errors=True)
                removed = True
            if not self._keyring_disabled():
                accounts = {self._keyring_account}
                if self._allow_legacy_keyring_account():
                    accounts.add(KEYRING_ACCOUNT)
                if self._used_keyring_account and self._used_keyring_account in accounts:
                    accounts.add(self._used_keyring_account)
                for backend in _resolve_safe_keyring_backends():
                    for account in accounts:
                        existing: Any = None
                        get_failed = False
                        try:
                            existing = backend.get_password(APP_NAME, account)
                        except Exception:
                            get_failed = True
                        if existing is not None:
                            try:
                                backend.delete_password(APP_NAME, account)
                                removed = True
                            except Exception:
                                pass
                        elif get_failed:
                            with contextlib.suppress(Exception):
                                backend.delete_password(APP_NAME, account)
            self._used_keyring_account = None
            try:
                current_epoch = int(self.logout_epoch())
            except ValueError:
                current_epoch = 0
            with contextlib.suppress(AppError, OSError):
                self._atomic_write_bytes(
                    self.paths.data_dir / "vault.logout-epoch",
                    f"{current_epoch + 1}\n".encode(),
                )
            if browser_profile_error is not None:
                raise browser_profile_error
            return removed

    def logout_epoch(self) -> str:
        """Return a best-effort persistent logout generation marker."""
        marker = self.paths.data_dir / "vault.logout-epoch"
        try:
            stat_result = marker.lstat()
            if not stat.S_ISREG(stat_result.st_mode):
                return "0"
            return marker.read_text(encoding="utf-8-sig").strip() or "0"
        except (OSError, UnicodeError):
            return "0"

    @staticmethod
    def _check_key(record: SessionRecord, host: str) -> tuple[str, str, str]:
        # Ordinary cookie refreshes preserve the campus lineage.
        lineage = record.tronclass_lineage_id or record.login_lineage_id or record.saved_at
        return host, lineage, record.account_key

    def record_session_check(self, record: SessionRecord, host: str, *, valid: bool) -> None:
        """Bind evidence to the login that sent the request, even if a new login raced it."""
        key = self._check_key(record, host)
        with self._lock.rlock:
            self._session_checks.pop(key, None)
            self._session_checks[key] = valid
            if len(self._session_checks) > 8:
                del self._session_checks[next(iter(self._session_checks))]

    def _session_state(self, record: SessionRecord, host: str, cookies: Iterable[StoredCookie | Cookie]) -> str:
        candidates = [
            c for c in cookies
            if c.domain.lstrip(".").lower() == host
            and c.name.casefold() not in {"language", "lang", "ninja_lang", "locale", ".aspnetcore.culture"}
        ]
        if not candidates:
            return "missing"
        now = time.time()
        if all(c.expires is not None and c.expires <= now for c in candidates):
            return "expired"
        with self._lock.rlock:
            valid = self._session_checks.get(self._check_key(record, host))
        if valid is None:
            return "unverified"
        return "verified" if valid else "invalid"

    def status(self, *, include_local_path: bool = False) -> dict[str, Any]:
        from .http_client import get_circuit_breaker_status, is_valid_ascii_cookie

        meta_error: dict[str, Any] | None = None
        try:
            backend = self._read_key_backend() or None
        except AppError as exc:
            backend = None
            meta_error = exc.to_result()["error"]
        base: dict[str, Any] = {
            "logged_in": False,
            "tronclass_session": False,
            "tronclass_state": "missing",
            "urp_state": "missing",
            "auth_method": None,
            "account_hint": "",
            "saved_at": None,
            "cookie_count": 0,
            "urp_session": False,
            "urp_warning": "",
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
        if meta_error is not None:
            return {**base, "error": meta_error}

        if not self.paths.session_file.exists():
            return base
        try:
            record = self.load()
        except AppError as exc:
            return {**base, "error": exc.to_result()["error"]}
        if record is None:
            return base
        valid_cookies = [
            c
            for c in record.cookies
            if c.name and c.value and is_valid_ascii_cookie(c.name, c.value)
        ]
        tc_state = self._session_state(record, TRONCLASS_HOST, valid_cookies)
        urp_state = self._session_state(record, URP_HOST, valid_cookies)
        tronclass_ready = tc_state in {"unverified", "verified"}
        urp_ready = urp_state in {"unverified", "verified"}
        urp_warning = record.urp_warning
        if urp_state in {"invalid", "expired"}:
            urp_warning = "URP 會話已失效，請執行 `cityu-tronclass-mcp login-browser` 重新登入。"
        elif tronclass_ready and not urp_ready and not urp_warning:
            urp_warning = "目前會話僅含 TronClass Cookie（缺少 urp.cityu.edu.mo 會話），URP 課表/成績工具需要透過 `login-browser` 或 `import-session` 登入。"
        return {
            **base,
            "logged_in": tronclass_ready,
            "tronclass_session": tronclass_ready,
            "tronclass_state": tc_state,
            "urp_state": urp_state,
            "auth_method": record.auth_method,
            "account_hint": record.account_hint,
            "saved_at": record.saved_at,
            "cookie_count": len(valid_cookies),
            "urp_session": urp_ready,
            "urp_warning": urp_warning,
        }


def _valid_session_cookies(cookies: list[StoredCookie]) -> list[StoredCookie]:
    from .http_client import is_valid_ascii_cookie

    now = time.time()
    valid: list[StoredCookie] = []
    for cookie in cookies:
        name = str(cookie.name or "").strip()
        value = str(cookie.value or "")
        raw_domain = str(cookie.domain or "").strip()
        domain_scoped = raw_domain.startswith(".")
        host = raw_domain.lstrip(".").lower()
        if not name or not value or host not in ALLOWED_SESSION_COOKIE_HOSTS:
            continue
        if not is_valid_ascii_cookie(name, value):
            continue
        if cookie.expires is not None and cookie.expires <= now:
            continue
        domain = f".{host}" if domain_scoped else host
        valid.append(cookie.model_copy(update={"name": name, "domain": domain}))
    return valid


def save_login(vault: SessionVault, record: SessionRecord, *, expected_logout_epoch: str | None) -> SessionRecord:
    """Commit a fresh campus login without carrying forward older session data."""
    cookies = {
        (cookie.name, cookie.domain.lstrip("."), cookie.path or "/"): cookie
        for cookie in _valid_session_cookies(record.cookies)
    }
    if not cookies:
        raise AppError("invalid_session_bundle", "沒有可用的校園會話，請重新登入。")
    fresh = record.model_copy(update={"cookies": list(cookies.values())})
    if hasattr(vault, "merge_and_save"):
        return vault.merge_and_save(lambda _: fresh, expected_logout_epoch=expected_logout_epoch)
    vault.save(fresh)
    return fresh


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
    lineage_id = new_login_lineage_id()
    updates: dict[str, Any] = {
        "cookies": valid_cookies,
        "login_lineage_id": lineage_id,
        "tronclass_lineage_id": new_login_lineage_id(),
    }
    return record.model_copy(update=updates)
