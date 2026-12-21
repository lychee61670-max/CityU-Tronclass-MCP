"""Regression tests for Issue #13 P1-09: trusted-root ancestor symlinks on macOS."""

from __future__ import annotations

import os
import tempfile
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


def _make_alias_root(tmp_path: Path, alias_name: str) -> tuple[Path, Path, Path]:
    private_root = tmp_path / "private" / alias_name
    real_exports = private_root / "exports"
    real_exports.mkdir(parents=True)
    alias = tmp_path / alias_name
    _require_symlink(alias, private_root, directory=True)
    return alias, private_root, real_exports


def _make_symlinked_downloads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    real_downloads = tmp_path / "data" / "Downloads"
    real_downloads.mkdir(parents=True)
    downloads_link = home / "Downloads"
    _require_symlink(downloads_link, real_downloads, directory=True)
    monkeypatch.setattr(ics_export, "user_downloads_dir", lambda: str(downloads_link))
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", raising=False)
    monkeypatch.delenv("XDG_DOWNLOAD_DIR", raising=False)
    return downloads_link, real_downloads


def test_unresolved_path_and_symlinked_downloads_root_default_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloads_link, real_downloads = _make_symlinked_downloads(tmp_path, monkeypatch)
    real_root = real_downloads.resolve()
    assert real_root in ics_export.get_allowed_export_roots(include_cwd=False)

    unresolved_target = downloads_link / "nested" / "unresolved.ics"
    resolved_target = real_downloads / "resolved.ics"

    resolved, matched_root = ics_export.resolve_safe_ics_output_path(
        str(unresolved_target),
        allow_overwrite=True,
    )
    assert resolved == (real_downloads / "nested" / "unresolved.ics").resolve()
    assert matched_root == real_root

    saved = ics_export.write_ics_file(ICS_TEXT, unresolved_target, overwrite=True)
    assert saved == resolved
    assert saved.read_bytes() == ICS_TEXT.encode("utf-8")

    resolved_again, matched_again = ics_export.resolve_safe_ics_output_path(
        str(resolved_target),
        allow_overwrite=True,
    )
    assert resolved_again == resolved_target.resolve()
    assert matched_again == real_root

    saved_again = ics_export.write_ics_file(ICS_TEXT, resolved_target, overwrite=True)
    assert saved_again == resolved_target.resolve()
    assert saved_again.read_bytes() == ICS_TEXT.encode("utf-8")

    direct_resolved, direct_root = ics_export.resolve_safe_ics_output_path(
        str(downloads_link / "direct.ics"),
        allow_overwrite=True,
        allowed_roots=[downloads_link],
    )
    assert direct_resolved == (real_downloads / "direct.ics").resolve()
    assert direct_root == real_root


def test_real_system_alias_and_symlinked_root_support_both_path_forms(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alias, _, real_exports = _make_alias_root(tmp_path, "tmp")
    raw_root = alias / "exports"
    real_root = real_exports.resolve()

    for module_root in (raw_root, real_root):
        for target, expected in (
            (raw_root / "unresolved-form.ics", real_exports / "unresolved-form.ics"),
            (real_exports / "resolved-form.ics", real_exports / "resolved-form.ics"),
        ):
            resolved, matched_root = ics_export.resolve_safe_ics_output_path(
                str(target),
                allow_overwrite=True,
                allowed_roots=[module_root],
            )
            assert resolved == expected.resolve()
            assert matched_root == real_root

            saved = ics_export.write_ics_file(
                ICS_TEXT,
                target,
                overwrite=True,
                allowed_roots=[module_root],
            )
            assert saved == expected.resolve()
            assert saved.read_bytes() == ICS_TEXT.encode("utf-8")

    root_link = tmp_path / "private" / "downloads-link"
    _require_symlink(root_link, real_exports, directory=True)
    monkeypatch.setattr(ics_export, "user_downloads_dir", lambda: str(root_link))
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", raising=False)
    monkeypatch.delenv("XDG_DOWNLOAD_DIR", raising=False)

    unresolved_target = root_link / "from-symlink-root.ics"
    resolved_form_target = real_exports / "from-real-root.ics"
    assert ics_export.resolve_safe_ics_output_path(
        str(unresolved_target),
        allow_overwrite=True,
    )[0] == unresolved_target.resolve()
    assert ics_export.write_ics_file(
        ICS_TEXT,
        unresolved_target,
        overwrite=True,
    ) == unresolved_target.resolve()
    assert ics_export.write_ics_file(
        ICS_TEXT,
        resolved_form_target,
        overwrite=True,
    ) == resolved_form_target.resolve()


def test_internal_parent_symlink_below_trusted_root_is_rejected(tmp_path: Path) -> None:
    alias, _, real_exports = _make_alias_root(tmp_path, "tmp")
    raw_root = alias / "exports"
    outside = tmp_path / "outside"
    outside.mkdir()

    escaped_parent = real_exports / "escaped"
    _require_symlink(escaped_parent, outside, directory=True)
    nested_inside = real_exports / "nested"
    nested_inside.mkdir()
    inside_alias = real_exports / "inside-alias"
    _require_symlink(inside_alias, nested_inside, directory=True)

    for target in (
        raw_root / "escaped" / "escape.ics",
        real_exports / "escaped" / "escape.ics",
        raw_root / "inside-alias" / "inside.ics",
        real_exports / "inside-alias" / "inside.ics",
    ):
        with pytest.raises(AppError) as resolve_exc:
            ics_export.resolve_safe_ics_output_path(
                str(target),
                allow_overwrite=True,
                allowed_roots=[raw_root],
            )
        assert resolve_exc.value.code == "invalid_output_path"

        with pytest.raises(AppError) as write_exc:
            ics_export.write_ics_file(
                ICS_TEXT,
                target,
                overwrite=True,
                allowed_roots=[raw_root],
            )
        assert write_exc.value.code == "invalid_output_path"

    assert not (outside / "escape.ics").exists()
    assert not (nested_inside / "inside.ics").exists()


def test_internal_parent_symlink_under_symlinked_downloads_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloads_link, real_downloads = _make_symlinked_downloads(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    escaped_parent = real_downloads / "escaped"
    _require_symlink(escaped_parent, outside, directory=True)

    for target in (
        downloads_link / "escaped" / "escape.ics",
        real_downloads / "escaped" / "escape.ics",
    ):
        with pytest.raises(AppError) as resolve_exc:
            ics_export.resolve_safe_ics_output_path(
                str(target),
                allow_overwrite=True,
                allowed_roots=[downloads_link],
            )
        assert resolve_exc.value.code == "invalid_output_path"

        with pytest.raises(AppError) as write_exc:
            ics_export.write_ics_file(
                ICS_TEXT,
                target,
                overwrite=True,
                allowed_roots=[downloads_link],
            )
        assert write_exc.value.code == "invalid_output_path"

    assert not (outside / "escape.ics").exists()


def test_final_target_symlink_is_rejected_under_alias_and_symlink_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alias, _, real_exports = _make_alias_root(tmp_path, "tmp")
    raw_root = alias / "exports"
    downloads_link, real_downloads = _make_symlinked_downloads(tmp_path, monkeypatch)

    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.txt"
    victim.write_text("original", encoding="utf-8")

    targets: list[tuple[Path, Path]] = []
    for root, real_root in ((raw_root, real_exports), (downloads_link, real_downloads)):
        external_link = real_root / "external.ics"
        _require_symlink(external_link, victim, directory=False)
        targets.append((root / "external.ics", root))
        targets.append((external_link, root))

        inner_link = real_root / "inner.ics"
        inner_file = real_root / "real.ics"
        inner_file.write_text("inner", encoding="utf-8")
        _require_symlink(inner_link, inner_file, directory=False)
        targets.append((root / "inner.ics", root))
        targets.append((inner_link, root))

    for target, root in targets:
        with pytest.raises(AppError) as resolve_exc:
            ics_export.resolve_safe_ics_output_path(
                str(target),
                allow_overwrite=True,
                allowed_roots=[root],
            )
        assert resolve_exc.value.code == "invalid_output_path"

        with pytest.raises(AppError) as write_exc:
            ics_export.write_ics_file(
                ICS_TEXT,
                target,
                overwrite=True,
                allowed_roots=[root],
            )
        assert write_exc.value.code == "invalid_output_path"

    assert victim.read_text(encoding="utf-8") == "original"
    assert (real_exports / "real.ics").read_text(encoding="utf-8") == "inner"
    assert (real_downloads / "real.ics").read_text(encoding="utf-8") == "inner"


def test_symlinked_root_revalidates_parent_before_atomic_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_root = tmp_path / "real-exports"
    real_root.mkdir()
    root_link = tmp_path / "exports-link"
    _require_symlink(root_link, real_root, directory=True)
    sub = real_root / "sub"
    sub.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = root_link / "sub" / "schedule.ics"

    real_mkstemp = tempfile.mkstemp
    swapped = {"done": False}

    def swapping_mkstemp(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        if not swapped["done"]:
            swapped["done"] = True
            # Windows cannot rename a directory that still contains an open file.
            # Release the handle around the swap, then reopen the already-created
            # temp file at its moved location so the product revalidation path runs.
            os.close(fd)
            sub.rename(real_root / "sub_moved")
            sub.symlink_to(outside, target_is_directory=True)
            fd = os.open(
                real_root / "sub_moved" / Path(name).name,
                os.O_WRONLY | getattr(os, "O_BINARY", 0),
            )
        return fd, name

    monkeypatch.setattr(ics_export.tempfile, "mkstemp", swapping_mkstemp)
    with pytest.raises(AppError) as exc:
        ics_export.write_ics_file(
            "malicious content",
            target,
            overwrite=True,
            allowed_roots=[root_link],
        )
    assert exc.value.code == "invalid_output_path"
    assert not (outside / "schedule.ics").exists()
