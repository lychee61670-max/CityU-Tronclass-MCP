"""Regression tests for Issue #12 materials residuals (P1-14 and P2-3)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import materials
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.config import TRONCLASS_HOST, resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="session",
                    value="tc-token",
                    domain=TRONCLASS_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def test_p1_14_allow_download_zero_blocks_listing_download_and_link(
    isolated_env: Path,
) -> None:
    blob_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Materials",
                            "uploads": [
                                {"id": 301, "name": "zero.txt", "allow_download": 0},
                                {"id": 302, "name": "false.txt", "allow_download": False},
                                {"id": 303, "name": "default.txt", "allow_download": None},
                            ],
                        }
                    ]
                },
            )
        if request.url.path.startswith("/api/uploads/"):
            blob_calls.append(request.url.path)
            return httpx.Response(200, content=b"must not download")
        return httpx.Response(404)

    vault = _seed_vault()
    http_client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    tc = TronClassClient(http_client)

    listing = materials.list_course_files(tc, 50)
    by_id = {item["upload_id"]: item for item in listing["files"]}
    assert by_id[301]["allow_download"] == 0
    assert by_id[301]["downloadable"] is False
    assert by_id[302]["downloadable"] is False
    assert by_id[303]["downloadable"] is True

    with pytest.raises(AppError) as direct_download:
        materials.download_and_read_upload(
            vault,
            301,
            course_id=50,
            http_client=http_client,
            tronclass=tc,
        )
    assert direct_download.value.code == "download_not_allowed"

    srv = server_mod.build_server(
        paths=resolve_paths(),
        vault=vault,
        http_client=http_client,
        tronclass=tc,
        download_base_url="http://127.0.0.1:8765",
        allow_local_download_server=False,
    )
    denied = asyncio.run(
        srv.call_tool(
            "get_course_file_download_link",
            {"upload_id": 301, "course_id": 50},
        )
    )

    assert denied.is_error is True
    denied_payload = json.loads(denied.content[0].text)
    assert denied_payload["error"]["code"] == "download_not_allowed"
    assert blob_calls == []


def test_p2_3_missing_optional_dependency_hints_use_installable_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "pptx", None)
    with pytest.raises(AppError) as pptx_err:
        materials._load_pptx_presentation()

    pptx_hint = pptx_err.value.hint
    assert 'pip install python-docx python-pptx' in pptx_hint
    assert 'pip install -e ".[cli-docs]"' in pptx_hint
    assert "cityu-tronclass-mcp[cli-docs]" not in pptx_hint

    monkeypatch.setitem(sys.modules, "docx", None)
    with pytest.raises(AppError) as docx_err:
        materials._load_docx_module()

    docx_hint = docx_err.value.hint
    assert 'pip install python-docx python-pptx' in docx_hint
    assert 'pip install -e ".[cli-docs]"' in docx_hint
    assert "cityu-tronclass-mcp[cli-docs]" not in docx_hint
