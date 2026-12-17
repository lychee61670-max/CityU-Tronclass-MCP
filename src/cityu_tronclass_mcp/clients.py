"""Generate and optionally apply MCP client configurations."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from .errors import AppError

SUPPORTED_CLIENTS = ("claude-desktop", "cursor", "codex", "cherry-studio", "generic")


def _resolve_server_command() -> tuple[str, list[str]]:
    exe = shutil.which("cityu-tronclass-mcp")
    if exe:
        return exe, ["serve"]
    return sys.executable, ["-m", "cityu_tronclass_mcp", "serve"]


def build_client_snippet(client: str, *, use_uvx: bool = False) -> dict[str, Any]:
    """Return an MCP configuration snippet tailored to the given client."""
    if client not in SUPPORTED_CLIENTS:
        raise AppError(
            "unsupported_client",
            f"不支援的客戶端：{client}",
            details={"supported_clients": list(SUPPORTED_CLIENTS)},
        )

    if use_uvx:
        command = "uvx"
        args = ["cityu-tronclass-mcp", "serve"]
    else:
        command, args = _resolve_server_command()

    entry = {
        "command": command,
        "args": args,
    }
    return {
        "client": client,
        "config": {
            "mcpServers": {
                "cityu-tronclass": entry,
            }
        },
        "codex_toml": (
            "[mcp_servers.cityu-tronclass]\n"
            f'command = "{command}"\n'
            f"args = {json.dumps(args)}\n"
        ),
    }


def _client_config_path(client: str) -> Path | None:
    home = Path.home()
    if client == "claude-desktop":
        if sys.platform == "win32":
            appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
            return appdata / "Claude" / "claude_desktop_config.json"
        if sys.platform == "darwin":
            return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        return home / ".config" / "Claude" / "claude_desktop_config.json"
    if client == "cursor":
        return home / ".cursor" / "mcp.json"
    return None


def connect_client(
    client: str,
    *,
    apply: bool = False,
    use_uvx: bool = False,
    config_path_override: Path | None = None,
) -> dict[str, Any]:
    """Preview or safely merge CityU-Tronclass-MCP into a JSON client config."""
    snippet = build_client_snippet(client, use_uvx=use_uvx)
    target = config_path_override or _client_config_path(client)

    result: dict[str, Any] = {
        "ok": True,
        "client": client,
        "applied": False,
        "target_path": str(target) if target else None,
        "snippet": snippet["config"],
    }
    if client == "codex":
        result["codex_toml"] = snippet["codex_toml"]

    if not apply:
        return result

    if target is None:
        raise AppError(
            "manual_apply_required",
            f"`{client}` 目前僅支援輸出設定片段，請手動貼入客戶端設定。",
            details={"snippet": snippet["config"], "codex_toml": snippet.get("codex_toml", "")},
        )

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

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    result["applied"] = True
    return result
