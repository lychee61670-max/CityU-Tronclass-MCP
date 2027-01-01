"""Tests for sanitized API probe redaction."""

from __future__ import annotations

import json

import httpx

from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.probe import run_probe, sanitize_structure
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def test_sanitize_structure_redacts_pii() -> None:
    payload = {
        "id": 12345,
        "name": "Alice Wong",
        "user_no": "B00000155",
        "email": "fixture49@example.invalid",
        "token": "secret-jwt",
        "avatar_url": "https://tronclass.cityu.edu.mo/avatar/123?token=abc",
        "portal_url": "https://tronclass.cityu.edu.mo/app/123?token=abc",
        "courses": [
            {"id": 99, "name": "Software Engineering", "updated_at": "2026-09-01T10:00:00Z"}
        ],
    }
    sanitized = sanitize_structure(payload)
    dumped = json.dumps(sanitized)
    for secret in ("Alice", "B00000155", "fixture49@example.invalid", "secret-jwt", "token=abc", "Software Engineering"):
        assert secret not in dumped
    assert sanitized["name"] == "<redacted>"
    assert sanitized["user_no"] == "<redacted>"
    assert sanitized["avatar_url"] == "<redacted>"
    assert sanitized["portal_url"] == "<url host=tronclass.cityu.edu.mo path=/app/123>"


def test_run_probe_sanitized_output(isolated_env) -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-sess", domain="tronclass.cityu.edu.mo")],
            auth_method="cookie_import",
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/my-courses":
            return httpx.Response(200, json={"courses": [{"id": 777, "name": "Private Course"}]})
        if request.url.path == "/api/user":
            return httpx.Response(200, json={"id": 1, "name": "Student Private Name", "user_no": "B00000252"})
        if request.url.path == "/user/index":
            return httpx.Response(200, text='<a href="/api/user/apps?secret=1">Apps</a>')
        return httpx.Response(404)

    http_client = TronClassHttpClient(vault, rpm=600, transport=httpx.MockTransport(handler))
    report = run_probe(http_client)
    serialized = json.dumps(report, ensure_ascii=False)

    assert "Student Private Name" not in serialized
    assert "B00000252" not in serialized
    assert "Private Course" not in serialized
    assert "secret=1" not in serialized
    assert "/api/user/{uid}" in report["user_index_discovered_paths"]
    assert any(item["path"] == "/api/courses/{course_id}" for item in report["sample_course_endpoints"])
