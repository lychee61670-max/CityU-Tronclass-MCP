"""Regression tests for Issue #14 BUG-39: existing *.ics directory handling."""

from __future__ import annotations

import errno
import tempfile
from pathlib import Path
from typing import Any

import pytest

from cityu_tronclass_mcp import ics_export
from cityu_tronclass_mcp.errors import AppError

ICS_TEXT = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"


@pytest.mark.parametrize("overwrite", [False, True])
def test_write_ics_file_rejects_existing_ics_directory(tmp_path: Path, overwrite: bool) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    target = root / "folder.ics"
    target.mkdir()
    sentinel = target / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    with pytest.raises(AppError) as exc:
        ics_export.write_ics_file(
            ICS_TEXT,
            target,
            overwrite=overwrite,
            allowed_roots=[root],
        )

    assert exc.value.code == "invalid_output_path"
    assert "資料夾" in exc.value.message
    assert target.is_dir()
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert not list(root.glob(".ics_*.tmp"))


def test_validate_ics_write_target_rejects_existing_ics_directory(tmp_path: Path) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    target = root / "folder.ics"
    target.mkdir()

    with pytest.raises(AppError) as exc:
        ics_export._validate_ics_write_target(target, allowed_roots=[root])

    assert exc.value.code == "invalid_output_path"
    assert str(target.resolve()) in exc.value.message


def test_directory_created_during_staging_is_rejected_and_tmp_cleaned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    target = root / "raced.ics"
    real_mkstemp = tempfile.mkstemp

    def planting_mkstemp(*args: Any, **kwargs: Any) -> tuple[int, str]:
        fd, name = real_mkstemp(*args, **kwargs)
        target.mkdir(exist_ok=True)
        return fd, name

    monkeypatch.setattr(ics_export.tempfile, "mkstemp", planting_mkstemp)
    with pytest.raises(AppError) as exc:
        ics_export.write_ics_file(
            ICS_TEXT,
            target,
            overwrite=True,
            allowed_roots=[root],
        )

    assert exc.value.code == "invalid_output_path"
    assert target.is_dir()
    assert not list(root.glob(".ics_*.tmp"))


def test_os_replace_is_directory_error_is_converted_to_app_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    target = root / "raced.ics"
    replace_calls: list[tuple[Path, Path]] = []

    def raising_replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        replace_calls.append((Path(src), Path(dst)))
        raise IsADirectoryError(errno.EISDIR, "Is a directory", str(dst))

    monkeypatch.setattr(ics_export.os, "replace", raising_replace)
    with pytest.raises(AppError) as exc:
        ics_export.write_ics_file(
            ICS_TEXT,
            target,
            overwrite=True,
            allowed_roots=[root],
        )

    assert exc.value.code == "invalid_output_path"
    assert isinstance(exc.value.__cause__, IsADirectoryError)
    assert len(replace_calls) == 1
    assert not target.exists()
    assert not list(root.glob(".ics_*.tmp"))
