"""Regression tests for bundled SKILL.md package-resource I/O errors."""

from __future__ import annotations

import importlib.resources
import json
from pathlib import Path
from typing import Any

import pytest

from cityu_tronclass_mcp import cli, clients
from cityu_tronclass_mcp.errors import AppError


class _FakeResource:
    def __init__(
        self,
        *,
        content: str = "",
        is_file_result: bool = True,
        is_file_error: BaseException | None = None,
        read_error: BaseException | None = None,
    ) -> None:
        self.content = content
        self.is_file_result = is_file_result
        self.is_file_error = is_file_error
        self.read_error = read_error
        self.encoding: str | None = None
        self.read_count = 0

    def is_file(self) -> bool:
        if self.is_file_error is not None:
            raise self.is_file_error
        return self.is_file_result

    def read_text(self, encoding: str = "utf-8") -> str:
        self.read_count += 1
        self.encoding = encoding
        if self.read_error is not None:
            raise self.read_error
        return self.content


class _FakePackageRoot:
    def __init__(
        self,
        resource: _FakeResource | None = None,
        *,
        joinpath_error: BaseException | None = None,
    ) -> None:
        self.resource = resource
        self.joinpath_error = joinpath_error
        self.joinpath_calls: list[str] = []

    def joinpath(self, name: str) -> Any:
        self.joinpath_calls.append(name)
        if self.joinpath_error is not None:
            raise self.joinpath_error
        assert self.resource is not None
        return self.resource


def _patch_package_files(
    monkeypatch: pytest.MonkeyPatch,
    *,
    resource: _FakeResource | None = None,
    files_error: BaseException | None = None,
    joinpath_error: BaseException | None = None,
) -> _FakePackageRoot:
    root = _FakePackageRoot(resource, joinpath_error=joinpath_error)

    def fake_files(package: str) -> _FakePackageRoot:
        assert package == "cityu_tronclass_mcp"
        if files_error is not None:
            raise files_error
        return root

    monkeypatch.setattr(importlib.resources, "files", fake_files)
    return root


def test_package_resource_reads_normally(monkeypatch: pytest.MonkeyPatch) -> None:
    resource = _FakeResource(content="# Packaged skill\n")
    root = _patch_package_files(monkeypatch, resource=resource)

    assert clients.read_bundled_skill_markdown() == "# Packaged skill\n"
    assert root.joinpath_calls == ["resources/SKILL.md"]
    assert resource.encoding == "utf-8"
    assert resource.read_count == 1


@pytest.mark.parametrize(
    "missing_stage",
    ["files", "joinpath", "is_file", "is_file_error", "read"],
)
def test_missing_package_resource_falls_back_to_source_checkout(
    monkeypatch: pytest.MonkeyPatch,
    missing_stage: str,
) -> None:
    resource = _FakeResource(content="# Packaged skill\n")
    files_error: BaseException | None = None
    joinpath_error: BaseException | None = None

    if missing_stage == "files":
        files_error = FileNotFoundError("directory is missing")
    elif missing_stage == "joinpath":
        joinpath_error = FileNotFoundError("resource is missing")
    elif missing_stage == "is_file":
        resource.is_file_result = False
    elif missing_stage == "is_file_error":
        resource.is_file_error = FileNotFoundError("resource disappeared")
    else:
        resource.read_error = FileNotFoundError("resource disappeared")

    _patch_package_files(
        monkeypatch,
        resource=resource,
        files_error=files_error,
        joinpath_error=joinpath_error,
    )

    # Simulate the source location explicitly even when the suite is run
    # against a wheel. The wheel need not have a second checkout next to it.
    checkout = Path(__file__).resolve().parents[1]
    source = checkout / "src" / "cityu_tronclass_mcp" / "clients.py"
    assert source.is_file()
    monkeypatch.setattr(clients, "__file__", str(source))
    text = clients.read_bundled_skill_markdown()
    assert "name: cityu-tronclass" in text
    assert text == (checkout / "skills" / "cityu-tronclass" / "SKILL.md").read_text(encoding="utf-8")


def test_real_skill_content_matches_the_checked_out_guide() -> None:
    # No fake resources, path overrides, or CWD fallback.
    guide = Path(__file__).resolve().parents[1] / "skills" / "cityu-tronclass" / "SKILL.md"
    expected = guide.read_text(encoding="utf-8")
    assert "name: cityu-tronclass" in expected
    assert clients.read_bundled_skill_markdown() == expected


def test_missing_package_and_source_resources_raise_skill_not_found(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_package_files(monkeypatch, resource=_FakeResource(is_file_result=False))
    monkeypatch.setattr(clients, "__file__", str(tmp_path / "a" / "b" / "clients.py"))

    with pytest.raises(AppError) as exc_info:
        clients.read_bundled_skill_markdown()

    assert exc_info.value.code == "skill_not_found"


def test_package_resource_bad_encoding_raises_structured_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
    resource = _FakeResource(read_error=error)
    _patch_package_files(monkeypatch, resource=resource)

    with pytest.raises(AppError) as exc_info:
        clients.read_bundled_skill_markdown()

    assert exc_info.value.code == "skill_export_io_failed"
    assert "UTF-8" in exc_info.value.message
    assert exc_info.value.hint
    assert exc_info.value.__cause__ is error
    assert resource.read_count == 1


@pytest.mark.parametrize(
    ("stage", "error_factory"),
    [
        ("files", lambda: PermissionError("package directory denied")),
        ("files", lambda: OSError("corrupt package archive")),
        ("joinpath", lambda: PermissionError("resource path denied")),
        ("joinpath", lambda: OSError("corrupt package archive")),
        ("is_file", lambda: PermissionError("stat denied")),
        ("is_file", lambda: OSError("corrupt package archive")),
        ("read", lambda: PermissionError("read denied")),
        ("read", lambda: OSError("corrupt package archive")),
    ],
)
def test_package_resource_io_errors_are_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    error_factory: Any,
) -> None:
    error = error_factory()
    resource = _FakeResource()
    files_error: BaseException | None = None
    joinpath_error: BaseException | None = None
    if stage == "files":
        files_error = error
    elif stage == "joinpath":
        joinpath_error = error
    elif stage == "is_file":
        resource.is_file_error = error
    else:
        resource.read_error = error

    _patch_package_files(
        monkeypatch,
        resource=resource,
        files_error=files_error,
        joinpath_error=joinpath_error,
    )

    with pytest.raises(AppError) as exc_info:
        clients.read_bundled_skill_markdown()

    assert exc_info.value.code == "skill_export_io_failed"
    assert "無法讀取" in exc_info.value.message
    assert exc_info.value.hint
    assert exc_info.value.__cause__ is error


def test_cli_skill_export_reports_package_decode_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
    _patch_package_files(monkeypatch, resource=_FakeResource(read_error=error))
    target = tmp_path / "SKILL.md"

    assert cli.main(["skill", "export", "--out", str(target)]) == 1
    payload = json.loads(capsys.readouterr().err)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "skill_export_io_failed"
    assert not target.exists()
