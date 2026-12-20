"""Regression tests for Issue #13 P2-06 (CLI file I/O, client snippets, debug scrubbing)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from cityu_tronclass_mcp import cli, clients
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.errors import AppError


def _assert_cli_io_error(
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    *,
    expected_code: str,
) -> dict[str, object]:
    capsys.readouterr()
    assert cli.main(argv) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    payload = json.loads(captured.err)
    assert payload["ok"] is False
    assert payload["error"]["code"] == expected_code
    return payload


def test_build_client_snippet_emits_valid_toml_for_non_bmp_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    command = "/Applications/城市大學😀/cityu-tronclass-mcp"
    args = ["-m", "cityu_tronclass_mcp", "serve"]
    monkeypatch.setattr(clients, "_resolve_server_command", lambda: (command, args))

    snippet = clients.build_client_snippet("codex")

    assert r"\ud83d" not in snippet["codex_toml"]
    parsed = tomllib.loads(snippet["codex_toml"])
    entry = parsed["mcp_servers"]["cityu-tronclass"]
    assert entry["command"] == command
    assert entry["args"] == args
    assert snippet["config"]["mcpServers"]["cityu-tronclass"] == {
        "command": command,
        "args": args,
    }

    target = tmp_path / "config.toml"
    clients.connect_client("codex", apply=True, config_path_override=target)
    applied = tomllib.loads(target.read_text(encoding="utf-8"))
    assert applied["mcp_servers"]["cityu-tronclass"]["command"] == command


@pytest.mark.parametrize(
    ("runner", "args"),
    [
        ("uvx", ["cityu-mcp"]),
        ("uv", ["tool", "run", "cityu-mcp"]),
        ("python", ["-m", "cityu_tronclass_mcp", "serve"]),
    ],
)
def test_existing_entry_recognizes_cityu_mcp_alias(
    tmp_path: Path,
    runner: str,
    args: list[str],
) -> None:
    target = tmp_path / f"config-{runner}.json"
    target.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "cityu-tronclass": {
                        "command": runner,
                        "args": args,
                        "env": {"CUSTOM_FLAG": "keep"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    result = clients.connect_client("cursor", apply=True, config_path_override=target)

    assert result["applied"] is True
    updated = json.loads(target.read_text(encoding="utf-8"))
    entry = updated["mcpServers"]["cityu-tronclass"]
    assert entry["env"] == {"CUSTOM_FLAG": "keep"}


def test_existing_entry_still_rejects_other_runner_targets(tmp_path: Path) -> None:
    target = tmp_path / "conflict.json"
    target.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "cityu-tronclass": {
                        "command": "uvx",
                        "args": ["cityu-other"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(AppError) as exc_info:
        clients.connect_client("cursor", apply=True, config_path_override=target)

    assert exc_info.value.code == "client_config_conflict"


def test_import_session_wraps_bad_encoding_and_io_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE", "test-passphrase")
    invalid_utf8 = tmp_path / "invalid-utf8.bundle"
    invalid_utf8.write_bytes(b"\xff\xfe\x80")

    payload = _assert_cli_io_error(
        capsys,
        ["import-session", "--in", str(invalid_utf8)],
        expected_code="session_import_io_failed",
    )
    assert payload["error"]["details"]["path"] == str(invalid_utf8)

    missing = tmp_path / "missing.bundle"
    _assert_cli_io_error(
        capsys,
        ["import-session", "--in", str(missing)],
        expected_code="session_import_io_failed",
    )

    denied = tmp_path / "denied.bundle"
    denied.write_text("{}", encoding="utf-8")
    original_read_text = Path.read_text

    def guarded_read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self.name == "denied.bundle":
            raise PermissionError("denied")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded_read_text)
    _assert_cli_io_error(
        capsys,
        ["import-session", "--in", str(denied)],
        expected_code="session_import_io_failed",
    )


def test_probe_wraps_write_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "run_probe", lambda _client: {"ok": True, "summary": {}})
    directory_target = tmp_path / "probe-dir"
    directory_target.mkdir()

    _assert_cli_io_error(
        capsys,
        ["probe", "--out", str(directory_target)],
        expected_code="probe_output_io_failed",
    )

    denied_target = tmp_path / "probe-denied.json"
    original_write_text = Path.write_text

    def guarded_write_text(self: Path, *args: object, **kwargs: object) -> int:
        if self == denied_target.resolve():
            raise PermissionError("denied")
        return original_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", guarded_write_text)
    _assert_cli_io_error(
        capsys,
        ["probe", "--out", str(denied_target)],
        expected_code="probe_output_io_failed",
    )


def test_export_session_wraps_write_errors_and_cleans_temp_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE", "test-passphrase")
    monkeypatch.setattr(cli, "export_portable_session", lambda _vault, _pass: "bundle")
    directory_target = tmp_path / "session-dir"
    directory_target.mkdir()

    _assert_cli_io_error(
        capsys,
        ["export-session", "--out", str(directory_target)],
        expected_code="session_export_io_failed",
    )
    assert not list(directory_target.parent.glob(".tmp-*.part"))

    monkeypatch.setattr(cli, "export_portable_session", lambda _vault, _pass: "bad\ud800")
    target = tmp_path / "bad-encoding.bundle"
    _assert_cli_io_error(
        capsys,
        ["export-session", "--out", str(target)],
        expected_code="session_export_io_failed",
    )
    assert not target.exists()
    assert not list(tmp_path.glob(".tmp-*.part"))


def test_skill_export_wraps_read_and_write_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "SKILL.md"

    def bad_encoding() -> str:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(cli, "read_bundled_skill_markdown", bad_encoding)
    _assert_cli_io_error(
        capsys,
        ["skill", "export", "--out", str(target)],
        expected_code="skill_export_io_failed",
    )

    def permission_denied() -> str:
        raise PermissionError("denied")

    monkeypatch.setattr(cli, "read_bundled_skill_markdown", permission_denied)
    _assert_cli_io_error(
        capsys,
        ["skill", "export", "--out", str(target)],
        expected_code="skill_export_io_failed",
    )

    monkeypatch.setattr(cli, "read_bundled_skill_markdown", lambda: "# Skill\n")
    directory_target = tmp_path / "skill-dir"
    directory_target.mkdir()
    _assert_cli_io_error(
        capsys,
        ["skill", "export", "--out", str(directory_target)],
        expected_code="skill_export_io_failed",
    )


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("access_token=access-secret", "access-secret"),
        ("client_secret='client secret value'", "client secret value"),
        ("vault_key: vault-secret", "vault-secret"),
        ("cookie_header=session=cookie-secret; csrf=csrf-secret", "cookie-secret"),
        ("cookie_header=session=cookie-secret; csrf=csrf-secret", "csrf-secret"),
        ('{"access_token": "json-access-secret"}', "json-access-secret"),
        ('{"client_secret": "json-client-secret"}', "json-client-secret"),
        ('{"vault_key": "json-vault-secret"}', "json-vault-secret"),
        ('{"cookie_header": "session=json-cookie-secret"}', "json-cookie-secret"),
        ("X-Access-Token: header-secret", "header-secret"),
        ("x-api-client-secret=api-secret", "api-secret"),
        ("CITYU_TRONCLASS_MCP_VAULT_KEY=env-secret", "env-secret"),
        ("url_sig=url-signature-secret", "url-signature-secret"),
    ],
)
def test_debug_scrubber_redacts_prefixed_sensitive_keys(line: str, secret: str) -> None:
    scrubbed = server_mod._scrub_debug_text(line)
    assert secret not in scrubbed
    assert "<redacted>" in scrubbed


def test_debug_scrubber_keeps_existing_coverage_and_unrelated_words() -> None:
    text = "\n".join(
        [
            "Authorization: Bearer bearer-secret",
            "token=legacy-token-secret password: legacy-password-secret",
            "https://127.0.0.1:8765/downloads/legacy-ticket-secret",
            "design=keep-visible signal=also-visible",
        ]
    )
    scrubbed = server_mod._scrub_debug_text(text)
    for secret in (
        "bearer-secret",
        "legacy-token-secret",
        "legacy-password-secret",
        "legacy-ticket-secret",
    ):
        assert secret not in scrubbed
    assert "design=keep-visible" in scrubbed
    assert "signal=also-visible" in scrubbed
