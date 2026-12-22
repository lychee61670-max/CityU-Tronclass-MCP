"""Runtime regression tests for Issue #16 SRV-06/07/09 and NET-08."""

from __future__ import annotations

import builtins
import json
import socket
import threading
from pathlib import Path
from typing import Any

import pytest

from cityu_tronclass_mcp import cli, config, download_links, setup_web
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.vault import SessionVault


def _raw_get(port: int, target: str) -> bytes:
    request = (
        f"GET {target} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
        sock.sendall(request)
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    return b"".join(chunks)


def _status_code(raw: bytes) -> int:
    parts = raw.split(b"\r\n", 1)[0].split()
    return int(parts[1]) if len(parts) >= 2 else 0


def test_srv06_setup_port_is_bounded_without_overflow(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for bad_port in ("-1", "65536", "999999999999999999999999999999"):
        rc = cli.main(["setup", "--port", bad_port, "--no-browser"])
        assert rc == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "OverflowError" not in captured.err
        assert json.loads(captured.err)["error"]["code"] == "invalid_port"

    seen_ports: list[int] = []
    monkeypatch.setattr(
        cli,
        "run_setup_server",
        lambda **kwargs: seen_ports.append(kwargs["port"]),
    )
    for good_port in (0, 65535):
        assert cli.main(["setup", "--port", str(good_port), "--no-browser"]) == 0
    assert seen_ports == [0, 65535]

    # The direct setup server builder is also bounded and raises a controlled error.
    vault = SessionVault(config.resolve_paths())
    for bad_port in (-1, 65536):
        with pytest.raises(AppError) as exc_info:
            setup_web._make_setup_server(vault=vault, port=bad_port)
        assert exc_info.value.code == "invalid_port"

    # Serve keeps its existing streamable-http 1..65535 validation.
    for bad_port in ("0", "65536"):
        assert cli.main(["serve", "--transport", "streamable-http", "--port", bad_port]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert json.loads(captured.err)["error"]["code"] == "invalid_port"


def test_srv07_cookie_stdin_decode_and_io_errors_become_app_errors(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class FailingStdin:
        def __init__(self, exc: BaseException) -> None:
            self.exc = exc

        def read(self) -> str:
            raise self.exc

    errors: list[BaseException] = [
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
        OSError("stdin unavailable"),
    ]
    for error in errors:
        monkeypatch.setattr(cli.sys, "stdin", FailingStdin(error))
        rc = cli.main(["login", "--cookie-stdin"])
        assert rc == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Traceback" not in captured.err
        assert json.loads(captured.err)["error"]["code"] == "login_stdin_io_failed"


def test_srv07_getpass_cancellation_returns_one_and_preserves_prompt_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bundle_file = tmp_path / "session.bundle"
    bundle_file.write_text("{}", encoding="utf-8")
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE", raising=False)

    invocations = [
        ["login", "--legacy-password", "--username", "B22000000"],
        ["export-session", "--out", "-"],
        ["import-session", "--in", str(bundle_file)],
    ]
    for exc_type in (EOFError, KeyboardInterrupt):
        for argv in invocations:
            def _cancel(_prompt: str, _exc_type: type[BaseException] = exc_type) -> str:
                raise _exc_type("cancelled")

            monkeypatch.setattr(cli.getpass, "getpass", _cancel)
            rc = cli.main(argv)
            assert rc == 1
            captured = capsys.readouterr()
            assert captured.out == ""
            assert "已取消" in captured.err
            assert "Traceback" not in captured.err

    # Existing _prompt_stderr cancellation path for the legacy-login confirmation remains intact.
    monkeypatch.setattr(
        builtins,
        "input",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(EOFError()),
    )
    assert cli.main(["login"]) == 1
    captured = capsys.readouterr()
    assert "已取消" in captured.err
    assert "Traceback" not in captured.err


def test_srv09_public_cli_commands_skip_storage_and_storage_errors_are_controlled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home_as_file = tmp_path / "home-is-a-file"
    home_as_file.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_HOME", str(home_as_file))

    real_session_vault = cli.SessionVault
    real_auth = cli.KeycloakCasAuth
    monkeypatch.setattr(
        cli,
        "SessionVault",
        lambda *_args, **_kwargs: pytest.fail("public CLI command created a SessionVault"),
    )
    monkeypatch.setattr(
        cli,
        "KeycloakCasAuth",
        lambda *_args, **_kwargs: pytest.fail("public CLI command created auth state"),
    )
    monkeypatch.setattr(cli, "fetch_calendar_index", lambda: {"ok": True, "calendars": []})
    monkeypatch.setattr(cli, "get_library_hours", lambda: {"ok": True, "branches": []})
    monkeypatch.setattr(cli, "list_registry_forms", lambda **_kwargs: {"ok": True, "forms": []})
    monkeypatch.setattr(cli, "check_latest_release", lambda: {"ok": True, "update_available": False})
    monkeypatch.setattr(cli, "read_bundled_skill_markdown", lambda: "# skill\n")

    public_commands: list[list[str]] = [
        ["calendar", "list"],
        ["library", "hours"],
        ["registry", "forms"],
        ["check-update"],
        ["skill", "export", "--out", "-"],
        ["connect", "cursor"],
    ]
    for argv in public_commands:
        assert cli.main(argv) == 0
        captured = capsys.readouterr()
        assert captured.out.strip()
        assert "Traceback" not in captured.err

    # Commands that actually need storage receive a controlled AppError (exit 1, JSON on stderr).
    with pytest.raises(AppError) as resolve_exc:
        config.resolve_paths()
    assert resolve_exc.value.code == "local_storage_unavailable"

    monkeypatch.setattr(cli, "SessionVault", real_session_vault)
    monkeypatch.setattr(cli, "KeycloakCasAuth", real_auth)
    assert cli.main(["status"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    assert json.loads(captured.err)["error"]["code"] == "local_storage_unavailable"

    # Storage is validated before auth prompts/calls or passphrase input.
    def _unexpected(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("storage precheck must run before auth/passphrase input")

    monkeypatch.setattr(cli, "KeycloakCasAuth", _unexpected)
    monkeypatch.setattr(cli, "_prompt_secret", _unexpected)
    assert cli.main(["login", "--cookie-stdin"]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.err)["error"]["code"] == "local_storage_unavailable"
    assert cli.main(["export-session"]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.err)["error"]["code"] == "local_storage_unavailable"

    # A simulated permission failure while creating the storage directories is also wrapped.
    unwritable_home = tmp_path / "unwritable-home"
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_HOME", str(unwritable_home))
    original_mkdir = Path.mkdir

    def guarded_mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == unwritable_home / "data":
            raise PermissionError("read-only filesystem")
        original_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(config.Path, "mkdir", guarded_mkdir)
    with pytest.raises(AppError) as permission_exc:
        config.resolve_paths()
    assert permission_exc.value.code == "local_storage_unavailable"


@pytest.mark.parametrize(
    "bad_origin",
    [
        "http://user@127.0.0.1:9000",
        "http://user:pass@127.0.0.1:9000",
        "http://@127.0.0.1:9000",
        "http://127.0.0.1:9000/evil",
        "http://127.0.0.1:9000//",
        "http://127.0.0.1:9000/;x=1",
        "http://127.0.0.1:9000?x=1",
        "http://127.0.0.1:9000#fragment",
        "http://[invalid",
    ],
)
def test_net08_origin_header_rejects_userinfo_path_params_query_fragment(
    bad_origin: str,
) -> None:
    assert (
        setup_web._validate_local_headers(
            "127.0.0.1:9000",
            bad_origin,
            expected_port=9000,
            require_origin_match=True,
        )
        is False
    )


def test_net08_origin_header_still_accepts_clean_loopback_origins() -> None:
    assert setup_web._validate_local_headers(
        "127.0.0.1:9000",
        "http://127.0.0.1:9000",
        expected_port=9000,
        require_origin_match=True,
    )
    assert setup_web._validate_local_headers(
        "localhost:9000",
        "http://localhost:9000/",
        expected_port=9000,
        require_origin_match=True,
    )


def test_net08_malformed_get_target_returns_400_in_setup_and_download_servers(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    setup_server = setup_web._make_setup_server(vault=vault, port=0)
    setup_thread = threading.Thread(target=setup_server.serve_forever, daemon=True)
    setup_thread.start()
    try:
        setup_raw = _raw_get(int(setup_server.server_address[1]), "http://[::1")
        assert _status_code(setup_raw) == 400
        assert setup_raw
    finally:
        setup_server.shutdown()
        setup_server.server_close()
        setup_thread.join(timeout=5.0)

    broker = download_links.DownloadLinkBroker(
        vault,
        http_client=object(),  # malformed target must be rejected before any client use
        tronclass=object(),
        cache_dir=config.resolve_paths().cache_dir,
        allow_local_server=True,
    )
    try:
        broker._ensure_base_url()
        local_server = broker._local_server
        assert local_server is not None
        download_raw = _raw_get(int(local_server.server_address[1]), "http://[::1")
        assert _status_code(download_raw) == 400
        assert b"bad_request" in download_raw
    finally:
        broker.close()


@pytest.mark.parametrize(
    ("exc_type", "fault_at"),
    [
        (BrokenPipeError, "write"),
        (ConnectionResetError, "end_headers"),
    ],
)
def test_net08_setup_web_send_json_suppresses_peer_disconnects(
    isolated_env: Path,
    exc_type: type[OSError],
    fault_at: str,
) -> None:
    server = setup_web._make_setup_server(vault=SessionVault(config.resolve_paths()), port=0)
    handler_cls = server.RequestHandlerClass
    server.server_close()

    handler = handler_cls.__new__(handler_cls)
    handler.send_response = lambda _code: None
    handler.send_header = lambda _name, _value: None

    def _raise_disconnect(*_args: Any, _exc_type: type[OSError] = exc_type, **_kwargs: Any) -> None:
        raise _exc_type("peer disconnected")

    if fault_at == "end_headers":
        handler.end_headers = _raise_disconnect
    else:
        handler.end_headers = lambda: None

    class FaultyWriter:
        def write(self, _data: bytes) -> None:
            if fault_at == "write":
                raise exc_type("peer disconnected")

    handler.wfile = FaultyWriter()
    handler.close_connection = False
    handler._send_json({"ok": False})
    assert handler.close_connection is True
