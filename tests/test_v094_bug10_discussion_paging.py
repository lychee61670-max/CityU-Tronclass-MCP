"""Regression tests for Issue #14 BUG-10: discussion reply pagination."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from cityu_tronclass_mcp.config import resolve_paths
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
                    domain="tronclass.cityu.edu.mo",
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _replies(ids: list[int]) -> list[dict[str, Any]]:
    return [{"id": reply_id, "content": f"reply {reply_id}"} for reply_id in ids]


def _make_client(payloads: Any) -> tuple[TronClassClient, list[dict[str, str]]]:
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/topics/77":
            return httpx.Response(404)
        params = dict(request.url.params)
        calls.append(params)
        payload = payloads(params) if callable(payloads) else payloads
        return httpx.Response(200, json=payload)

    client = TronClassClient(
        TronClassHttpClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handler))
    )
    return client, calls


def test_bug10_local_truncation_forces_has_more_true(isolated_env: Path) -> None:
    payload = {
        "id": 77,
        "title": "Topic",
        "reply_count": 5,
        "has_more": False,
        "replies": _replies([1, 2, 3, 4, 5]),
    }
    tc, _ = _make_client(payload)
    result = tc.get_discussion_topic(77, limit=2)

    assert [reply["reply_id"] for reply in result["replies"]] == [1, 2]
    assert result["reply_count"] == 2
    assert result["has_more"] is True
    assert result["offset"] == 0
    assert result["limit"] == 2


def test_bug10_offset_is_applied_when_upstream_ignores_offset_with_total(
    isolated_env: Path,
) -> None:
    payload = {
        "id": 77,
        "title": "Topic",
        "reply_count": 5,
        "has_more": False,
        "replies": _replies([1, 2, 3, 4, 5]),
    }
    tc, calls = _make_client(payload)

    second = tc.get_discussion_topic(77, offset=2, limit=2)
    assert [reply["reply_id"] for reply in second["replies"]] == [3, 4]
    assert second["reply_count"] == 2
    assert second["has_more"] is True
    assert second["offset"] == 2
    assert second["limit"] == 2

    last = tc.get_discussion_topic(77, offset=4, limit=2)
    assert [reply["reply_id"] for reply in last["replies"]] == [5]
    assert last["reply_count"] == 1
    assert last["has_more"] is False

    assert calls[0]["offset"] == "2"
    assert calls[0]["limit"] == "2"
    assert calls[1]["offset"] == "4"
    assert calls[1]["limit"] == "2"


def test_bug10_offset_is_applied_when_upstream_ignores_offset_without_total(
    isolated_env: Path,
) -> None:
    payload = {
        "id": 77,
        "title": "Topic",
        "replies": _replies([1, 2, 3, 4, 5]),
    }
    tc, _ = _make_client(payload)
    result = tc.get_discussion_topic(77, offset=2, limit=2)

    assert [reply["reply_id"] for reply in result["replies"]] == [3, 4]
    assert result["reply_count"] == 2
    assert result["has_more"] is True


def test_bug10_server_paginated_replies_are_not_offset_twice(isolated_env: Path) -> None:
    def payloads(params: dict[str, str]) -> dict[str, Any]:
        if params["offset"] == "2":
            return {
                "id": 77,
                "title": "Topic",
                "reply_count": 5,
                "has_more": True,
                "replies": _replies([3, 4]),
            }
        return {
            "id": 77,
            "title": "Topic",
            "reply_count": 5,
            "has_more": False,
            "replies": _replies([5]),
        }

    tc, _ = _make_client(payloads)

    second = tc.get_discussion_topic(77, offset=2, limit=2)
    assert [reply["reply_id"] for reply in second["replies"]] == [3, 4]
    assert second["reply_count"] == 2
    assert second["has_more"] is True

    third = tc.get_discussion_topic(77, offset=4, limit=2)
    assert [reply["reply_id"] for reply in third["replies"]] == [5]
    assert third["reply_count"] == 1
    assert third["has_more"] is False


def test_bug10_server_short_page_is_not_sliced_empty(isolated_env: Path) -> None:
    payload = {
        "id": 77,
        "title": "Topic",
        "reply_count": 3,
        "replies": _replies([3]),
    }
    tc, _ = _make_client(payload)
    result = tc.get_discussion_topic(77, offset=2, limit=2)

    assert [reply["reply_id"] for reply in result["replies"]] == [3]
    assert result["reply_count"] == 1
    assert result["has_more"] is False


def test_bug10_offset_honored_but_limit_ignored_truncates_prefix(
    isolated_env: Path,
) -> None:
    payload = {
        "id": 77,
        "title": "Topic",
        "reply_count": 5,
        "has_more": False,
        "replies": _replies([3, 4, 5]),
    }
    tc, _ = _make_client(payload)
    result = tc.get_discussion_topic(77, offset=2, limit=2)

    assert [reply["reply_id"] for reply in result["replies"]] == [3, 4]
    assert result["reply_count"] == 2
    assert result["has_more"] is True


def test_bug10_clamps_offset_and_limit_and_keeps_reply_count(
    isolated_env: Path,
) -> None:
    payload = {
        "id": 77,
        "title": "Topic",
        "reply_count": 250,
        "replies": _replies(list(range(1, 251))),
    }
    tc, calls = _make_client(payload)
    result = tc.get_discussion_topic(77, offset=-5, limit=999)

    assert result["offset"] == 0
    assert result["limit"] == 200
    assert result["reply_count"] == 200
    assert result["has_more"] is True
    assert len(result["replies"]) == 200
    assert calls[0]["offset"] == "0"
    assert calls[0]["limit"] == "200"

    clamped_low = tc.get_discussion_topic(77, offset=-1, limit=0)
    assert clamped_low["offset"] == 0
    assert clamped_low["limit"] == 1
    assert clamped_low["reply_count"] == 1
    assert clamped_low["has_more"] is True
