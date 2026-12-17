"""Pytest fixtures ensuring tests never touch user AppData or OS keyring."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "mcp_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_HOME", str(home))
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", "1")
    return home
