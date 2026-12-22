"""Generate and optionally apply MCP client configurations."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.items import InlineTable

from .config import resolve_paths
from .errors import AppError
from .vault import SessionVault

SUPPORTED_CLIENTS = ("claude-desktop", "claude-code", "cursor", "codex", "cherry-studio", "generic")
AUTO_APPLY_CLIENTS = frozenset({"claude-desktop", "claude-code", "cursor", "codex"})
FOREIGN_RUNNERS = frozenset(
    {
        "npx",
        "node",
        "bunx",
        "bun",
        "deno",
        "docker",
        "podman",
        "uvx",
        "uv",
        "pipx",
        "python",
        "python3",
        "pypy",
        "pypy3",
        "py",
        "pip",
        "pip3",
        "npm",
        "pnpm",
        "yarn",
    }
)
_TARGET_SERVER_NAME = "cityu-tronclass"


def _resolve_server_command() -> tuple[str, list[str]]:
    exe_dir = Path(sys.executable).parent
    names = ("cityu-tronclass-mcp.exe", "cityu-tronclass-mcp") if sys.platform == "win32" else ("cityu-tronclass-mcp",)
    for name in names:
        sibling = exe_dir / name
        if sibling.is_file() and os.access(sibling, os.X_OK):
            return str(sibling), ["serve"]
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
    codex_toml = _codex_target_snippet(command, args)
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
    if client == "claude-code":
        return home / ".claude.json"
    if client == "cursor":
        return home / ".cursor" / "mcp.json"
    if client == "codex":
        codex_home = os.environ.get("CODEX_HOME", "").strip()
        base = Path(codex_home).expanduser() if codex_home else home / ".codex"
        return base / "config.toml"
    return None


def _merge_serve_args(new_args: list[str], existing_args: Any) -> list[str]:
    """Keep user-supplied flags after the last existing `serve` subcommand."""
    if not isinstance(existing_args, list):
        return list(new_args)
    old = [str(item) for item in existing_args]
    last_serve = -1
    for index, item in enumerate(old):
        if item == "serve":
            last_serve = index
    if last_serve < 0:
        return list(new_args)
    preserved = old[last_serve + 1 :]
    return [*new_args, *preserved]


def _is_foreign_runner_command(cmd_base: str) -> bool:
    if not cmd_base:
        return False
    if cmd_base in FOREIGN_RUNNERS:
        return True
    return bool(re.fullmatch(r"(?:python|pip)\d*(?:\.\d+)?", cmd_base))


def _ensure_compatible_existing_entry(existing_entry: Any, target: Path) -> None:
    if existing_entry is None:
        return
    if not isinstance(existing_entry, dict):
        raise AppError(
            "client_config_conflict",
            f"現有 `cityu-tronclass` 設定不是物件格式，為避免破壞自訂設定已中止寫入：{target}",
        )
    if "url" in existing_entry and "command" not in existing_entry:
        raise AppError(
            "client_config_conflict",
            f"現有 `cityu-tronclass` 已設定為遠端 URL 模式，為避免覆蓋自訂設定已中止 `--apply`：{target}",
        )
    raw_cmd = str(existing_entry.get("command") or "").strip()
    raw_args = existing_entry.get("args")
    args_text = " ".join(str(a) for a in raw_args) if isinstance(raw_args, list) else ""
    cmd_name = raw_cmd.replace("\\", "/").rsplit("/", 1)[-1].lower() if raw_cmd else ""
    cmd_base = Path(cmd_name).stem.lower() if cmd_name else ""
    combined = f"{raw_cmd} {args_text}".lower()
    looks_like_this_server = any(
        marker in combined
        for marker in ("cityu-tronclass-mcp", "cityu_tronclass_mcp", "cityu-mcp")
    )
    if cmd_base in {"docker", "podman"}:
        raise AppError(
            "client_config_conflict",
            f"現有 `cityu-tronclass` 使用 Docker/Podman 容器啟動設定（{raw_cmd}），"
            f"為避免覆蓋容器參數或金鑰設定已中止 `--apply`：{target}",
        )
    if _is_foreign_runner_command(cmd_base) and not looks_like_this_server:
        raise AppError(
            "client_config_conflict",
            f"現有 `cityu-tronclass` 指向非本程式命令（{raw_cmd}），為避免覆蓋衝突設定已中止 `--apply`。",
        )


def _atomic_write_text_with_backup(
    target: Path,
    content: str,
    *,
    client_name: str = "",
) -> Path | None:
    """Create a timestamped `.bak` backup if `target` exists and atomically update `target` (preserving symlinks)."""
    try:
        is_link = target.is_symlink()
        write_target = target.resolve(strict=False) if is_link else target
        if write_target.exists() and write_target.is_dir():
            raise AppError("invalid_client_config", f"目標設定路徑是目錄而非檔案：{write_target}")

        write_target.parent.mkdir(parents=True, exist_ok=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        preserved_mode: int | None = None
        if write_target.exists():
            with contextlib.suppress(OSError):
                preserved_mode = stat.S_IMODE(write_target.stat().st_mode)

        backup_path: Path | None = None
        if write_target.exists():
            backup_dir = resolve_paths().data_dir / "config-backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            if not SessionVault._restrict_path_permissions(backup_dir):
                raise AppError(
                    "client_config_io_failed",
                    f"無法限制用戶端設定備份目錄權限：{backup_dir}",
                )
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
            base_name = f"{client_name}-{target.name}" if client_name else target.name
            candidate = backup_dir / f"{base_name}.{stamp}.bak"
            idx = 1
            while candidate.exists():
                candidate = backup_dir / f"{base_name}.{stamp}.{idx}.bak"
                idx += 1
            backup_path = candidate
            shutil.copy2(write_target, backup_path)
            if not SessionVault._restrict_path_permissions(backup_path):
                with contextlib.suppress(OSError):
                    os.chmod(backup_path, 0o600)

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{write_target.name}.",
            suffix=".tmp",
            dir=str(write_target.parent),
        )
        tmp_path = Path(tmp_name)
        desired_mode = (
            preserved_mode if (is_link and preserved_mode is not None) else (preserved_mode or 0o600)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, desired_mode)
            os.replace(tmp_path, write_target)
            with contextlib.suppress(OSError):
                os.chmod(write_target, desired_mode)
        except Exception:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise
    except AppError:
        raise
    except (OSError, UnicodeError) as exc:
        raise AppError(
            "client_config_io_failed",
            f"寫入用戶端設定檔失敗：{target}",
        ) from exc
    return backup_path


def _inline_table_to_table(inline: Any) -> Any:
    table = tomlkit.table()
    comment = getattr(getattr(inline, "trivia", None), "comment", "")
    if comment:
        with contextlib.suppress(Exception):
            table.comment(comment)
    for key, value in inline.items():
        if isinstance(value, InlineTable):
            nested = tomlkit.table()
            for nested_key, nested_value in value.items():
                nested[nested_key] = nested_value
            table[key] = nested
        else:
            table[key] = value
    return table


def _codex_target_snippet(command: str, args: list[str]) -> str:
    entry = tomlkit.table()
    entry["command"] = command
    entry["args"] = list(args)
    document = tomlkit.document()
    servers = tomlkit.table()
    servers[_TARGET_SERVER_NAME] = entry
    document["mcp_servers"] = servers
    return tomlkit.dumps(document)


def _append_codex_snippet(existing_text: str, snippet: str) -> str:
    if not existing_text:
        return snippet
    newline = "\r\n" if "\r\n" in existing_text else "\n"
    updated = existing_text
    if not updated.endswith(("\n", "\r")):
        updated += newline
    if not updated.endswith(("\r\n\r\n", "\n\n")):
        updated += newline
    return updated + snippet.replace("\n", newline)


def _codex_semantic_parts(
    document: dict[str, Any],
    *,
    target: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    roots = {key: value for key, value in document.items() if key != "mcp_servers"}
    servers = document.get("mcp_servers")
    if servers is None:
        return roots, {}
    if not isinstance(servers, dict):
        raise AppError("invalid_client_config", f"`mcp_servers` 欄位格式不正確：{target}")
    siblings = {key: value for key, value in servers.items() if key != _TARGET_SERVER_NAME}
    return roots, siblings


def _validate_codex_semantic_preservation(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    target: Path,
) -> None:
    before_roots, before_siblings = _codex_semantic_parts(before, target=target)
    after_roots, after_siblings = _codex_semantic_parts(after, target=target)
    if before_roots != after_roots:
        raise AppError(
            "invalid_client_config",
            f"更新 Codex 設定會改動根級設定，已中止寫入：{target}",
        )
    if before_siblings != after_siblings:
        raise AppError(
            "invalid_client_config",
            f"更新 Codex 設定會改動其他 MCP 伺服器設定，已中止寫入：{target}",
        )
    after_servers = after.get("mcp_servers")
    if not isinstance(after_servers, dict) or not isinstance(
        after_servers.get(_TARGET_SERVER_NAME), dict
    ):
        raise AppError(
            "invalid_client_config",
            f"更新後的 Codex 設定缺少目標 `{_TARGET_SERVER_NAME}` 條目：{target}",
        )


def _apply_codex_toml(target: Path, command: str, args: list[str]) -> Path | None:
    try:
        source_path = target.resolve(strict=False) if target.is_symlink() else target
        source_exists = source_path.exists()
    except OSError as exc:
        raise AppError("client_config_io_failed", f"無法讀取 Codex 設定檔：{target}") from exc
    try:
        existing_text = source_path.read_text(encoding="utf-8-sig") if source_exists else ""
    except (OSError, UnicodeError) as exc:
        raise AppError("client_config_io_failed", f"無法讀取 Codex 設定檔：{target}") from exc

    if existing_text.strip():
        try:
            before_semantic = tomllib.loads(existing_text)
        except tomllib.TOMLDecodeError as exc:
            raise AppError(
                "invalid_client_config",
                f"現有 Codex 設定檔不是合法的 TOML：{target}",
            ) from exc
    else:
        before_semantic = {}

    try:
        doc = tomlkit.parse(existing_text) if existing_text.strip() else tomlkit.document()
    except Exception as exc:
        raise AppError(
            "invalid_client_config",
            f"現有 Codex 設定檔不是合法的 TOML：{target}",
        ) from exc

    servers = doc.get("mcp_servers")
    if servers is not None and not isinstance(servers, dict):
        raise AppError("invalid_client_config", f"`mcp_servers` 欄位格式不正確：{target}")

    was_inline = isinstance(servers, InlineTable)
    if was_inline:
        converted = _inline_table_to_table(servers)
        doc["mcp_servers"] = converted
        servers = converted

    existing_entry = servers.get(_TARGET_SERVER_NAME) if isinstance(servers, dict) else None
    _ensure_compatible_existing_entry(existing_entry, target)
    expected_args = list(args)
    if isinstance(existing_entry, dict):
        expected_args = _merge_serve_args(args, existing_entry.get("args"))
        try:
            existing_entry["command"] = command
            existing_entry["args"] = expected_args
            updated = tomlkit.dumps(doc)
        except Exception as exc:
            raise AppError(
                "invalid_client_config",
                f"無法序列化 Codex 設定檔：{target}",
            ) from exc
    elif was_inline and isinstance(servers, dict):
        entry = tomlkit.table()
        entry["command"] = command
        entry["args"] = expected_args
        try:
            servers[_TARGET_SERVER_NAME] = entry
            updated = tomlkit.dumps(doc)
        except Exception as exc:
            raise AppError(
                "invalid_client_config",
                f"無法序列化 Codex 設定檔：{target}",
            ) from exc
    else:
        updated = _append_codex_snippet(
            existing_text,
            _codex_target_snippet(command, expected_args),
        )

    try:
        after_semantic = tomllib.loads(updated)
    except tomllib.TOMLDecodeError as exc:
        raise AppError("invalid_client_config", f"產生的 Codex TOML 驗證失敗：{exc}") from exc

    _validate_codex_semantic_preservation(before_semantic, after_semantic, target=target)
    after_entry = after_semantic["mcp_servers"][_TARGET_SERVER_NAME]
    if after_entry.get("command") != command or after_entry.get("args") != expected_args:
        raise AppError(
            "invalid_client_config",
            f"更新後的 Codex 目標設定與預期不符，已中止寫入：{target}",
        )

    return _atomic_write_text_with_backup(target, updated, client_name="codex")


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
    try:
        source_path = target.resolve(strict=False) if target.is_symlink() else target
        source_exists = source_path.exists()
    except OSError as exc:
        raise AppError(
            "client_config_io_failed",
            f"無法讀取用戶端設定檔：{target}",
        ) from exc
    if source_exists:
        try:
            raw_text = source_path.read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeError) as exc:
            raise AppError(
                "client_config_io_failed",
                f"無法讀取用戶端設定檔：{target}",
            ) from exc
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
    _ensure_compatible_existing_entry(existing_entry, target)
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
        target,
        json.dumps(existing, indent=2, ensure_ascii=False) + "\n",
        client_name=client,
    )
    result["applied"] = True
    result["backup_path"] = str(backup_path) if backup_path else None
    return result


def read_bundled_skill_markdown() -> str:
    """Load the bundled `SKILL.md` guide from package resources or source checkout."""
    import importlib.resources

    candidates: list[Any] = []
    try:
        candidates.append(
            importlib.resources.files("cityu_tronclass_mcp").joinpath("resources/SKILL.md")
        )
    except FileNotFoundError:
        pass
    except UnicodeError as exc:
        raise AppError(
            "skill_export_io_failed",
            "內建的 SKILL.md 不是有效的 UTF-8 文字。",
            hint="請重新安裝 CityU-Tronclass-MCP 套件。",
        ) from exc
    except OSError as exc:
        raise AppError(
            "skill_export_io_failed",
            "無法讀取內建的 SKILL.md 資源檔案。",
            hint="請確認套件檔案完整且可讀取，或重新安裝 CityU-Tronclass-MCP。",
        ) from exc
    repo_fallback = Path(__file__).resolve().parents[2] / "skills" / "cityu-tronclass" / "SKILL.md"
    candidates.append(repo_fallback)

    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
            return candidate.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except UnicodeError as exc:
            raise AppError(
                "skill_export_io_failed",
                "內建的 SKILL.md 不是有效的 UTF-8 文字。",
                hint="請重新安裝 CityU-Tronclass-MCP 套件。",
            ) from exc
        except OSError as exc:
            raise AppError(
                "skill_export_io_failed",
                "無法讀取內建的 SKILL.md 資源檔案。",
                hint="請確認套件檔案完整且可讀取，或重新安裝 CityU-Tronclass-MCP。",
            ) from exc

    raise AppError(
        "skill_not_found",
        "找不到內建的 SKILL.md 資源檔案。",
    )
