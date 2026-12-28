"""Regression tests for Issue #15 V-06: school-wide announcement short pages."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient, _effective_page_size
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


def _bulletins(count: int, offset: int = 0) -> list[dict[str, Any]]:
    return [
        {"id": index, "title": f"Bulletin {index}"}
        for index in range(offset, offset + count)
    ]


def _announcements_client(
    payload: dict[str, Any],
) -> tuple[TronClassClient, list[dict[str, str]]]:
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/org-bulletin/bulletins":
            return httpx.Response(404)
        calls.append(dict(request.url.params))
        return httpx.Response(200, json=payload)

    client = TronClassClient(
        TronClassHttpClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handler))
    )
    return client, calls


@pytest.mark.parametrize(
    ("page", "page_size", "payload", "expected_count"),
    [
        (
            2,
            20,
            {"total": 25, "bulletins": _bulletins(5, offset=20)},
            5,
        ),
        (
            1,
            20,
            {"bulletins": _bulletins(3)},
            3,
        ),
        (
            2,
            50,
            {"total": 35, "bulletins": _bulletins(15, offset=20)},
            15,
        ),
    ],
)
def test_v06_short_pages_do_not_report_has_more(
    page: int,
    page_size: int,
    payload: dict[str, Any],
    expected_count: int,
) -> None:
    tc, calls = _announcements_client(payload)

    result = tc.list_announcements(course_id=0, page=page, page_size=page_size)

    # A cold short page with no page_size can be a full page at a lower
    # server cap. One check of page one is allowed, a repeated page is terminal.
    assert calls == [
        {"page": str(n), "page_size": str(page_size), "conditions": "{}"}
        for n in ([page, 1] if page > 1 else [1])
    ]
    assert result["count"] == expected_count
    assert result["has_more"] is False


def test_v06_first_page_short_page_with_more_total_still_reports_has_more() -> None:
    tc, _ = _announcements_client(
        {"total": 25, "bulletins": _bulletins(5)}
    )

    result = tc.list_announcements(course_id=0, page=1, page_size=20)

    assert result["count"] == 5
    assert result["has_more"] is True


@pytest.mark.parametrize(
    ("page", "requested_page_size", "payload", "expected_has_more"),
    [
        (
            2,
            50,
            {"page_size": 20, "total": 30, "bulletins": _bulletins(5, offset=20)},
            True,
        ),
        (
            2,
            50,
            {"page_size": 20, "total": 15, "bulletins": _bulletins(5, offset=20)},
            False,
        ),
        (
            2,
            20,
            {"total": 15, "bulletins": _bulletins(5, offset=20)},
            False,
        ),
        (
            2,
            20,
            {"total": 45, "bulletins": _bulletins(5, offset=20)},
            True,
        ),
    ],
)
def test_v06_pages_after_first_use_declared_or_requested_page_size(
    page: int,
    requested_page_size: int,
    payload: dict[str, Any],
    expected_has_more: bool,
) -> None:
    tc, _ = _announcements_client(payload)

    result = tc.list_announcements(
        course_id=0,
        page=page,
        page_size=requested_page_size,
    )

    assert result["has_more"] is expected_has_more


@pytest.mark.parametrize(
    "invalid_total",
    [True, False, "abc", "-1", 1.5, -1, []],
)
def test_v06_invalid_total_is_ignored(invalid_total: Any) -> None:
    tc, _ = _announcements_client(
        {"total": invalid_total, "bulletins": []}
    )

    result = tc.list_announcements(course_id=0, page=1, page_size=20)

    assert result["has_more"] is False


@pytest.mark.parametrize(
    ("payload", "expected_has_more"),
    [
        (
            {"pages": 1, "total": 25, "bulletins": _bulletins(5)},
            False,
        ),
        (
            {"total_pages": "1", "total": 25, "bulletins": _bulletins(5)},
            False,
        ),
        (
            {
                "pages": 2,
                "total_pages": 1,
                "total": 5,
                "bulletins": _bulletins(5),
            },
            True,
        ),
    ],
)
def test_v06_declared_pages_take_priority_over_total(
    payload: dict[str, Any],
    expected_has_more: bool,
) -> None:
    tc, _ = _announcements_client(payload)

    result = tc.list_announcements(course_id=0, page=1, page_size=20)

    assert result["has_more"] is expected_has_more


def test_v06_full_page_without_total_still_reports_has_more() -> None:
    tc, _ = _announcements_client({"bulletins": _bulletins(20)})

    result = tc.list_announcements(course_id=0, page=1, page_size=20)

    assert result["has_more"] is True


def test_v06_effective_page_size_default_semantics_are_unchanged() -> None:
    records = _bulletins(5)

    assert (
        _effective_page_size({}, requested_page_size=20, page_records=records) == 5
    )
    assert (
        _effective_page_size(
            {"page_size": 20},
            requested_page_size=50,
            page_records=records,
        )
        == 20
    )
    assert _effective_page_size({}, requested_page_size=20) == 20
