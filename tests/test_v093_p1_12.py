"""Regression tests for Issue #13 P1-12: HTML/code courseware misclassified as login pages."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import config, materials
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    TronClassHttpClient,
    _looks_like_login_html,
    _should_check_login_html,
    stream_download_verified,
)
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

LOGIN_LAB_HTML = (
    b"<!doctype html><html><head><title>Web Authentication Lab</title></head>"
    b"<body><h1>Login form lab</h1>"
    b"<form action='/lab/login' method='post'>"
    b"<input name='username'><input type='password' name='password'>"
    b"<button type='submit'>Sign in</button></form>"
    b"<p>This courseware page demonstrates a login flow.</p></body></html>"
)

LOGIN_MARKDOWN = (
    b"# Authentication Notes\n\n"
    b"Example HTML snippet containing login terms:\n\n"
    b"```html\n<html><title>Login</title><form><input type='password'></form></html>\n```\n\n"
    b"Please login is only discussed as an example in these notes.\n"
)

LOGIN_CODE = (
    b'sample = "<html><title>Login</title><form><input type=\\"password\\"></form></html>"\n'
    b'print("login page fixture")\n'
)

REAL_LOGIN_HTML = (
    "<html><head><title>登入</title></head><body>"
    "<form action='https://tcidentity.cityu.edu.mo/cas/login' method='post'>"
    "<input name='username'><input type='password' name='password'>"
    "<button>登入</button></form></body></html>"
).encode()

REAL_LOGIN_HTML_UTF8 = REAL_LOGIN_HTML.decode()


def _seed_vault(vault: SessionVault) -> None:
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-secret", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )


def _seed_external_vault(vault: SessionVault) -> None:
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="session", value="tc-secret", domain=config.TRONCLASS_HOST),
                StoredCookie(name="ASP.NET_SessionId", value="urp-secret", domain=config.URP_HOST),
            ],
            auth_method="browser_sso",
        )
    )


def _token_from_link(link: dict[str, object]) -> str:
    return str(link["download_url"]).rsplit("/", 1)[-1]


def _cookie_for_media() -> httpx.Cookies:
    cookies = httpx.Cookies()
    cookies.set("session", "media-secret", domain="tcmedia.cityu.edu.mo")
    return cookies


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (REAL_LOGIN_HTML, True),
        (b"<html><title>Login</title><body>Welcome</body></html>", True),
        (b"<html><body>Please login to continue</body></html>", True),
        ("<html><body>請先登入</body></html>".encode(), True),
        (
            b"<html><body><form action='/search'><input name='username'>"
            b"<input type='submit'></form></body></html>",
            True,
        ),
        (
            b"<html><body><form><input name='email'><button>Sign in</button></form></body></html>",
            True,
        ),
        (
            b"<html><script>window.location.href='https://tcidentity.cityu.edu.mo/cas/login';"
            b"</script></html>",
            True,
        ),
        (
            b"<html><body><form action='/search'><input name='q'><button>Go</button></form>"
            b"<p>How to login and manage sessions.</p></body></html>",
            False,
        ),
        (
            b"<html><head><title>Web Authentication Lab</title></head><body>"
            b"<script>const loginRoute = '/login'; const passwordField = 'type=\"password\"';</script>"
            b"<div hidden><form><input type='password'></form></div>"
            b"<p>This page discusses login flows.</p></body></html>",
            False,
        ),
        (
            b"<html><head><title>Lecture Notes</title></head><body>"
            b"<p>Example: login forms contain an input named password.</p></body></html>",
            False,
        ),
        (LOGIN_MARKDOWN, False),
        (LOGIN_CODE, False),
    ],
)
def test_p1_12_looks_like_login_html_distinguishes_real_and_benign_pages(body: bytes, expected: bool) -> None:
    assert _looks_like_login_html(body) is expected


def test_p1_12_should_check_login_html_context_exemptions() -> None:
    assert _should_check_login_html(
        {"content-type": "text/html"},
        final_url="https://tcmedia.cityu.edu.mo/download",
        filename_hint="archive.zip",
        has_cookies=True,
    )
    assert not _should_check_login_html(
        {"content-type": "text/html", "content-disposition": 'attachment; filename="anything.bin"'},
        final_url="https://tcmedia.cityu.edu.mo/download",
        filename_hint="archive.zip",
        has_cookies=True,
    )
    for expected_name in ("web_auth_lab.html", "notes.md", "script.py", "CODE.JS"):
        assert not _should_check_login_html(
            {"content-type": "text/html"},
            final_url="https://tcmedia.cityu.edu.mo/download",
            filename_hint=expected_name,
            has_cookies=True,
        )
    assert not _should_check_login_html(
        {
            "content-type": "text/html",
            "content-disposition": "inline; filename*=UTF-8''%E8%AC%9B%E7%BE%A9.html",
        },
        final_url="https://tcmedia.cityu.edu.mo/download",
        has_cookies=True,
    )
    assert not _should_check_login_html(
        {"content-type": "text/html"},
        final_url="https://tcmedia.cityu.edu.mo/course/lab.html",
        has_cookies=True,
    )
    assert not _should_check_login_html(
        {"content-type": "text/html"},
        final_url="https://tcmedia.cityu.edu.mo/signed/blob",
        has_cookies=False,
    )
    assert not _should_check_login_html(
        {"content-type": "text/markdown; charset=utf-8"},
        final_url="https://tcmedia.cityu.edu.mo/download",
        has_cookies=True,
    )
    # text/plain is also the default content-type of synthetic test responses; a login-like
    # body there must still be checked when the target has no safe file suffix.
    assert _should_check_login_html(
        {"content-type": "text/plain; charset=utf-8"},
        final_url="https://tcmedia.cityu.edu.mo/download",
        has_cookies=True,
    )


def test_p1_12_stream_download_allows_explicit_files_and_blocks_real_login(
    tmp_path: Path,
) -> None:
    def run_stream(
        *,
        body: bytes,
        headers: dict[str, str],
        filename: str = "",
        cookies: httpx.Cookies | None = None,
        dest_name: str = "download.bin",
        url: str = "https://tcmedia.cityu.edu.mo/download",
    ) -> tuple[Path, str]:
        transport = httpx.MockTransport(lambda _request: httpx.Response(200, content=body, headers=headers))
        dest = tmp_path / dest_name
        path, _headers, final_url = stream_download_verified(
            url,
            dest,
            allowed_hosts=config.ALLOWED_MEDIA_HOSTS,
            max_bytes=1024 * 1024,
            cookies=cookies,
            transport=transport,
            expect_pdf=False,
            filename_hint=filename,
        )
        return path, final_url

    # No-cookie object-storage/private-link download: HTML bytes are the requested object.
    no_cookie_path, _ = run_stream(
        body=REAL_LOGIN_HTML,
        headers={"Content-Type": "text/html"},
        dest_name="object.dat",
    )
    assert no_cookie_path.read_bytes() == REAL_LOGIN_HTML

    # Authenticated download of an expected HTML or Markdown courseware file.
    html_path, _ = run_stream(
        body=LOGIN_LAB_HTML,
        headers={"Content-Type": "text/html"},
        filename="web_auth_lab.html",
        cookies=_cookie_for_media(),
        dest_name="lab.html",
    )
    assert html_path.read_bytes() == LOGIN_LAB_HTML
    dest_suffix_path, _ = run_stream(
        body=LOGIN_LAB_HTML,
        headers={"Content-Type": "text/html"},
        cookies=_cookie_for_media(),
        dest_name="lab_by_dest.html",
    )
    assert dest_suffix_path.read_bytes() == LOGIN_LAB_HTML
    md_path, _ = run_stream(
        body=LOGIN_MARKDOWN,
        headers={"Content-Type": "text/plain; charset=utf-8"},
        filename="notes.md",
        cookies=_cookie_for_media(),
        dest_name="notes.md",
    )
    assert md_path.read_bytes() == LOGIN_MARKDOWN

    # Explicit Content-Disposition attachment is an unambiguous file download.
    attachment_path, _ = run_stream(
        body=REAL_LOGIN_HTML,
        headers={
            "Content-Type": "text/html",
            "Content-Disposition": 'attachment; filename="archive-sample.bin"',
        },
        cookies=_cookie_for_media(),
        dest_name="attachment.bin",
    )
    assert attachment_path.read_bytes() == REAL_LOGIN_HTML

    # Inline Content-Disposition RFC 5987 filename with a safe suffix is also exempt.
    inline_path, _ = run_stream(
        body=REAL_LOGIN_HTML,
        headers={
            "Content-Type": "text/html",
            "Content-Disposition": "inline; filename*=UTF-8''%E8%AC%9B%E7%BE%A9.html",
        },
        cookies=_cookie_for_media(),
        dest_name="inline.html",
        url="https://tcmedia.cityu.edu.mo/get?id=1",
    )
    assert inline_path.read_bytes() == REAL_LOGIN_HTML

    # A real login page for a binary/unknown authenticated target must still be rejected.
    with pytest.raises(AppError) as zip_error:
        run_stream(
            body=REAL_LOGIN_HTML,
            headers={"Content-Type": "text/html"},
            filename="package.zip",
            cookies=_cookie_for_media(),
            dest_name="package.zip",
            url="https://tcmedia.cityu.edu.mo/get",
        )
    assert zip_error.value.code == "not_authenticated"
    assert not list(tmp_path.glob("*.part"))

    with pytest.raises(AppError) as plain_error:
        run_stream(
            body=REAL_LOGIN_HTML,
            headers={"Content-Type": "text/plain; charset=utf-8"},
            cookies=_cookie_for_media(),
            dest_name="unknown.bin",
            url="https://tcmedia.cityu.edu.mo/get",
        )
    assert plain_error.value.code == "not_authenticated"
    assert not list(tmp_path.glob("*.part"))


def test_p1_12_materials_html_markdown_and_code_courseware_download_and_cache(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    signed_requests: list[str] = []

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Week 1",
                            "uploads": [
                                {"id": 501, "name": "web_auth_lab.html", "allow_download": True},
                                {"id": 502, "name": "notes.md", "allow_download": True},
                                {"id": 503, "name": "script.py", "allow_download": True},
                                {"id": 504, "name": "", "allow_download": True},
                                {"id": 505, "name": "signed_lab.html", "allow_download": True},
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/501/blob":
            return httpx.Response(200, content=LOGIN_LAB_HTML, headers={"Content-Type": "text/html"})
        if request.url.path == "/api/uploads/502/blob":
            return httpx.Response(200, content=LOGIN_MARKDOWN, headers={"Content-Type": "text/plain"})
        if request.url.path == "/api/uploads/503/blob":
            return httpx.Response(200, content=LOGIN_CODE, headers={"Content-Type": "text/plain"})
        if request.url.path == "/api/uploads/504/blob":
            return httpx.Response(
                200,
                content=LOGIN_LAB_HTML,
                headers={
                    "Content-Type": "text/html",
                    "Content-Disposition": 'attachment; filename="lab_source.html"',
                },
            )
        if request.url.path == "/api/uploads/505/blob":
            signed_requests.append("blob")
            return httpx.Response(
                302,
                headers={"Location": "https://tcmedia.cityu.edu.mo/signed/signed-lab"},
            )
        return httpx.Response(404)

    def media_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/signed/signed-lab":
            return httpx.Response(200, content=LOGIN_LAB_HTML, headers={"Content-Type": "text/html"})
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    media_transport = httpx.MockTransport(media_handler)
    cache_dir = config.resolve_paths().materials_cache_dir

    def download(upload_id: int, **kwargs: object) -> dict[str, object]:
        return materials.download_and_read_upload(
            vault,
            upload_id,
            course_id=50,
            http_client=client,
            media_transport=media_transport,
            **kwargs,
        )

    html_result = download(501)
    assert html_result["filename"] == "web_auth_lab.html"
    assert html_result["format"] == "html"
    assert "Login form lab" in str(html_result["text"])
    assert html_result["from_cache"] is False
    assert (cache_dir / "upload_501.html").is_file()
    assert not (cache_dir / "upload_501.bin").exists()

    cached_html = download(501)
    assert cached_html["from_cache"] is True
    assert cached_html["filename"] == "web_auth_lab.html"
    assert "Login form lab" in str(cached_html["text"])
    refreshed_html = download(501, refresh=True)
    assert refreshed_html["from_cache"] is False
    assert refreshed_html["filename"] == "web_auth_lab.html"

    md_result = download(502)
    assert md_result["filename"] == "notes.md"
    assert md_result["format"] == "md"
    assert "Authentication Notes" in str(md_result["text"])
    assert (cache_dir / "upload_502.md").is_file()

    code_result = download(503)
    assert code_result["filename"] == "script.py"
    assert code_result["format"] == "py"
    assert "login page fixture" in str(code_result["text"])

    attachment_result = download(504)
    assert attachment_result["filename"] == "lab_source.html"
    assert attachment_result["format"] == "html"
    assert "Login form lab" in str(attachment_result["text"])

    signed_result = download(505)
    assert signed_result["filename"] == "signed_lab.html"
    assert signed_result["format"] == "html"
    assert "Login form lab" in str(signed_result["text"])
    assert signed_requests == ["blob"]
    assert (cache_dir / "upload_505.html").is_file()
    assert not (cache_dir / "upload_505.bin").exists()


def test_p1_12_materials_still_rejects_real_login_intercept_pages(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/51/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Protected",
                            "uploads": [
                                {"id": 511, "name": "lecture.pdf", "allow_download": True},
                                {"id": 512, "name": "archive.zip", "allow_download": True},
                                {"id": 513, "name": "notes.pdf", "allow_download": True},
                                {"id": 514, "name": "slides.pdf", "allow_download": True},
                            ],
                        }
                    ]
                },
            )
        if request.url.path in ("/api/uploads/511/blob", "/api/uploads/512/blob"):
            return httpx.Response(200, content=REAL_LOGIN_HTML, headers={"Content-Type": "text/html"})
        if request.url.path == "/api/uploads/513/blob":
            # Default httpx text response content-type is text/plain; heuristic must still run.
            return httpx.Response(200, text=REAL_LOGIN_HTML_UTF8)
        if request.url.path == "/api/uploads/514/blob":
            return httpx.Response(
                302,
                headers={"Location": "https://tcmedia.cityu.edu.mo/signed/expired"},
            )
        return httpx.Response(404)

    def media_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/signed/expired":
            return httpx.Response(200, content=REAL_LOGIN_HTML, headers={"Content-Type": "text/html"})
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    media_transport = httpx.MockTransport(media_handler)
    cache_dir = config.resolve_paths().materials_cache_dir

    for upload_id in (511, 512, 513, 514):
        with pytest.raises(AppError) as exc_info:
            materials.download_and_read_upload(
                vault,
                upload_id,
                course_id=51,
                http_client=client,
                media_transport=media_transport,
            )
        assert exc_info.value.code == "not_authenticated", upload_id
        assert not list(cache_dir.glob(f"upload_{upload_id}.*"))
        assert not list(cache_dir.glob(f".upload_{upload_id}_*.download"))


def test_p1_12_external_download_links_allow_courseware_and_block_login_pages(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_external_vault(vault)
    http_client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
    )
    broker = DownloadLinkBroker(
        vault,
        http_client=http_client,
        tronclass=TronClassClient(http_client),
        cache_dir=tmp_path,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
    )
    body = {"data": LOGIN_LAB_HTML, "headers": {"Content-Type": "text/html"}}

    broker.media_transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, content=body["data"], headers=body["headers"])
    )
    try:
        for filename, payload, headers, expected_name in (
            ("web_auth_lab.html", LOGIN_LAB_HTML, {"Content-Type": "text/html"}, "web_auth_lab.html"),
            (
                "notes.md",
                LOGIN_MARKDOWN,
                {"Content-Type": "text/plain; charset=utf-8"},
                "notes.md",
            ),
        ):
            broker.media_transport = httpx.MockTransport(
                lambda _request, p=payload, h=headers: httpx.Response(200, content=p, headers=h)
            )
            link = broker.issue_external_url(
                external_url="https://urp.cityu.edu.mo/Edurp.Web/download?file=courseware",
                filename=filename,
                allowed_hosts={config.URP_HOST},
                use_auth_cookies=True,
            )
            prepared = broker.consume_and_prepare(_token_from_link(link))
            try:
                assert prepared.filename == expected_name
                assert prepared.path.read_bytes() == payload
            finally:
                prepared.path.unlink(missing_ok=True)

        # Unauthenticated external/object-storage style link without a suffix: HTML bytes
        # are the downloaded object, extension inferred from Content-Type.
        body["data"] = REAL_LOGIN_HTML
        body["headers"] = {"Content-Type": "text/html"}
        broker.media_transport = httpx.MockTransport(
            lambda _request: httpx.Response(200, content=body["data"], headers=body["headers"])
        )
        link_no_auth = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/public/object",
            filename="object",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=False,
        )
        prepared_no_auth = broker.consume_and_prepare(_token_from_link(link_no_auth))
        try:
            assert prepared_no_auth.filename == "object.html"
            assert prepared_no_auth.path.read_bytes() == REAL_LOGIN_HTML
        finally:
            prepared_no_auth.path.unlink(missing_ok=True)

        # Authenticated external target that is not a text/HTML courseware suffix must
        # still reject a login interception page.
        for filename in ("package.zip", "download"):
            body["data"] = REAL_LOGIN_HTML
            body["headers"] = {"Content-Type": "text/html"}
            link_login = broker.issue_external_url(
                external_url="https://urp.cityu.edu.mo/Edurp.Web/protected?file=1",
                filename=filename,
                allowed_hosts={config.URP_HOST},
                use_auth_cookies=True,
            )
            with pytest.raises(AppError) as login_error:
                broker.consume_and_prepare(_token_from_link(link_login))
            assert login_error.value.code == "not_authenticated"
            assert not list(tmp_path.glob(".agent_ext_*.part"))
    finally:
        broker.close()


def test_p1_12_internal_download_link_accepts_html_courseware(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/60/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Lab",
                            "uploads": [{"id": 601, "name": "web_auth_lab.html", "allow_download": True}],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/601/blob":
            return httpx.Response(200, content=LOGIN_LAB_HTML, headers={"Content-Type": "text/html"})
        return httpx.Response(404)

    http_client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    broker = DownloadLinkBroker(
        vault,
        http_client=http_client,
        tronclass=TronClassClient(http_client),
        cache_dir=tmp_path,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
    )
    try:
        link = broker.issue(upload_id=601, course_id=60, filename="web_auth_lab.html")
        prepared = broker.consume_and_prepare(_token_from_link(link))
        try:
            assert prepared.filename == "web_auth_lab.html"
            assert prepared.path.read_bytes() == LOGIN_LAB_HTML
        finally:
            prepared.path.unlink(missing_ok=True)
    finally:
        broker.close()
