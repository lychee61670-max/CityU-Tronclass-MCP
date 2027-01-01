"""Second-round acceptance regressions for Issue #15 fixes."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import cli, config, privacy
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.urp_academic import (
    parse_thesis_plan_html,
    sanitize_table_cell_rows,
)
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    export_portable_session,
)


def test_round2_v02_mixed_tag_vertical_table_redacts_pii() -> None:
    rows = [
        [("備註", True), ("", True)],
        [("姓名", True), ("林樣例", False)],
        [("電郵", True), ("fixture05@example.invalid", False)],
    ]
    expected = [["備註", ""], ["姓名", "<redacted>"], ["電郵", "<redacted>"]]
    assert sanitize_table_cell_rows(rows) == expected

    plan = parse_thesis_plan_html(
        """
        <div id="content-body"><table>
          <tr><th>備註</th><th></th></tr>
          <tr><th>姓名</th><td>林樣例</td></tr>
          <tr><th>電郵</th><td>fixture05@example.invalid</td></tr>
        </table></div>
        """
    )
    assert "林樣例" not in str(plan)
    assert "fixture05@example.invalid" not in str(plan)


def test_round2_v14_save_and_cli_import_preserve_domain_cookie_scope(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dotted = SessionRecord(
        cookies=[
            StoredCookie(
                name="session",
                value="tc-dotted",
                domain=f".{config.TRONCLASS_HOST}",
            )
        ],
        auth_method="browser_sso",
    )

    source_vault = SessionVault(
        config.AppPaths(
            data_dir=tmp_path / "src-data",
            cache_dir=tmp_path / "src-cache",
        )
    )
    source_vault.save(dotted)
    bundle_file = tmp_path / "dotted.bundle"
    bundle_file.write_text(
        export_portable_session(source_vault, "strong-passphrase-123"),
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE", "strong-passphrase-123"
    )
    assert cli.main(["import-session", "--in", str(bundle_file)]) == 0

    target = SessionVault(config.resolve_paths())
    reloaded = target.load()
    assert reloaded is not None
    assert [cookie.domain for cookie in reloaded.cookies] == [
        f".{config.TRONCLASS_HOST}"
    ]


def test_round2_v05_data_and_aria_valueless_attributes_still_strip_tags() -> None:
    assert privacy.html_to_plain_text("<p data-foo>Hello</p>", max_chars=0) == "Hello"
    assert (
        privacy.html_to_plain_text("<div data-v-7ba5bd90>Hello</div>", max_chars=0)
        == "Hello"
    )
    assert (
        privacy.html_to_plain_text("<span aria-hidden>Text</span>", max_chars=0)
        == "Text"
    )
    assert privacy.html_to_plain_text("if (x<li and y>0) z();", max_chars=0) == (
        "if (x<li and y>0) z();"
    )


def test_round2_v06_multipage_small_upstream_page_size_keeps_has_more(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="session",
                    value="tc-token",
                    domain=config.TRONCLASS_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/org-bulletin/bulletins":
            return httpx.Response(404)
        page = int(request.url.params["page"])
        start = (page - 1) * 5
        bulletins = [
            {"id": index, "title": f"Bulletin {index}"}
            for index in range(start, start + 5)
        ]
        return httpx.Response(200, json={"total": 25, "bulletins": bulletins})

    client = TronClassClient(
        TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    )
    flags: list[bool] = []
    for page in range(1, 6):
        result = client.list_announcements(course_id=0, page=page, page_size=20)
        flags.append(result["has_more"])
    assert flags == [True, True, True, True, False]
