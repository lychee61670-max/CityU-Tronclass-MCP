"""Regression tests for Issue #14 BUG-43: probe URL parsing on bracketed placeholder hosts."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp import probe as probe_module
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.probe import (
    _extract_sanitized_nav_paths,
    _probe_json_endpoint,
    _safe_urlparse,
    probe_urp_timetable,
    sanitize_structure,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

PLACEHOLDER_URL = "https://[your-host]:8080/api"
URP_TIMETABLE_URL = "https://urp.cityu.edu.mo/TeachingTimetable"


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="session", value="tc-secret", domain=config.TRONCLASS_HOST),
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp-secret",
                    domain=config.URP_HOST,
                ),
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _make_client(handler: Any) -> TronClassHttpClient:
    return TronClassHttpClient(
        _seed_vault(),
        rpm=60000,
        transport=httpx.MockTransport(handler),
    )


def test_safe_urlparse_handles_placeholder_brackets() -> None:
    parsed = _safe_urlparse(PLACEHOLDER_URL)

    assert parsed.scheme == "https"
    assert parsed.hostname == "your-host"
    assert parsed.path == "/api"


def test_safe_urlparse_keeps_valid_ipv6_urls() -> None:
    parsed = _safe_urlparse("https://[::1]:8080/api?x=1#frag")

    assert parsed.hostname == "::1"
    assert parsed.path == "/api"
    assert parsed.query == "x=1"
    assert parsed.fragment == "frag"


def test_sanitize_structure_does_not_raise_on_placeholder_url() -> None:
    schema = sanitize_structure({"base_url": PLACEHOLDER_URL, "nested": [PLACEHOLDER_URL]})

    assert schema["base_url"] == "<url host=your-host path=/api>"
    assert schema["nested"]["sample_item_schema"] == "<url host=your-host path=/api>"


def test_extract_sanitized_nav_paths_does_not_raise_on_placeholder_url() -> None:
    paths = _extract_sanitized_nav_paths(
        '<a href="https://[your-host]:8080/api/users/F2024001234">x</a>'
    )

    assert paths
    assert all("F2024001234" not in path for path in paths)


def test_probe_json_endpoint_keeps_schema_when_payload_contains_placeholder_url() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"base_url": PLACEHOLDER_URL, "courses": []},
        )

    result = _probe_json_endpoint(_make_client(handler), "/api/my-courses")

    assert result["status_code"] == 200
    assert result["schema"] != "<non_json_body>"
    assert result["schema"]["base_url"] == "<url host=your-host path=/api>"


def test_probe_json_endpoint_still_reports_invalid_json_body() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="<html>not json</html>",
            headers={"Content-Type": "application/json"},
        )

    result = _probe_json_endpoint(_make_client(handler), "/api/my-courses")

    assert result["schema"] == "<non_json_body>"


def test_probe_json_endpoint_only_catches_json_value_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"courses": []})

    def broken_sanitize(_payload: Any) -> Any:
        raise ValueError("sanitization bug")

    monkeypatch.setattr(probe_module, "sanitize_structure", broken_sanitize)

    with pytest.raises(ValueError, match="sanitization bug"):
        _probe_json_endpoint(_make_client(handler), "/api/my-courses")


def test_probe_urp_timetable_handles_placeholder_iframe_src() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == config.TRONCLASS_HOST:
            if request.url.path == "/user/index":
                return httpx.Response(
                    200,
                    text="<html><script>loadApps(1, 2, 'UID123')</script></html>",
                )
            if request.url.path == "/api/my-courses":
                return httpx.Response(200, json={"courses": []})
            if request.url.path == "/api/my-semesters":
                return httpx.Response(200, json={"semesters": []})
            if request.url.path.endswith("/permissions"):
                return httpx.Response(
                    200,
                    json={
                        "groups": [
                            {
                                "apps": [
                                    {
                                        "name": "課表",
                                        "url": URP_TIMETABLE_URL,
                                    }
                                ]
                            }
                        ]
                    },
                )
            return httpx.Response(404, json={"error": "not found"})
        if request.url.host == config.URP_HOST:
            return httpx.Response(
                200,
                text=(
                    "<html><body>"
                    '<iframe src="https://[your-host]:8080/api/embed"></iframe>'
                    '<iframe src="/local/frame"></iframe>'
                    "</body></html>"
                ),
                headers={"Content-Type": "text/html; charset=utf-8"},
            )
        return httpx.Response(500, text="unexpected host")

    result = probe_urp_timetable(_make_client(handler))

    assert result["status"] == "ok"
    assert result["iframe_paths"] == ["/api/embed", "/local/frame"]
