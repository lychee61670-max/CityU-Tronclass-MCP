"""Regression tests for Issue #16: privacy extension keys, HTML declarations, and NUL ICS paths."""

from __future__ import annotations

from pathlib import Path

import pytest

from cityu_tronclass_mcp import ics_export, privacy
from cityu_tronclass_mcp.errors import AppError

ICS_TEXT = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"


# --- SRV-01: extension suffix policy --------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "file_extension",
        "fileExtension",
        "deadline_extension",
        "deadlineExtension",
        "allowed_extensions",
        "allowedExtensions",
    ],
)
def test_srv_01_non_phone_extension_keys_are_preserved(key: str) -> None:
    assert not privacy.is_sensitive_key(key)


@pytest.mark.parametrize(
    "key",
    [
        "extension",
        "office_extension",
        "contact_extension",
        "phone_extension",
        "tel_extension",
        "telephone_extension",
        "work_extension",
        "workExtension",
        "business_extension",
        "company_extension",
        "direct_extension",
        "internal_extension",
        "home_extension",
        "OfficeExtension",
        "ContactExtension",
        "PhoneExtension",
        "TelExtension",
        "TelephoneExtension",
        "work_phone_extension",
        "office_telephone_extension",
    ],
)
def test_srv_01_real_phone_extension_keys_remain_sensitive(key: str) -> None:
    assert privacy.is_sensitive_key(key)


def test_srv_01_scrub_keeps_non_phone_extensions_and_redacts_phone_extensions() -> None:
    payload = {
        "file_extension": ".pdf",
        "fileExtension": "docx",
        "deadline_extension": "2026-12-31",
        "allowed_extensions": [".pdf", ".docx"],
        "allowedExtensions": [".txt"],
        "phone_extension": "2048",
        "officeExtension": "2049",
        "contact_extension": "2050",
        "tel_extension": "2051",
        "telephone_extension": "2052",
        "extension": "2053",
        "nested": {"deadlineExtension": "one-week", "phoneExtension": "2054"},
    }

    cleaned = privacy.scrub_sensitive_fields(payload)

    assert cleaned["file_extension"] == ".pdf"
    assert cleaned["fileExtension"] == "docx"
    assert cleaned["deadline_extension"] == "2026-12-31"
    assert cleaned["allowed_extensions"] == [".pdf", ".docx"]
    assert cleaned["allowedExtensions"] == [".txt"]
    assert cleaned["nested"]["deadlineExtension"] == "one-week"
    for key in (
        "phone_extension",
        "officeExtension",
        "contact_extension",
        "tel_extension",
        "telephone_extension",
        "extension",
    ):
        assert cleaned[key] == "<redacted>"
    assert cleaned["nested"]["phoneExtension"] == "<redacted>"

    # Schema probes intentionally remain more conservative than response scrubbing.
    assert privacy.is_probe_sensitive_key("file_extension")


# --- SRV-02: HTML declarations, unquoted '=' attributes, and preserved code/math ---


def test_srv_02_html_tag_re_and_plain_text_handle_doctype_and_xml_declaration() -> None:
    declarations = (
        "<!DOCTYPE html>",
        "<!doctype html>",
        '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01//EN" "http://www.w3.org/TR/html4/strict.dtd">',
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<?xml version='1.0'?>",
    )
    for declaration in declarations:
        assert privacy.HTML_TAG_RE.search(declaration) is not None
        assert privacy.html_to_plain_text(declaration, max_chars=0) == ""

    documents = (
        "<!DOCTYPE html><html><body><p>Visible body</p></body></html>",
        "<!DOCTYPE html>Visible body",
        (
            '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01//EN" '
            '"http://www.w3.org/TR/html4/strict.dtd"><p>Visible body</p>'
        ),
        '<!DOCTYPE html [<!ENTITY note "a>b">]><p>Visible body</p>',
        '<?xml version="1.0" encoding="UTF-8"?><p>Visible body</p>',
        '<?xml version="1.0" data="a?>b"?><p>Visible body</p>',
    )
    for document in documents:
        rendered = privacy.html_to_plain_text(document, max_chars=0)
        assert rendered == "Visible body"
        assert "DOCTYPE" not in rendered
        assert "<?xml" not in rendered

    cleaned = privacy.scrub_sensitive_fields(
        {"content": "<!DOCTYPE html><p>Visible <b>body</b></p>"},
        strip_html_fields=True,
    )
    assert cleaned["content"] == "Visible body"


def test_srv_02_unquoted_attribute_values_may_contain_equals() -> None:
    for tag in (
        "<a href=https://example.test/path?id=123>",
        "<a href=https://example.test/path?id=123&next=abc target=_blank>",
        "<a href=https://example.test/path?id=123 download>",
        "<img src=/assets/icon.png?v=1&size=2/>",
    ):
        assert privacy.HTML_TAG_RE.search(tag) is not None

    assert (
        privacy.html_to_plain_text(
            "<p>Before <a href=https://example.test/path?id=123 title=t><b>Link</b></a> after</p>",
            max_chars=0,
        )
        == "Before Link after"
    )
    rendered = privacy.html_to_plain_text(
        "<a href=https://example.test/path?id=123&code=abc download>下載</a>",
        max_chars=0,
    )
    assert rendered == "下載"
    assert "href" not in rendered
    assert "id=123" not in rendered


def test_srv_02_preserves_math_cpp_templates_and_multi_letter_tags() -> None:
    for value in (
        "if (a<b && c>d) return 1;",
        "Check x<i and j>0",
        "if (a<em and b>0)",
        "P(a<i, j>0) + Q(x<p && q>0)",
    ):
        assert privacy.HTML_TAG_RE.search(value) is None
        assert privacy.html_to_plain_text(value, max_chars=0) == value

    assert (
        privacy.html_to_plain_text("<p>if (a<b && c>d) return 1;</p>", max_chars=0)
        == "if (a<b && c>d) return 1;"
    )
    assert privacy.html_to_plain_text("std::vector<link> v;", max_chars=0) == "std::vector<link> v;"
    assert (
        privacy.html_to_plain_text("<p>std::vector<std::pair<int,int>></p>", max_chars=0)
        == "std::vector<std::pair<int,int>>"
    )
    assert privacy.html_to_plain_text("<p hidden>Secret</p>", max_chars=0) == "Secret"
    assert privacy.html_to_plain_text('<a title="a > b" href=/x>連結</a>', max_chars=0) == "連結"


# --- LIB-09: NUL output paths and existing ICS path protections -------------


def test_lib_09_nul_output_path_rejected_at_public_entrypoints(tmp_path: Path) -> None:
    root = tmp_path / "exports"
    root.mkdir()

    for raw in ("bad\x00.ics", str(root / "bad\x00.ics")):
        with pytest.raises(AppError) as resolve_exc:
            ics_export.resolve_safe_ics_output_path(raw, allowed_roots=[root])
        assert resolve_exc.value.code == "invalid_output_path"

        with pytest.raises(AppError) as write_exc:
            ics_export.write_ics_file(ICS_TEXT, Path(raw), allowed_roots=[root])
        assert write_exc.value.code == "invalid_output_path"

    with pytest.raises(AppError) as validate_exc:
        ics_export._validate_ics_write_target(Path("bad\x00.ics"), allowed_roots=[root])
    assert validate_exc.value.code == "invalid_output_path"

    with pytest.raises(AppError) as root_exc:
        ics_export.resolve_safe_ics_output_path(
            str(root / "ok.ics"),
            allowed_roots=[Path("bad\x00root")],
        )
    assert root_exc.value.code == "invalid_output_path"
    assert not list(root.iterdir())


def test_lib_09_checked_path_helpers_convert_value_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "schedule.ics"

    def raise_value_error(_self: Path) -> bool:
        raise ValueError("embedded null byte")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "is_symlink", raise_value_error)
        with pytest.raises(AppError) as symlink_exc:
            ics_export._is_symlink_checked(target)
    assert symlink_exc.value.code == "invalid_output_path"
    assert isinstance(symlink_exc.value.__cause__, ValueError)

    def raise_resolve_value_error(_self: Path) -> Path:
        raise ValueError("embedded null byte")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", raise_resolve_value_error)
        with pytest.raises(AppError) as resolve_exc:
            ics_export._resolve_checked(target)
    assert resolve_exc.value.code == "invalid_output_path"
    assert isinstance(resolve_exc.value.__cause__, ValueError)

    for checked in (ics_export._is_symlink_checked, ics_export._resolve_checked):
        with pytest.raises(AppError) as nul_exc:
            checked(Path("bad\x00.ics"))
        assert nul_exc.value.code == "invalid_output_path"


def test_lib_09_preserves_no_overwrite_directory_and_symlink_checks(tmp_path: Path) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    existing = root / "existing.ics"
    existing.write_text("old", encoding="utf-8")

    with pytest.raises(AppError) as resolve_exists:
        ics_export.resolve_safe_ics_output_path(
            str(existing),
            allow_overwrite=False,
            allowed_roots=[root],
        )
    assert resolve_exists.value.code == "file_exists"

    with pytest.raises(AppError) as write_exists:
        ics_export.write_ics_file(
            ICS_TEXT,
            existing,
            overwrite=False,
            allowed_roots=[root],
        )
    assert write_exists.value.code == "file_exists"
    assert existing.read_text(encoding="utf-8") == "old"

    resolved, matched_root = ics_export.resolve_safe_ics_output_path(
        str(existing),
        allow_overwrite=True,
        allowed_roots=[root],
    )
    assert resolved == existing.resolve()
    assert matched_root == root.resolve()

    folder = root / "folder.ics"
    folder.mkdir()
    sentinel = folder / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")
    with pytest.raises(AppError) as dir_exc:
        ics_export.write_ics_file(ICS_TEXT, folder, allowed_roots=[root])
    assert dir_exc.value.code == "invalid_output_path"
    assert sentinel.read_text(encoding="utf-8") == "keep"

    link = root / "linked.ics"
    try:
        link.symlink_to(existing)
    except (OSError, NotImplementedError):
        pytest.skip("symlink unavailable on this platform")
    with pytest.raises(AppError) as link_exc:
        ics_export.resolve_safe_ics_output_path(
            str(link),
            allow_overwrite=True,
            allowed_roots=[root],
        )
    assert link_exc.value.code == "invalid_output_path"
    assert existing.read_text(encoding="utf-8") == "old"
