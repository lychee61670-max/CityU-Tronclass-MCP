"""Configuration constants and local storage paths for CityU-Tronclass-MCP."""

from __future__ import annotations

import contextlib
import functools
import os
import ssl
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import truststore
from platformdirs import user_cache_dir, user_data_dir

from .errors import AppError

APP_NAME = "cityu-tronclass-mcp"
BASE_URL = "https://tronclass.cityu.edu.mo"
APPS_PANEL_BASE_URL = "https://tronclass.cityu.edu.mo:8082"
LOGIN_URL = f"{BASE_URL}/login?next=/user/index"
TRONCLASS_HOST = "tronclass.cityu.edu.mo"
IDENTITY_HOST = "tcidentity.cityu.edu.mo"
URP_HOST = "urp.cityu.edu.mo"
MEDIA_HOST = "tcmedia.cityu.edu.mo"
ALLOWED_AUTH_HOSTS = frozenset({TRONCLASS_HOST, IDENTITY_HOST, URP_HOST})
ALLOWED_MEDIA_HOSTS = frozenset({TRONCLASS_HOST, MEDIA_HOST})

ACADEMIC_CALENDAR_INDEX_URL = "https://cityu.edu.mo/zh-hant/%e5%a4%a7%e5%ad%b8%e6%a0%a1%e6%9b%86/"
ALLOWED_CALENDAR_HOSTS = frozenset({"cityu.edu.mo", "www.cityu.edu.mo", "cityu.mo", "www.cityu.mo"})

PRIMO_HOST = "cityumo.primo.exlibrisgroup.com"
PRIMO_VID = "853CUM_INST:cityu"
LIBRARY_CAS_HOST = "login.cityu.edu.mo"
LIBRARY_HOST = "lib.cityu.edu.mo"
LIBRARY_HOURS_URL = "https://lib.cityu.edu.mo/services/openinghours1.html"
LIBRARY_ANNOUNCEMENTS_URL = "https://lib.cityu.edu.mo/announcement.html"
ALLOWED_LIBRARY_HOSTS = frozenset({PRIMO_HOST, LIBRARY_HOST})
ALLOWED_SESSION_COOKIE_HOSTS = ALLOWED_AUTH_HOSTS

REGISTRY_HOST = "registry.cityu.edu.mo"
REGISTRY_API_BASE = "https://registry.cityu.edu.mo/wp-json/wp/v2"
REGISTRY_FORMS_URL = "https://registry.cityu.edu.mo/%e8%b3%87%e6%96%99-%e8%a1%a8%e6%a0%bc%e4%b8%8b%e8%bc%89/"
ALLOWED_REGISTRY_HOSTS = frozenset({REGISTRY_HOST})

GITHUB_REPO = "lychee61670-max/CityU-Tronclass-MCP"
ALLOWED_UPDATE_HOSTS = frozenset({"api.github.com"})
VAULT_KEY_ENV = "CITYU_TRONCLASS_MCP_VAULT_KEY"
TRONCLASS_RPM_ENV = "CITYU_TRONCLASS_MCP_RPM"
URP_RPM_ENV = "CITYU_TRONCLASS_MCP_URP_RPM"
EPHEMERAL_ENV = "CITYU_TRONCLASS_MCP_EPHEMERAL"
DEFAULT_TRONCLASS_RPM = 120
DEFAULT_URP_RPM = 120

DEFAULT_TIMEZONE = "Asia/Macau"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_ACL_LOCK = threading.Lock()
_ACL_APPLIED_DIRS: set[Path] = set()
_ORIGINAL_SUBPROCESS_RUN = subprocess.run
_ORIGINAL_SUBPROCESS_POPEN = subprocess.Popen


@dataclass(frozen=True)
class AppPaths:
    """Resolved directories for encrypted session storage and public caches."""

    data_dir: Path
    cache_dir: Path

    @property
    def session_file(self) -> Path:
        return self.data_dir / "session.enc"

    @property
    def fallback_key_file(self) -> Path:
        return self.data_dir / ".vault.key"

    @property
    def calendar_cache_dir(self) -> Path:
        return self.cache_dir / "calendars"

    @property
    def materials_cache_dir(self) -> Path:
        return self.cache_dir / "materials"


def configured_rpm(env_name: str, default: int) -> int:
    """Return a bounded per-minute request limit from an environment override."""
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return default
    try:
        parsed = int(raw)
    except ValueError:
        return default
    return max(1, min(parsed, 600))


def windows_system_tool(name: str) -> str:
    """Locate a bundled Windows utility in the system directory."""
    import ctypes

    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
    except AttributeError as exc:
        raise OSError("Windows system directory unavailable") from exc
    if not 0 < size < len(buffer):
        raise OSError("Windows system directory unavailable")
    tool = Path(buffer.value) / name
    if not tool.is_absolute() or not tool.is_file():
        raise OSError("Windows system utility unavailable")
    return str(tool)


def _apply_owner_only_permissions(
    path: Path,
    *,
    applied_dirs: set[Path],
    lock: threading.Lock,
    subprocess_module: Any,
) -> bool:
    if sys.platform == "win32":
        try:
            resolved = path.resolve()
        except OSError:
            return False
        # Apply inheritable owner-only ACL once per directory; child files inherit automatically.
        dir_target = resolved if path.is_dir() else resolved.parent
        with lock:
            if dir_target in applied_dirs or (not path.is_dir() and resolved in applied_dirs):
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
            args = [windows_system_tool("icacls.exe"), target_str, "/inheritance:r", "/grant:r", perm]
            run = subprocess_module.run
            if run is not _ORIGINAL_SUBPROCESS_RUN or subprocess_module is not subprocess:
                completed = run(
                    args,
                    check=False,
                    capture_output=True,
                    timeout=10,
                )
            else:
                process = _ORIGINAL_SUBPROCESS_POPEN(
                    args,
                    executable=args[0],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL,
                )
                try:
                    process.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError, subprocess.SubprocessError):
                        process.kill()
                    with contextlib.suppress(OSError, subprocess.SubprocessError):
                        process.communicate()
                    completed = subprocess.CompletedProcess(args, returncode=-1)
                else:
                    completed = subprocess.CompletedProcess(
                        args,
                        returncode=process.returncode,
                    )
        except (OSError, subprocess.SubprocessError):
            return False
        if completed.returncode != 0:
            return False
        with lock:
            applied_dirs.add(dir_target)
        return True
    try:
        os.chmod(path, 0o700 if path.is_dir() else 0o600)
    except OSError:
        return False
    return True


def restrict_path_permissions(path: Path) -> bool:
    """Restrict a directory/file to the current user (0700/0600 POSIX or owner-only ACL)."""
    return _apply_owner_only_permissions(
        path,
        applied_dirs=_ACL_APPLIED_DIRS,
        lock=_ACL_LOCK,
        subprocess_module=subprocess,
    )


def _ensure_private_dir(path: Path) -> None:
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise AppError(
            "local_storage_unavailable",
            f"無法建立本地儲存目錄：{path}",
            hint=(
                "請確認 CITYU_TRONCLASS_MCP_HOME（或系統預設資料目錄）"
                "指向可寫入的本機目錄，而非檔案或唯讀路徑。"
            ),
        ) from exc
    if not restrict_path_permissions(path):
        raise AppError(
            "vault_permissions_failed",
            f"無法將本地目錄限制為僅目前使用者可存取：{path}",
            hint="請確認本地資料與快取目錄位於支援檔案權限的磁碟。",
        )


def resolve_paths() -> AppPaths:
    """Return local application directories, honoring CITYU_TRONCLASS_MCP_HOME."""
    override = os.environ.get("CITYU_TRONCLASS_MCP_HOME", "").strip()
    try:
        if override:
            root = Path(override).expanduser().resolve()
            data_dir = root / "data"
            cache_dir = root / "cache"
        else:
            data_dir = Path(user_data_dir(APP_NAME, appauthor=False))
            cache_dir = Path(user_cache_dir(APP_NAME, appauthor=False))

        _ensure_private_dir(data_dir)
        _ensure_private_dir(cache_dir)
    except AppError:
        raise
    except OSError as exc:
        raise AppError(
            "local_storage_unavailable",
            "無法初始化本地儲存目錄。",
            hint="請確認 CITYU_TRONCLASS_MCP_HOME（或系統預設資料目錄）指向可寫入的本機目錄。",
        ) from exc
    return AppPaths(data_dir=data_dir, cache_dir=cache_dir)


@functools.lru_cache(maxsize=1)
def build_ssl_context() -> ssl.SSLContext:
    """Use the cached OS certificate store via truststore, falling back to OpenSSL defaults."""
    try:
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except (OSError, RuntimeError):
        return ssl.create_default_context()
