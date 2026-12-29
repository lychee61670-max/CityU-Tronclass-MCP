"""Cross-platform discovery, CLI commands, and version consistency tests."""

from __future__ import annotations

import json
import sys
import threading
import tomllib
from pathlib import Path

import httpx
import pytest

import cityu_tronclass_mcp
from cityu_tronclass_mcp import browser_login, cli, clients, config, diagnostics, ics_export
from cityu_tronclass_mcp.vault import SessionVault


def test_version_matches_pyproject() -> None:
    pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    version = data["project"]["version"]
    assert cityu_tronclass_mcp.__version__ == version

    root = pyproject_path.parent
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    assert f"image: cityu-tronclass-mcp:{version}" in compose

    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    locked_versions = [
        package["version"]
        for package in lock.get("package", [])
        if package.get("name") == "cityu-tronclass-mcp"
    ]
    assert locked_versions == [version]

    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{version}]" in changelog


def test_find_system_browser_cross_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # macOS .app bundle resolution
    app_bundle = tmp_path / "Applications" / "Microsoft Edge.app"
    exe_file = app_bundle / "Contents" / "MacOS" / "Microsoft Edge"
    exe_file.parent.mkdir(parents=True)
    exe_file.write_text("#!/bin/sh\n", encoding="utf-8")

    monkeypatch.setattr(browser_login.sys, "platform", "darwin")
    assert browser_login.find_system_browser(str(app_bundle)) == exe_file

    # Linux PATH resolution
    linux_chrome = tmp_path / "bin" / "google-chrome"
    linux_chrome.parent.mkdir(parents=True)
    linux_chrome.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(browser_login.sys, "platform", "linux")
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_BROWSER", raising=False)
    monkeypatch.setattr(
        browser_login.shutil,
        "which",
        lambda name: str(linux_chrome) if name == "google-chrome" else None,
    )
    assert browser_login.find_system_browser() == linux_chrome


def test_linux_config_paths_and_posix_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clients.sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-cfg"))
    assert clients._client_config_path("claude-desktop") == (
        tmp_path / "xdg-cfg" / "Claude" / "claude_desktop_config.json"
    )

    monkeypatch.setenv("XDG_DOWNLOAD_DIR", str(tmp_path / "dl"))
    assert (tmp_path / "dl").resolve() in ics_export.get_allowed_export_roots()

    # Verify POSIX chmod branch executes cleanly via monkeypatch
    chmod_calls: list[tuple[Path, int]] = []
    monkeypatch.setattr("cityu_tronclass_mcp.vault.sys.platform", "linux")
    monkeypatch.setattr("cityu_tronclass_mcp.vault.os.chmod", lambda p, mode: chmod_calls.append((Path(p), mode)))
    target = tmp_path / "secret.key"
    target.write_text("k", encoding="utf-8")
    SessionVault._restrict_path_permissions(tmp_path)
    SessionVault._restrict_path_permissions(target)
    assert chmod_calls == [(tmp_path, 0o700), (target, 0o600)]


def test_windows_acl_uses_real_popen_when_tests_patch_global_popen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    class FakeAclProcess:
        returncode = 0

        def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
            return b"", b""

    class BrokenPopen:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("global subprocess.Popen monkeypatch leaked into ACL setup")

    def fake_original_popen(args: list[str], **_kwargs: object) -> FakeAclProcess:
        calls.append(list(args))
        return FakeAclProcess()

    monkeypatch.setattr(config.sys, "platform", "win32")
    monkeypatch.setenv("USERNAME", "tester")
    monkeypatch.setattr(config, "windows_system_tool", lambda name: str(tmp_path / name))
    monkeypatch.setenv("USERDOMAIN", "TESTDOMAIN")
    monkeypatch.setattr(config, "_ORIGINAL_SUBPROCESS_POPEN", fake_original_popen)
    monkeypatch.setattr(config.subprocess, "Popen", BrokenPopen)

    ok = config._apply_owner_only_permissions(
        tmp_path,
        applied_dirs=set(),
        lock=threading.Lock(),
        subprocess_module=config.subprocess,
    )

    assert ok is True
    assert len(calls) == 1
    assert calls[0][0] == str(tmp_path / "icacls.exe")
    assert calls[0][1] == str(tmp_path.resolve())


def test_diagnostics_doctor_check_update_and_cli(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    doc = diagnostics.run_doctor()
    assert doc["ok"] is True
    assert doc["version"] == cityu_tronclass_mcp.__version__
    assert doc["tls"]["ok"] is True

    def gh_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "tag_name": "v9.9.9",
                "html_url": "https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases/tag/v9.9.9",
                "published_at": "2026-12-18T00:00:00Z",
            },
        )

    upd = diagnostics.check_latest_release(
        current_version="0.4.0",
        transport=httpx.MockTransport(gh_handler),
    )
    assert upd["update_available"] is True
    assert upd["latest_version"] == "9.9.9"

    # Exercise CLI doctor and library/registry commands via mocks
    monkeypatch.setattr(cli, "search_library_catalog", lambda q, **kw: {"ok": True, "query": q, **kw})
    monkeypatch.setattr(cli, "list_registry_forms", lambda keyword="": {"ok": True, "keyword": keyword})
    monkeypatch.setattr(cli, "check_latest_release", lambda: upd)

    assert cli.main(["doctor"]) == 0
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["ok"] is True

    assert cli.main(["library", "search", "python", "--scope", "books", "--limit", "3"]) == 0
    lib_out = json.loads(capsys.readouterr().out)
    assert lib_out == {"ok": True, "query": "python", "scope": "books", "limit": 3, "offset": 0}

    assert cli.main(["registry", "forms", "--keyword", "緩考"]) == 0
    reg_out = json.loads(capsys.readouterr().out)
    assert reg_out == {"ok": True, "keyword": "緩考"}

    assert cli.main(["check-update"]) == 0
    upd_out = json.loads(capsys.readouterr().out)
    assert upd_out["update_available"] is True
    assert sys.version_info >= (3, 11)
