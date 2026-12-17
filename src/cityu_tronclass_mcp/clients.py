"""Generate and optionally apply MCP client configurations."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from .errors import AppError

SUPPORTED_CLIENTS = ("claude-desktop", "cursor", "codex", "cherry-studio", "generic")
AUTO_APPLY_CLIENTS = frozenset({"claude-desktop", "cursor", "codex"})
CODEX_SECTION_RE = re.compile(
    r"(?ms)^\[mcp_servers\.cityu-tronclass\]\s*\n.*?(?=^\[|\Z)"
)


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
            appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
            return appdata / "Claude" / "claude_desktop_config.json"
        if sys.platform == "darwin":
            return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        cfg_root = Path(xdg_cfg).expanduser() if xdg_cfg else (home / ".config")
        return cfg_root / "Claude" / "claude_desktop_config.json"
    if client == "cursor":
        return home / ".cursor" / "mcp.json"
    if client == "codex":
        return home / ".codex" / "config.toml"
    return None


def _atomic_write_text_with_backup(target: Path, content: str) -> Path | None:
    """Create a `.bak` backup if `target` exists and atomically replace `target`."""
    target.parent.mkdir(parents=True, exist_ok=True)
    backup_path: Path | None = None
    if target.exists():
        backup_path = target.with_name(f"{target.name}.bak")
        shutil.copy2(target, backup_path)

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, target)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return backup_path


def _apply_codex_toml(target: Path, section_toml: str) -> Path | None:
    existing_text = target.read_text(encoding="utf-8") if target.exists() else ""
    if existing_text.strip():
        try:
            tomllib.loads(existing_text)
        except tomllib.TOMLDecodeError as exc:
            raise AppError(
                "invalid_client_config",
                f"現有 Codex 設定檔不是合法的 TOML：{target}",
            ) from exc

    if CODEX_SECTION_RE.search(existing_text):
        updated = CODEX_SECTION_RE.sub(section_toml + "\n", existing_text, count=1)
    else:
        sep = "\n\n" if existing_text.strip() else ""
        updated = f"{existing_text.rstrip()}{sep}{section_toml}"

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
        backup_path = _apply_codex_toml(target, snippet["codex_toml"])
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

    servers["cityu-tronclass"] = snippet["config"]["mcpServers"]["cityu-tronclass"]
    existing["mcpServers"] = servers

    backup_path = _atomic_write_text_with_backup(
        target, json.dumps(existing, indent=2, ensure_ascii=False) + "\n"
    )
    result["applied"] = True
    result["backup_path"] = str(backup_path) if backup_path else None
    return result
