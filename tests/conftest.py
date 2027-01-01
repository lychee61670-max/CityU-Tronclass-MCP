"""Pytest fixtures ensuring tests never touch user AppData or OS keyring."""

from __future__ import annotations

import os
import runpy
import tempfile
from pathlib import Path

import pytest

_verify_offline = None
if os.environ.get("CITYU_CI_OFFLINE") == "1":
    _ci_home = tempfile.TemporaryDirectory(prefix="cityu-test-ci-")
    _guard = Path(__file__).resolve().parents[1] / "scripts" / "ci_offline.py"
    _verify_offline = runpy.run_path(str(_guard))["prepare"](
        Path(_ci_home.name), os.environ, guard_parent=True
    )


def pytest_sessionfinish(session: pytest.Session) -> None:
    if _verify_offline is not None:
        try:
            _verify_offline(1)
        except RuntimeError as exc:
            # A network error may have been caught by the application.
            pytest.exit(str(exc), returncode=pytest.ExitCode.TESTS_FAILED)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from cityu_tronclass_mcp.http_client import reset_shared_rate_limiters

    home = tmp_path / "mcp_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_HOME", str(home))
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", "1")
    monkeypatch.setattr("cityu_tronclass_mcp.http_client._default_sleep", lambda _delay: None)
    reset_shared_rate_limiters()
    return home
