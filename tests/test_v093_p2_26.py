"""Regression tests for Issue #13 P2-26 library account parsing and pagination."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import LibraryAccountClient, _extract_items
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="p2-26-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def test_p2_26_extract_items_wraps_single_leaf_object_and_keeps_empties_empty() -> None:
    loan = {"id": "L1", "title": "Single Book"}
    assert _extract_items({"loans": {"loan": loan}}, ("loan", "loans")) == [loan]
    assert _extract_items({"loan": loan}, ("loan", "loans")) == [loan]
    assert _extract_items({"fines": {"fine": {"fineId": "F1"}}}, ("fine", "fines")) == [{"fineId": "F1"}]
    assert _extract_items({"loans": {"loan": [loan]}}, ("loan", "loans")) == [loan]
    assert _extract_items({"loans": {"loan": []}}, ("loan", "loans")) == []
    assert _extract_items({"loans": {}}, ("loan", "loans")) == []
    assert _extract_items({"loans": {"loan": {}}}, ("loan", "loans")) == []
    assert _extract_items({"loans": {"showMore": ["N"]}}, ("loan", "loans")) == []


def test_p2_26_single_object_responses_keep_authors_and_false_error_flags() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/myaccount/loans"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "errors": False,
                    "data": {
                        "loans": {
                            "loan": {
                                "id": "L1",
                                "title": "Book",
                                "author": "Thomas H. Cormen",
                                "canRenew": "Y",
                                "patronId": "PRIVATE_PATRON",
                            }
                        }
                    },
                },
            )
        if path.endswith("/myaccount/requests"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "requests": {
                            "request": {
                                "requestId": "R1",
                                "title": "Reserved Book",
                                "author": "Andrew S. Tanenbaum",
                            }
                        }
                    },
                },
            )
        if path.endswith("/myaccount/fines"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "fines": {
                            "fine": {
                                "fineId": "F1",
                                "fineSum": "12.5",
                                "title": "Overdue Book",
                                "author": "Andrew S. Tanenbaum",
                            }
                        }
                    },
                },
            )
        return httpx.Response(404)

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    loans = client.get_loans()
    assert loans["count"] == 1
    assert loans["loans"][0]["loan_id"] == "L1"
    assert loans["loans"][0]["author"] == "Thomas H. Cormen"
    assert "PRIVATE_PATRON" not in str(loans)

    requests = client.get_requests()
    assert requests["count"] == 1
    assert requests["items"][0]["request_id"] == "R1"
    assert requests["items"][0]["author"] == "Andrew S. Tanenbaum"

    fines = client.get_fines()
    assert fines["count"] == 1
    assert fines["total_fines"] == 12.5
    assert fines["items"][0]["fine_id"] == "F1"
    assert fines["items"][0]["author"] == "Andrew S. Tanenbaum"


@pytest.mark.parametrize(
    "data",
    [
        {"loans": {"loan": []}},
        {"loans": {}},
        {"loans": {"loan": {}}},
        {"loans": {"showMore": ["N"]}},
        {},
    ],
)
def test_p2_26_renew_all_empty_post_result_is_unknown(data: dict[str, Any]) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        assert request.url.path.endswith("/myaccount/renew_all_loans")
        return httpx.Response(200, json={"status": "ok", "data": data})

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.renew_loans(renew_all=True, expected_loan_ids=["L1"])
    assert exc_info.value.code == "library_renew_result_unknown"
    assert calls == ["POST"]


@pytest.mark.parametrize(
    ("renewed", "expected_counts"),
    [
        ("Y", (1, 0, True)),
        ("N", (0, 1, False)),
    ],
)
def test_p2_26_renew_all_single_object_result_preserves_counts(
    renewed: str,
    expected_counts: tuple[int, int, bool],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path.endswith("/myaccount/renew_all_loans")
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "loans": {
                        "loan": {
                            "loanId": "L1",
                            "title": "Book",
                            "renewed": renewed,
                        }
                    }
                },
            },
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    result = client.renew_loans(renew_all=True, expected_loan_ids=["L1"])
    assert (
        result["renewed_count"],
        result["not_renewed_count"],
        result["all_renewed"],
    ) == expected_counts
    assert [loan["loan_id"] for loan in result["loans"]] == ["L1"]


def test_p2_26_renew_one_preview_paginates_until_target_found() -> None:
    requested_pages: list[tuple[int, int, str]] = []
    post_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        if request.url.path.endswith("/myaccount/renew_loans"):
            post_calls += 1
            return httpx.Response(500)
        if request.url.path.endswith("/myaccount/loans"):
            offset = int(request.url.params["offset"])
            bulk = int(request.url.params["bulk"])
            requested_pages.append((offset, bulk, request.url.params["type"]))
            if offset == 1:
                return httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "data": {
                            "loans": {
                                "loan": [
                                    {"loanId": "L1", "title": "First"},
                                    {"loanId": "L2", "title": "Second"},
                                ],
                                "showMore": ["Y"],
                            }
                        },
                    },
                )
            if offset == 2:
                return httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "data": {
                            "loans": {
                                "loan": {"loanId": "L3", "title": "Target", "canRenew": True},
                                "showMore": ["N"],
                            }
                        },
                    },
                )
        return httpx.Response(404)

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    preview = client.renew_loans(loan_id="L3", submit=False)
    assert requested_pages == [(1, 100, "active"), (2, 100, "active")]
    assert preview["status"] == "preview"
    assert preview["action"] == "renew_one"
    assert preview["submitted"] is False
    assert [loan["loan_id"] for loan in preview["loans"]] == ["L3"]
    assert post_calls == 0


def test_p2_26_renew_one_preview_stops_on_first_page_match() -> None:
    requested_offsets: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/myaccount/loans")
        offset = int(request.url.params["offset"])
        requested_offsets.append(offset)
        if offset != 1:
            raise AssertionError("pagination should stop once the target is found")
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "loans": {
                        "loan": [{"loanId": "L1", "title": "Target", "canRenew": "Y"}],
                        "showMore": ["Y"],
                    }
                },
            },
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    preview = client.renew_loans(loan_id="L1", submit=False)
    assert requested_offsets == [1]
    assert [loan["loan_id"] for loan in preview["loans"]] == ["L1"]


def test_p2_26_renew_one_preview_missing_after_all_pages_is_not_found() -> None:
    requested_offsets: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/myaccount/loans")
        offset = int(request.url.params["offset"])
        requested_offsets.append(offset)
        if offset == 1:
            loans = [{"loanId": "L1", "title": "First"}]
            more = ["Y"]
        else:
            loans = [{"loanId": "L2", "title": "Second"}]
            more = ["N"]
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {"loans": {"loan": loans, "showMore": more}},
            },
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.renew_loans(loan_id="L999", submit=False)
    assert exc_info.value.code == "loan_not_found"
    assert requested_offsets == [1, 2]


def test_p2_26_renew_one_preview_stuck_has_more_is_incomplete() -> None:
    requested_offsets: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/myaccount/loans")
        requested_offsets.append(int(request.url.params["offset"]))
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "loans": {
                        "loan": [{"loanId": "L1", "title": "Repeated"}],
                        "showMore": ["Y"],
                    }
                },
            },
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.renew_loans(loan_id="L999", submit=False)
    assert exc_info.value.code == "library_renew_preview_incomplete"
    assert requested_offsets == [1, 2]


def test_p2_26_get_account_forwards_bulk_offset_and_defaults_compatibly() -> None:
    loan_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(200, json={"status": "ok", "data": {"loans": 1}})
        if request.url.path.endswith("/myaccount/loans"):
            loan_params.append(
                {
                    "type": request.url.params["type"],
                    "bulk": request.url.params["bulk"],
                    "offset": request.url.params["offset"],
                }
            )
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {"loans": {"loan": {"loanId": "L1", "title": "Book"}}},
                },
            )
        return httpx.Response(404)

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    custom = client.get_account(section="loans", loan_type="history", bulk=7, offset=3)
    assert custom["loans"]["count"] == 1
    assert custom["loans"]["loans"][0]["loan_id"] == "L1"
    assert loan_params[-1] == {"type": "history", "bulk": "7", "offset": "3"}

    default = client.get_account()
    assert default["section"] == "summary"
    assert default["loans"]["count"] == 1
    assert loan_params[-1] == {"type": "active", "bulk": "50", "offset": "1"}


def test_p2_26_mcp_get_library_account_exposes_and_forwards_pagination() -> None:
    class FakeLibraryAccount:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def get_account(
            self,
            *,
            section: str = "summary",
            loan_type: str = "active",
            bulk: int = 50,
            offset: int = 1,
        ) -> dict[str, Any]:
            call = {
                "section": section,
                "loan_type": loan_type,
                "bulk": bulk,
                "offset": offset,
            }
            self.calls.append(call)
            return {"ok": True, **call}

    fake = FakeLibraryAccount()
    paths = config.resolve_paths()
    server = build_server(
        paths=paths,
        vault=SessionVault(paths),
        library_account=fake,  # type: ignore[arg-type]
        allow_local_download_server=False,
    )
    tools = asyncio.run(server.list_tools())
    tool = next(item for item in tools if item.name == "get_library_account")
    props = tool.input_schema["properties"]
    assert set(props) >= {"section", "loan_type", "offset", "bulk"}
    assert props["offset"]["default"] == 1
    assert props["offset"]["minimum"] == 1
    assert props["offset"]["description"]
    assert props["bulk"]["default"] == 50
    assert props["bulk"]["minimum"] == 1
    assert props["bulk"]["maximum"] == 100
    assert props["bulk"]["description"]

    custom = asyncio.run(
        server.call_tool(
            "get_library_account",
            {"section": "loans", "loan_type": "history", "offset": 3, "bulk": 7},
        )
    )
    assert custom.is_error is False
    assert fake.calls[-1] == {
        "section": "loans",
        "loan_type": "history",
        "bulk": 7,
        "offset": 3,
    }

    default = asyncio.run(server.call_tool("get_library_account", {}))
    assert default.is_error is False
    assert fake.calls[-1] == {
        "section": "summary",
        "loan_type": "active",
        "bulk": 50,
        "offset": 1,
    }

    with pytest.raises(ToolError, match="less than or equal to 100"):
        asyncio.run(server.call_tool("get_library_account", {"bulk": 101}))
    with pytest.raises(ToolError, match="greater than or equal to 1"):
        asyncio.run(server.call_tool("get_library_account", {"offset": 0}))
