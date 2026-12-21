"""Second-round acceptance regressions for Issue #15 fixes."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import cli, config, privacy
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.library_account import (
    LibraryAccountClient,
    _classify_primo_error,
)
from cityu_tronclass_mcp.library_login import (
    _sanitize_session_cookies,
)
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
        [("姓名", True), ("陳大文", False)],
        [("電郵", True), ("chan@cityu.edu.mo", False)],
    ]
    expected = [["備註", ""], ["姓名", "<redacted>"], ["電郵", "<redacted>"]]
    assert sanitize_table_cell_rows(rows) == expected

    plan = parse_thesis_plan_html(
        """
        <div id="content-body"><table>
          <tr><th>備註</th><th></th></tr>
          <tr><th>姓名</th><td>陳大文</td></tr>
          <tr><th>電郵</th><td>chan@cityu.edu.mo</td></tr>
        </table></div>
        """
    )
    assert "陳大文" not in str(plan)
    assert "chan@cityu.edu.mo" not in str(plan)


def test_round2_v08_scalar_error_code_with_resource_data_is_an_error(
    isolated_env: Path,
) -> None:
    assert _classify_primo_error(
        {"status": "ok", "data": {"loans": [], "errorCode": "401"}}
    ) == (True, "401", "")
    assert _classify_primo_error(
        {"status": "ok", "data": {"loans": [], "errorCode": 0}}
    ) == (False, "", "")
    assert _classify_primo_error(
        {"status": "ok", "data": {"loans": [], "errorCode": "0000"}}
    ) == (False, "", "")
    assert _classify_primo_error(
        {"status": "ok", "data": {"loans": [], "errorCode": "1"}}
    ) == (True, "1", "")
    assert _classify_primo_error(
        {"status": "ok", "data": {"loans": [], "errorCode": 1}}
    ) == (True, "1", "")
    assert _classify_primo_error(
        {"status": "ok", "data": {"loans": [], "errorCode": "false"}}
    ) == (False, "", "")
    assert _classify_primo_error(
        {"status": "ok", "data": {"loans": [], "errorCode": "no"}}
    ) == (False, "", "")

    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="round2-primo",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"status": "ok", "data": {"loans": [], "errorCode": "401"}}
        )

    client = LibraryAccountClient(
        vault, transport=httpx.MockTransport(handler)
    )
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_login_required"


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
    sanitized = _sanitize_session_cookies(dotted)
    assert sanitized.cookies[0].domain == f".{config.TRONCLASS_HOST}"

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
