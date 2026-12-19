"""Generate and optionally apply MCP client configurations."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import tomlkit

from .config import resolve_paths
from .errors import AppError

SUPPORTED_CLIENTS = ("claude-desktop", "cursor", "codex", "cherry-studio", "generic")
AUTO_APPLY_CLIENTS = frozenset({"claude-desktop", "cursor", "codex"})


def _resolve_server_command() -> tuple[str, list[str]]:
    exe = shutil.which("cityu-tronclass-mcp")
    if exe:
        return exe, ["serve"]
    return sys.executable, ["-m", "cityu_tronclass_mcp", "serve"]


def build_client_snippet(client: str) -> dict[str, Any]:
    """Return an MCP configuration snippet tailored to the given client."""
    if client not in SUPPORTED_CLIENTS:
        raise AppError(
            "unsupported_client",
            f"不支援的客戶端：{client}",
            details={"supported_clients": list(SUPPORTED_CLIENTS)},
        )

    command, args = _resolve_server_command()
    entry = {
        "command": command,
        "args": args,
    }
    # JSON string literals are valid TOML basic strings and safely escape Windows backslashes.
    codex_toml = (
        "[mcp_servers.cityu-tronclass]\n"
        f"command = {json.dumps(command)}\n"
        f"args = {json.dumps(args)}\n"
    )
    return {
        "client": client,
        "config": {
            "mcpServers": {
                "cityu-tronclass": entry,
            }
        },
        "codex_toml": codex_toml,
    }


def _client_config_path(client: str) -> Path | None:
    home = Path.home()
    if client == "claude-desktop":
        if sys.platform == "win32":
            appdata_raw = os.environ.get("APPDATA", "").strip()
            appdata = (
                Path(appdata_raw).expanduser()
                if appdata_raw and Path(appdata_raw).expanduser().is_absolute()
                else home / "AppData" / "Roaming"
            )
            return appdata / "Claude" / "claude_desktop_config.json"
        if sys.platform == "darwin":
            return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        cfg_root = Path(xdg_cfg).expanduser() if xdg_cfg else (home / ".config")
        return cfg_root / "Claude" / "claude_desktop_config.json"
    if client == "cursor":
        return home / ".cursor" / "mcp.json"
    if client == "codex":
        codex_home = os.environ.get("CODEX_HOME", "").strip()
        base = Path(codex_home).expanduser() if codex_home else home / ".codex"
        return base / "config.toml"
    return None


def _merge_serve_args(new_args: list[str], existing_args: Any) -> list[str]:
    """Keep user-supplied flags (for example --profile minimal) after `serve`."""
    if not isinstance(existing_args, list):
        return list(new_args)
    old = [str(item) for item in existing_args]
    if "serve" not in old:
        return list(new_args)
    preserved = old[old.index("serve") + 1 :]
    return list(new_args) + preserved


def _atomic_write_text_with_backup(target: Path, content: str) -> Path | None:
    """Create a timestamped `.bak` backup if `target` exists and atomically replace `target`."""
    target.parent.mkdir(parents=True, exist_ok=True)
    backup_path: Path | None = None
    if target.exists():
        backup_dir = resolve_paths().data_dir / "config-backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(backup_dir, 0o700)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        candidate = backup_dir / f"{target.name}.{stamp}.bak"
        idx = 1
        while candidate.exists():
            candidate = backup_dir / f"{target.name}.{stamp}.{idx}.bak"
            idx += 1
        backup_path = candidate
        shutil.copy2(target, backup_path)
        with contextlib.suppress(OSError):
            os.chmod(backup_path, 0o600)

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
        with contextlib.suppress(OSError):
            os.chmod(target, 0o600)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return backup_path


def _apply_codex_toml(target: Path, command: str, args: list[str]) -> Path | None:
    existing_text = target.read_text(encoding="utf-8") if target.exists() else ""
    try:
        doc = tomlkit.parse(existing_text) if existing_text.strip() else tomlkit.document()
    except Exception as exc:
        raise AppError(
            "invalid_client_config",
            f"現有 Codex 設定檔不是合法的 TOML：{target}",
        ) from exc

    servers = doc.get("mcp_servers")
    if servers is None:
        servers = tomlkit.table()
        doc["mcp_servers"] = servers
    if not isinstance(servers, dict):
        raise AppError("invalid_client_config", f"`mcp_servers` 欄位格式不正確：{target}")

    existing_entry = servers.get("cityu-tronclass")
    if isinstance(existing_entry, dict):
        merged_args = _merge_serve_args(args, existing_entry.get("args"))
        existing_entry["command"] = command
        existing_entry["args"] = merged_args
        entry = existing_entry
    else:
        entry = tomlkit.table()
        entry["command"] = command
        entry["args"] = list(args)
        servers["cityu-tronclass"] = entry

    # Validate the serialized output to avoid corrupting a user's config.
    updated = tomlkit.dumps(doc)

    try:
        tomllib.loads(updated)
    except tomllib.TOMLDecodeError as exc:
        raise AppError("invalid_client_config", f"產生的 Codex TOML 驗證失敗：{exc}") from exc

    return _atomic_write_text_with_backup(target, updated)


def connect_client(
    client: str,
    *,
    apply: bool = False,
    config_path_override: Path | None = None,
) -> dict[str, Any]:
    """Preview or safely merge CityU-Tronclass-MCP into a client config."""
    snippet = build_client_snippet(client)
    target = config_path_override or _client_config_path(client)
    supports_apply = client in AUTO_APPLY_CLIENTS

    result: dict[str, Any] = {
        "ok": True,
        "client": client,
        "supports_apply": supports_apply,
        "applied": False,
        "target_path": str(target) if target else None,
        "snippet": snippet["config"],
    }
    if client == "codex":
        result["codex_toml"] = snippet["codex_toml"]

    if not apply:
        return result

    if not supports_apply or target is None:
        raise AppError(
            "manual_apply_required",
            f"`{client}` 僅支援預覽設定片段，不支援 `--apply` 自動寫入，請手動複製 snippet 貼入客戶端設定。",
            details={"snippet": snippet["config"]},
        )

    if client == "codex":
        entry = snippet["config"]["mcpServers"]["cityu-tronclass"]
        backup_path = _apply_codex_toml(target, entry["command"], entry["args"])
        result["applied"] = True
        result["backup_path"] = str(backup_path) if backup_path else None
        return result

    existing: dict[str, Any] = {}
    if target.exists():
        raw_text = target.read_text(encoding="utf-8").strip()
        if raw_text:
            try:
                loaded = json.loads(raw_text)
            except ValueError as exc:
                raise AppError(
                    "invalid_client_config",
                    f"現有設定檔不是合法的 JSON：{target}",
                ) from exc
            if not isinstance(loaded, dict):
                raise AppError("invalid_client_config", f"現有設定檔根節點必須是 JSON 物件：{target}")
            existing = loaded

    servers = existing.get("mcpServers")
    if servers is None:
        servers = {}
    elif not isinstance(servers, dict):
        raise AppError("invalid_client_config", f"`mcpServers` 欄位格式不正確：{target}")

    existing_entry = servers.get("cityu-tronclass")
    new_entry = snippet["config"]["mcpServers"]["cityu-tronclass"]
    if isinstance(existing_entry, dict):
        merged_entry = {
            **existing_entry,
            "command": new_entry["command"],
            "args": _merge_serve_args(new_entry["args"], existing_entry.get("args")),
        }
    else:
        merged_entry = new_entry
    servers["cityu-tronclass"] = merged_entry
    existing["mcpServers"] = servers

    backup_path = _atomic_write_text_with_backup(
        target, json.dumps(existing, indent=2, ensure_ascii=False) + "\n"
    )
    result["applied"] = True
    result["backup_path"] = str(backup_path) if backup_path else None
    return result
