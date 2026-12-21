"""Offline regression tests for Issue #13 P1-12 download login heuristics."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    _looks_like_login_html,
    _should_check_login_html,
    stream_download_verified,
)

REAL_LOGIN_HTML = (
    b"<html><head><title>CityU Login</title></head><body>"
    b"<form action='https://tcidentity.cityu.edu.mo/cas/login' method='post'>"
    b"<input name='username'><input type='password' name='password'>"
    b"<button>Sign in</button></form></body></html>"
)


@pytest.mark.parametrize(
    "body",
    [
        (
            b"<html><head><title>Cataloging and Metadata</title></head>"
            b"<body><h1>Week 1</h1><p>Cataloging digital collections.</p></body></html>"
        ),
        (
            b"<html><head><title>Authentication Notes</title></head><body>"
            b"<p>Please login is only discussed as an example in these notes.</p>"
            b"</body></html>"
        ),
    ],
)
def test_p112_heuristic_ignores_login_substrings_and_discussion_text(body: bytes) -> None:
    assert _looks_like_login_html(body) is False


@pytest.mark.parametrize(
    "body",
    [
        REAL_LOGIN_HTML,
        b"<html><head><title>Sign-in</title></head><body>Welcome</body></html>",
        b"<html><body><p>Please login to continue</p></body></html>",
        b"<html><body><form><input type='password'><button>Continue</button></form></body></html>",
    ],
)
def test_p112_heuristic_still_detects_real_login_pages(body: bytes) -> None:
    assert _looks_like_login_html(body) is True


def test_p112_context_exemptions_cover_attachments_cookieless_and_text_targets() -> None:
    assert not _should_check_login_html(
        {
            "content-type": "text/html",
            "content-disposition": 'attachment; filename="opaque.bin"',
        },
        final_url="https://tcmedia.cityu.edu.mo/download",
        filename_hint="opaque.bin",
        has_cookies=True,
    )
    assert not _should_check_login_html(
        {"content-type": "text/html"},
        final_url="https://tcmedia.cityu.edu.mo/signed/object",
        filename_hint="opaque.bin",
        has_cookies=False,
    )
    for name in ("web_auth_lab.html", "notes.md", "script.py", "app.tsx", "Lesson.JAVA"):
        assert not _should_check_login_html(
            {"content-type": "text/html"},
            final_url="https://tcmedia.cityu.edu.mo/download",
            filename_hint=name,
            has_cookies=True,
        )
    assert _should_check_login_html(
        {"content-type": "text/html"},
        final_url="https://tcmedia.cityu.edu.mo/download",
        filename_hint="archive.zip",
        has_cookies=True,
    )


def test_p112_stream_allows_exempt_downloads_and_blocks_real_login(tmp_path: Path) -> None:
    def run(
        *,
        cookies: httpx.Cookies | None,
        filename: str,
        headers: dict[str, str],
    ) -> Path:
        transport = httpx.MockTransport(
            lambda _request: httpx.Response(200, content=REAL_LOGIN_HTML, headers=headers)
        )
        dest = tmp_path / f"{filename or 'object'}.bin"
        path, _response_headers, _final_url = stream_download_verified(
            "https://tcmedia.cityu.edu.mo/download",
            dest,
            allowed_hosts=config.ALLOWED_MEDIA_HOSTS,
            max_bytes=1024 * 1024,
            cookies=cookies,
            transport=transport,
            expect_pdf=False,
            filename_hint=filename,
        )
        return path

    cookies = httpx.Cookies()
    cookies.set("session", "media-secret", domain="tcmedia.cityu.edu.mo")

    assert run(cookies=None, filename="object", headers={"Content-Type": "text/html"}).exists()
    assert run(cookies=cookies, filename="lab.html", headers={"Content-Type": "text/html"}).exists()
    assert run(
        cookies=cookies,
        filename="opaque",
        headers={
            "Content-Type": "text/html",
            "Content-Disposition": 'attachment; filename="object.bin"',
        },
    ).exists()

    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            content=REAL_LOGIN_HTML,
            headers={"Content-Type": "text/html"},
        )
    )
    with pytest.raises(AppError) as exc_info:
        stream_download_verified(
            "https://tcmedia.cityu.edu.mo/download",
            tmp_path / "private.zip",
            allowed_hosts=config.ALLOWED_MEDIA_HOSTS,
            max_bytes=1024 * 1024,
            cookies=cookies,
            transport=transport,
            expect_pdf=False,
            filename_hint="private.zip",
        )
    assert exc_info.value.code == "not_authenticated"
