"""Regression tests for Issue #13 P1-09: macOS/system ancestor symlink handling."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from cityu_tronclass_mcp import ics_export
from cityu_tronclass_mcp.errors import AppError

ICS_TEXT = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"


def _require_symlink(link: Path, target: Path, *, directory: bool) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlink unavailable on this platform")


@pytest.mark.parametrize("alias_name", ["tmp", "var"])
def test_system_ancestor_symlink_allows_export_below_allowed_root(
    tmp_path: Path,
    alias_name: str,
) -> None:
    private_dir = tmp_path / "private" / alias_name
    allowed_real = private_dir / "exports"
    allowed_real.mkdir(parents=True)
    alias = tmp_path / alias_name
    _require_symlink(alias, private_dir, directory=True)

    allowed_raw = alias / "exports"
    raw_target = allowed_raw / "nested" / "schedule.ics"

    resolved, matched_root = ics_export.resolve_safe_ics_output_path(
        str(raw_target),
        allow_overwrite=True,
        allowed_roots=[allowed_raw],
    )
    assert resolved == (allowed_real / "nested" / "schedule.ics").resolve()
    assert matched_root == allowed_real.resolve()

    resolved_again, _ = ics_export.resolve_safe_ics_output_path(
        str(allowed_real / "resolved-form.ics"),
        allow_overwrite=True,
        allowed_roots=[allowed_raw],
    )
    assert resolved_again == (allowed_real / "resolved-form.ics").resolve()

    saved = ics_export.write_ics_file(
        ICS_TEXT,
        raw_target,
        overwrite=True,
        allowed_roots=[allowed_raw],
    )
    assert saved == resolved
    assert saved.read_bytes() == ICS_TEXT.encode("utf-8")


def test_downloads_symlink_allows_default_root_exports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_home = tmp_path / "home" / "student"
    user_home.mkdir(parents=True)
    real_downloads = tmp_path / "data" / "Downloads"
    real_downloads.mkdir(parents=True)
    downloads_link = user_home / "Downloads"
    _require_symlink(downloads_link, real_downloads, directory=True)

    monkeypatch.setattr(ics_export, "user_downloads_dir", lambda: str(downloads_link))
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", raising=False)
    monkeypatch.delenv("XDG_DOWNLOAD_DIR", raising=False)

    assert real_downloads.resolve() in ics_export.get_allowed_export_roots(include_cwd=False)

    absolute_target = downloads_link / "absolute.ics"
    resolved, matched_root = ics_export.resolve_safe_ics_output_path(
        str(absolute_target),
        allow_overwrite=True,
    )
    assert resolved == (real_downloads / "absolute.ics").resolve()
    assert matched_root == real_downloads.resolve()

    relative_resolved, _ = ics_export.resolve_safe_ics_output_path(
        "relative.ics",
        allow_overwrite=True,
    )
    assert relative_resolved == (real_downloads / "relative.ics").resolve()

    saved = ics_export.write_ics_file(
        ICS_TEXT,
        absolute_target,
        overwrite=True,
        allowed_roots=[matched_root],
    )
    assert saved == resolved
    assert saved.read_bytes() == ICS_TEXT.encode("utf-8")

    direct_resolved, direct_root = ics_export.resolve_safe_ics_output_path(
        str(downloads_link / "direct-root-link.ics"),
        allow_overwrite=True,
        allowed_roots=[downloads_link],
    )
    assert direct_resolved == (real_downloads / "direct-root-link.ics").resolve()
    assert direct_root == real_downloads.resolve()


def test_symlink_below_allowed_root_still_rejected_even_with_system_alias(
    tmp_path: Path,
) -> None:
    private_tmp = tmp_path / "private" / "tmp"
    allowed_real = private_tmp / "exports"
    allowed_real.mkdir(parents=True)
    alias_tmp = tmp_path / "tmp"
    _require_symlink(alias_tmp, private_tmp, directory=True)
    allowed_raw = alias_tmp / "exports"

    outside = tmp_path / "outside"
    outside.mkdir()
    escaped_parent = allowed_real / "escaped"
    _require_symlink(escaped_parent, outside, directory=True)

    for escaped_target in (
        allowed_raw / "escaped" / "escape.ics",
        allowed_real / "escaped" / "escape.ics",
    ):
        with pytest.raises(AppError) as resolve_exc:
            ics_export.resolve_safe_ics_output_path(
                str(escaped_target),
                allow_overwrite=True,
                allowed_roots=[allowed_raw],
            )
        assert resolve_exc.value.code == "invalid_output_path"

        with pytest.raises(AppError) as write_exc:
            ics_export.write_ics_file(
                ICS_TEXT,
                escaped_target,
                overwrite=True,
                allowed_roots=[allowed_raw],
            )
        assert write_exc.value.code == "invalid_output_path"

    assert not (outside / "escape.ics").exists()

    victim = outside / "victim.sh"
    victim.write_text("original", encoding="utf-8")
    target_link = allowed_real / "evil.ics"
    _require_symlink(target_link, victim, directory=False)

    for linked_target in (allowed_raw / "evil.ics", allowed_real / "evil.ics"):
        with pytest.raises(AppError) as resolve_link_exc:
            ics_export.resolve_safe_ics_output_path(
                str(linked_target),
                allow_overwrite=True,
                allowed_roots=[allowed_raw],
            )
        assert resolve_link_exc.value.code == "invalid_output_path"

        with pytest.raises(AppError) as write_link_exc:
            ics_export.write_ics_file(
                ICS_TEXT,
                linked_target,
                overwrite=True,
                allowed_roots=[allowed_raw],
            )
        assert write_link_exc.value.code == "invalid_output_path"

    assert victim.read_text(encoding="utf-8") == "original"


def test_alias_root_keeps_traversal_and_suffix_validation(tmp_path: Path) -> None:
    private_tmp = tmp_path / "private" / "tmp"
    allowed_real = private_tmp / "exports"
    allowed_real.mkdir(parents=True)
    alias_tmp = tmp_path / "tmp"
    _require_symlink(alias_tmp, private_tmp, directory=True)
    allowed_raw = alias_tmp / "exports"

    if sys.platform != "win32":
        with pytest.raises(AppError) as traversal_exc:
            ics_export.resolve_safe_ics_output_path(
                str(allowed_raw / ".." / "outside.ics"),
                allow_overwrite=True,
                allowed_roots=[allowed_raw],
            )
        assert traversal_exc.value.code == "disallowed_output_path"
    # On Windows, "exports\\.." is normalized lexically before lstat/reparse-point
    # checks, so the alias root symlink is treated as a symlink below the trusted
    # root and the fail-closed product guard raises invalid_output_path instead of
    # disallowed_output_path. Keep the strict POSIX traversal assertion above and
    # still exercise suffix validation on Windows below.

    with pytest.raises(AppError) as suffix_exc:
        ics_export.resolve_safe_ics_output_path(
            str(allowed_raw / "calendar.txt"),
            allow_overwrite=True,
            allowed_roots=[allowed_raw],
        )
    assert suffix_exc.value.code == "invalid_output_path"
