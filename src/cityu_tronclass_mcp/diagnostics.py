"""Cross-platform environment diagnostics and read-only GitHub release check."""

from __future__ import annotations

import platform
import re
import sys
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from . import __version__
from .browser_login import find_system_browser
from .clients import AUTO_APPLY_CLIENTS, _client_config_path
from .config import (
    ALLOWED_UPDATE_HOSTS,
    DEFAULT_USER_AGENT,
    GITHUB_REPO,
    build_ssl_context,
)
from .errors import AppError
from .http_client import ensure_allowed_url
from .ics_export import get_allowed_export_roots
from .vault import SessionVault

SEMVER_RE = re.compile(
    r"\A[vV]?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?P<extra_segments>(?:\.\d+)*)"
    r"(?:"
    r"(?:[-_.]?(?P<pep_label>alpha|beta|preview|pre|rc|post|dev|a|b|c)[-_.]?(?P<pep_n>\d*))"
    r"|-(?P<pre_text>[0-9A-Za-z.-]+)"
    r")?"
    r"(?:\+[0-9A-Za-z.-]+)?\Z",
    re.IGNORECASE,
)
_PRERELEASE_LABEL_KEY = {
    "dev": "!dev",
    "a": "alpha",
    "alpha": "alpha",
    "b": "beta",
    "beta": "beta",
    "c": "rc",
    "rc": "rc",
    "pre": "rc",
    "preview": "rc",
}


def _semver_release_segments(match: re.Match[str]) -> tuple[int, ...]:
    """Return all numeric release segments from a successful SEMVER_RE match."""
    segments = [
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
    ]
    extra = match.group("extra_segments")
    if extra:
        segments.extend(int(segment) for segment in extra[1:].split("."))
    return tuple(segments)


def parse_semver(version: str) -> tuple[int, ...]:
    """Parse a version such as `v0.4.0` or `0.9.4.1` into its numeric release segments."""
    match = SEMVER_RE.fullmatch(version.strip())
    if not match:
        return (0, 0, 0)
    return _semver_release_segments(match)


def _prerelease_identifier_key(token: str) -> tuple[int, int | str]:
    """Normalize numeric, recognized, and arbitrary SemVer prerelease identifiers."""
    if token.isascii() and token.isdigit():
        return (0, int(token))
    label_key = _PRERELEASE_LABEL_KEY.get(token.lower())
    if label_key is not None:
        return (1, label_key)
    return (1, token)


def _semver_sort_key(
    version: str,
) -> tuple[int, int, int, tuple[int, ...], int, tuple[tuple[int, int | str], ...]]:
    """Return a SemVer 2.0 comparison key where final releases sort above pre-releases."""
    match = SEMVER_RE.fullmatch(version.strip())
    if not match:
        return (0, 0, 0, (), 0, ())
    release = _semver_release_segments(match)
    major, minor, patch = release[:3]
    extra_segments = list(release[3:])
    while extra_segments and extra_segments[-1] == 0:
        extra_segments.pop()
    extra = tuple(extra_segments)
    pep_label = (match.group("pep_label") or "").lower()
    if pep_label:
        pep_number = match.group("pep_n") or ""
        if pep_label == "post":
            parts: list[tuple[int, int | str]] = [(2, "post")]
            if pep_number:
                parts.append((0, int(pep_number)))
            return (major, minor, patch, extra, 1, tuple(parts))
        parts = [_prerelease_identifier_key(pep_label)]
        if pep_number:
            parts.append((0, int(pep_number)))
        return (major, minor, patch, extra, 0, tuple(parts))
    prerelease = match.group("pre_text")
    if not prerelease:
        return (major, minor, patch, extra, 1, ())
    parts = [_prerelease_identifier_key(token) for token in prerelease.split(".")]
    return (major, minor, patch, extra, 0, tuple(parts))


def run_doctor(vault: SessionVault | None = None) -> dict[str, Any]:
    """Collect local diagnostics (without leaking secrets) for troubleshooting."""
    session_vault = vault or SessionVault()
    auth_status = session_vault.status(include_local_path=True)

    browser_info: dict[str, Any]
    try:
        browser_path = find_system_browser()
        browser_info = {"found": True, "path": str(browser_path)}
    except AppError as exc:
        browser_info = {"found": False, "error": exc.to_result()["error"]}

    tls_info: dict[str, Any]
    try:
        ctx = build_ssl_context()
        tls_info = {"ok": True, "backend": type(ctx).__module__ + "." + type(ctx).__name__}
    except Exception as exc:
        tls_info = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    client_configs: dict[str, dict[str, Any]] = {}
    for client_name in sorted(AUTO_APPLY_CLIENTS):
        cfg_path = _client_config_path(client_name)
        exists = False
        if cfg_path:
            try:
                exists = cfg_path.exists()
            except OSError:
                exists = False
        client_configs[client_name] = {
            "path": str(cfg_path) if cfg_path else None,
            "exists": exists,
        }

    return {
        "ok": True,
        "version": __version__,
        "python_version": platform.python_version(),
        "platform": {
            "sys_platform": sys.platform,
            "detail": platform.platform(),
        },
        "paths": {
            "data_dir": str(session_vault.paths.data_dir),
            "cache_dir": str(session_vault.paths.cache_dir),
        },
        "auth": auth_status,
        "browser": browser_info,
        "tls": tls_info,
        "allowed_export_roots": [str(p) for p in get_allowed_export_roots(include_cwd=False)],
        "client_configs": client_configs,
    }


def check_latest_release(
    *,
    current_version: str = __version__,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Read-only check against GitHub Releases API to see if a newer release exists."""
    api_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    ensure_allowed_url(api_url, allowed_hosts=ALLOWED_UPDATE_HOSTS, error_code="disallowed_update_host")

    kwargs: dict[str, Any] = {
        "headers": {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
        "timeout": 10.0,
        "follow_redirects": False,
        "verify": build_ssl_context(),
        "trust_env": False,
    }
    if transport is not None:
        kwargs["transport"] = transport

    try:
        with httpx.Client(**kwargs) as client:
            current_url = api_url
            resp = None
            for _ in range(4):
                ensure_allowed_url(
                    current_url,
                    allowed_hosts=ALLOWED_UPDATE_HOSTS,
                    error_code="disallowed_update_host",
                )
                resp = client.get(current_url)
                if 300 <= resp.status_code < 400 and resp.headers.get("location"):
                    try:
                        current_url = urljoin(current_url, resp.headers["location"].strip())
                    except ValueError as exc:
                        raise AppError("update_check_failed", "GitHub 重導向位址無效。") from exc
                    continue
                break
            assert resp is not None
    except httpx.HTTPError as exc:
        raise AppError("update_check_failed", f"無法連線至 GitHub 檢查版本更新：{type(exc).__name__}") from exc

    if resp.status_code == 404:
        return {
            "ok": True,
            "checked_at": datetime.now(UTC).isoformat(),
            "current_version": current_version,
            "latest_version": current_version,
            "update_available": False,
            "release_url": f"https://github.com/{GITHUB_REPO}/releases",
            "published_at": None,
            "note": "目前尚未發佈 GitHub Release。",
        }

    if 300 <= resp.status_code < 400:
        raise AppError("update_check_failed", f"GitHub Releases API 回傳未處理的重導向（HTTP {resp.status_code}）")

    if resp.status_code >= 400:
        raise AppError("update_check_failed", f"GitHub Releases API 回傳 HTTP {resp.status_code}")

    try:
        data = resp.json()
    except ValueError as exc:
        raise AppError("invalid_json", "GitHub Releases API 回傳非 JSON 資料。") from exc

    if not isinstance(data, dict):
        raise AppError("unexpected_upstream_schema", "GitHub Releases API 回傳結構異常。")

    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        raise AppError("unexpected_upstream_schema", "GitHub Releases API 缺少 tag_name。")
    latest_ver = re.sub(r"^[vV](?=\d)", "", tag)
    update_available = _semver_sort_key(latest_ver) > _semver_sort_key(current_version)
    default_release_url = f"https://github.com/{GITHUB_REPO}/releases"
    raw_release_url = str(data.get("html_url") or "").strip()
    release_url = default_release_url
    if raw_release_url:
        try:
            parsed_release_url = urlparse(raw_release_url)
            parsed_release_port = parsed_release_url.port
        except ValueError:
            pass
        else:
            if (
                raw_release_url.startswith("https://github.com/")
                and parsed_release_url.scheme == "https"
                and (parsed_release_url.hostname or "").lower() == "github.com"
                and parsed_release_port is None
            ):
                release_url = raw_release_url
    return {
        "ok": True,
        "checked_at": datetime.now(UTC).isoformat(),
        "current_version": current_version,
        "latest_version": latest_ver,
        "tag_name": tag,
        "update_available": update_available,
        "release_url": release_url,
        "published_at": data.get("published_at"),
        "upgrade_hint": (
            f"有新版本 v{latest_ver} 可用；可至 GitHub Releases 下載最新 wheel 或執行 `git pull` 更新。"
            if update_available
            else "目前已是最新版本。"
        ),
    }
