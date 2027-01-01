"""Opt-in CPython runtime checks for the repository's offline CI tests.

Loaded before application imports by tests/conftest.py. Only a temporary
copy is installed as sitecustomize for child interpreters. Package installation
and dependency auditing run separately. This is not a native process sandbox.
"""

from __future__ import annotations

import ipaddress
import os
import shutil
import socket
import sys
from collections.abc import Callable, MutableMapping
from pathlib import Path
from typing import Any

_SOCKET_EVENTS = {"socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"}
_DNS_EVENTS = {
    "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo",
}


def _local(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="replace")
    if not isinstance(host, str):
        return False
    if host.lower() == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def check_socket(event: str, args: tuple[Any, ...], directory: Path) -> None:
    if event in _SOCKET_EVENTS:
        sock, address = args
        if hasattr(socket, "AF_UNIX") and sock.family == socket.AF_UNIX:
            return
        if event == "socket.sendmsg" and address is None:
            return  # The connected peer has already been checked.
    elif event in _DNS_EVENTS:
        address = args[0]
        if event == "socket.getaddrinfo" and address is None:
            return  # Passive lookup without a destination.
    else:
        return
    host = address[0] if isinstance(address, tuple) and address else address
    if not _local(host):
        # Do not log destinations, arguments, or any other request data.
        with (directory / "denied").open("a", encoding="ascii") as stream:
            stream.write(event + "\n")
        raise PermissionError("CI permits only local sockets")


def _install(directory: Path) -> None:
    def guard(event: str, args: tuple[Any, ...]) -> None:
        if event.startswith("socket."):
            check_socket(event, args, directory)
        elif event == "subprocess.Popen" and args[3] is not None:
            # Several cross-process tests set PYTHONPATH to src explicitly.
            # Preserve their source path and isolated test vault.
            env = args[3]
            paths = env.get("PYTHONPATH", "").split(os.pathsep)
            env["PYTHONPATH"] = os.pathsep.join(
                [str(directory), *(p for p in paths if p and p != str(directory))]
            )
            env["CITYU_CI_OFFLINE"] = "1"
            env["CITYU_TRONCLASS_MCP_HOME"] = os.environ["CITYU_TRONCLASS_MCP_HOME"]
            env["CITYU_TRONCLASS_MCP_DISABLE_KEYRING"] = "1"
            env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
            env["PYTHONNOUSERSITE"] = "1"

    sys.addaudithook(guard)
    with (directory / "started").open("ab") as marker:
        marker.write(b".")


def prepare(
    root: Path, env: MutableMapping[str, str], *, guard_parent: bool = False,
) -> Callable[[int], None]:
    """Isolate application data for a test session or installed-CLI smoke run."""
    if env.get("CITYU_CI_OFFLINE") != "1":
        raise RuntimeError("CI offline checks require explicit opt-in")
    directory = root / "guard"
    directory.mkdir(mode=0o700)
    shutil.copyfile(__file__, directory / "sitecustomize.py")
    home = root / "home"
    vault = root / "mcp_home"
    for path in (home, vault, home / "Downloads"):
        path.mkdir(mode=0o700, exist_ok=True)
    for name in list(env):
        if name.startswith("CITYU_TRONCLASS_MCP_"):
            del env[name]
    env.update(
        HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home), APPDATA=str(home),
        XDG_CONFIG_HOME=str(home), XDG_CACHE_HOME=str(home), XDG_DATA_HOME=str(home),
        CITYU_TRONCLASS_MCP_HOME=str(vault), CITYU_TRONCLASS_MCP_DISABLE_KEYRING="1",
        PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring", PYTHONNOUSERSITE="1",
        PYTHONPATH=str(directory),
    )
    if guard_parent:
        _install(directory)

    def verify(minimum: int) -> None:
        if (directory / "denied").exists():
            raise RuntimeError("CI blocked an external network attempt")
        started = directory / "started"
        if not started.is_file() or started.stat().st_size < minimum:
            raise RuntimeError("CI network guard did not start in all required processes")

    return verify


if __name__ == "sitecustomize":
    try:
        _install(Path(__file__).resolve().parent)
    except Exception as exc:
        # site.py ignores ordinary sitecustomize exceptions. Stop instead.
        raise SystemExit("Could not activate the CI network guard") from exc
