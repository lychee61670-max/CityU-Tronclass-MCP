"""Offline CI guard checks use synthetic audit events, never remote sockets."""

from __future__ import annotations

import os
import runpy
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_GUARD = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "ci_offline.py"))
_INET = SimpleNamespace(family=socket.AF_INET)


@pytest.mark.parametrize(
    ("event", "args"),
    [
        ("socket.connect", (_INET, ("192.0.2.1", 443))),
        ("socket.bind", (_INET, ("0.0.0.0", 80))),
        ("socket.sendto", (_INET, ("example.invalid", 80))),
        ("socket.sendmsg", (_INET, ("2001:db8::1", 443, 0, 0))),
        ("socket.getaddrinfo", (b"example.invalid", 443, 0, 0, 0)),
        ("socket.gethostbyname", ("not-localhost",)),
        ("socket.gethostbyaddr", ("2001:db8::1",)),
        ("socket.getnameinfo", (("192.0.2.1", 0),)),
    ],
)
def test_denials_record_only_event_type_and_fail_even_if_caught(tmp_path, event, args):
    env = {"CITYU_CI_OFFLINE": "1"}
    verify = _GUARD["prepare"](tmp_path, env)
    with pytest.raises(PermissionError):
        _GUARD["check_socket"](event, args, tmp_path / "guard")
    assert (tmp_path / "guard" / "denied").read_text("ascii").splitlines() == [event]
    with pytest.raises(RuntimeError, match="blocked"):
        verify(1)


def test_loopback_and_local_ipc_are_allowed(tmp_path):
    check = _GUARD["check_socket"]
    for host in ("localhost", "127.0.0.1", "::1", "::ffff:127.0.0.1", b"127.0.0.2"):
        check("socket.getaddrinfo", (host, 443, 0, 0, 0), tmp_path)
        check("socket.connect", (_INET, (host, 443)), tmp_path)
    if hasattr(socket, "AF_UNIX"):
        check("socket.connect", (SimpleNamespace(family=socket.AF_UNIX), "local.sock"), tmp_path)
    assert not (tmp_path / "denied").exists()


def test_guard_requires_explicit_opt_in_and_verified_start(tmp_path):
    with pytest.raises(RuntimeError, match="opt-in"):
        _GUARD["prepare"](tmp_path, {})
    assert not (tmp_path / "guard").exists()
    env = {"CITYU_CI_OFFLINE": "1", "CITYU_TRONCLASS_MCP_HOME": "unused"}
    verify = _GUARD["prepare"](tmp_path, env)
    assert env["CITYU_TRONCLASS_MCP_HOME"] == str(tmp_path / "mcp_home")
    assert env["CITYU_TRONCLASS_MCP_DISABLE_KEYRING"] == "1"
    assert env["PYTHON_KEYRING_BACKEND"] == "keyring.backends.null.Keyring"
    with pytest.raises(RuntimeError, match="did not start"):
        verify(1)


def test_child_guard_survives_explicit_pythonpath(tmp_path):
    env = os.environ.copy()
    if env.get("CITYU_CI_OFFLINE") == "1":
        # Mirror tests that replace PYTHONPATH before starting their own child.
        env["PYTHONPATH"] = str(tmp_path / "explicit-path")
        verify = None
    else:
        env["CITYU_CI_OFFLINE"] = "1"
        verify = _GUARD["prepare"](tmp_path, env)
    child = """
import os, sys
assert sys.modules['sitecustomize']._local('::1')
assert os.environ['CITYU_TRONCLASS_MCP_DISABLE_KEYRING'] == '1'
assert os.environ['PYTHON_KEYRING_BACKEND'] == 'keyring.backends.null.Keyring'
"""
    subprocess.run([sys.executable, "-B", "-c", child], cwd=tmp_path, env=env, timeout=15, check=True)
    if verify is not None:
        verify(1)
