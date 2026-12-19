"""Pytest fixtures ensuring tests never touch user AppData or OS keyring."""

from __future__ import annotations

from pathlib import Path

import pytest

from cityu_tronclass_mcp.http_client import reset_shared_rate_limiters


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "mcp_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_HOME", str(home))
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", "1")
    monkeypatch.setattr("cityu_tronclass_mcp.http_client._default_sleep", lambda _delay: None)
    reset_shared_rate_limiters()
    return home
