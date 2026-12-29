"""Regression tests for Issue #12 P1-14 public-source residuals."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import calendar_public, registry_public
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_public import get_library_hours


@pytest.mark.parametrize(
    "link",
    [
        "https://evil.example.com/notices/1/",
        "http://registry.cityu.edu.mo/notices/1/",
        "https://registry.cityu.edu.mo:bad/notices/1/",
    ],
)
def test_registry_post_link_must_use_allowed_https_host(link: str) -> None:
    with pytest.raises(AppError) as exc_info:
        registry_public.parse_registry_post({"id": 1, "link": link})

    assert exc_info.value.code == "disallowed_registry_host"


def test_library_3xx_missing_location_is_not_reported_as_too_many_redirects() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                302,
                headers={"Location": "/services/openinghours1.html"},
            )
        return httpx.Response(304)

    with pytest.raises(AppError) as exc_info:
        get_library_hours(transport=httpx.MockTransport(handler))

    assert exc_info.value.code == "missing_location"
    assert calls == 2


def test_calendar_3xx_blank_location_raises_explicit_error() -> None:
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(302, headers={"Location": "   "})
    )

    with pytest.raises(AppError) as exc_info:
        calendar_public.fetch_calendar_index(transport=transport)

    assert exc_info.value.code == "missing_location"


def test_registry_3xx_without_location_raises_explicit_error() -> None:
    transport = httpx.MockTransport(lambda _request: httpx.Response(301))

    with pytest.raises(AppError) as exc_info:
        registry_public.list_registry_forms(transport=transport)

    assert exc_info.value.code == "missing_location"


def test_public_redirect_loop_still_reports_too_many_redirects() -> None:
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(302, headers={"Location": "/loop"})
    )

    with pytest.raises(AppError) as exc_info:
        calendar_public.fetch_calendar_index(transport=transport)

    assert exc_info.value.code == "too_many_redirects"


def test_calendar_and_registry_still_reject_disallowed_redirect_hosts() -> None:
    external = "https://evil.example.com/next"

    with pytest.raises(AppError) as calendar_exc:
        calendar_public.fetch_calendar_index(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(302, headers={"Location": external})
            )
        )
    assert calendar_exc.value.code == "disallowed_calendar_host"

    with pytest.raises(AppError) as registry_exc:
        registry_public.list_registry_forms(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(302, headers={"Location": external})
            )
        )
    assert registry_exc.value.code == "disallowed_registry_host"


def test_calendar_cache_lock_serializes_threads(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cal-cache"
    cache_dir.mkdir()
    first_entered = threading.Event()
    second_before_lock = threading.Event()
    second_entered = threading.Event()
    release_first = threading.Event()
    order: list[str] = []

    def first() -> None:
        with calendar_public._calendar_cache_lock(cache_dir):
            order.append("first")
            first_entered.set()
            assert release_first.wait(2.0)

    def second() -> None:
        assert first_entered.wait(2.0)
        second_before_lock.set()
        with calendar_public._calendar_cache_lock(cache_dir):
            order.append("second")
            second_entered.set()

    first_thread = threading.Thread(target=first)
    second_thread = threading.Thread(target=second)
    first_thread.start()
    second_thread.start()
    try:
        assert first_entered.wait(1.0)
        assert second_before_lock.wait(1.0)
        assert second_entered.wait(0.2) is False
        release_first.set()
        assert second_entered.wait(2.0)
    finally:
        release_first.set()
        first_thread.join(2.0)
        second_thread.join(2.0)

    assert order == ["first", "second"]
    assert not first_thread.is_alive()
    assert not second_thread.is_alive()


def test_calendar_cache_lock_blocks_other_processes(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cal-cache"
    cache_dir.mkdir()
    lock_path = calendar_public._calendar_cache_lock_path(cache_dir)
    src_dir = Path(calendar_public.__file__).resolve().parents[1]
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(src_dir), existing_pythonpath) if part
    )
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from cityu_tronclass_mcp.vault import _cross_process_lock\n"
        "with _cross_process_lock(Path(sys.argv[1]), timeout=5.0):\n"
        "    print('locked', flush=True)\n"
        "    sys.stdin.readline()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    entered = threading.Event()
    finished = threading.Event()
    attempted = threading.Event()

    def contender() -> None:
        attempted.set()
        with calendar_public._calendar_cache_lock(cache_dir):
            entered.set()
        finished.set()

    thread = threading.Thread(target=contender)
    started = False
    try:
        assert proc.stdout is not None
        ready = proc.stdout.readline().strip()
        assert ready == "locked", "helper process failed to acquire the calendar cache lock"
        thread.start()
        started = True
        assert attempted.wait(1.0)
        assert not entered.wait(0.2)
        assert proc.stdin is not None
        proc.stdin.write("\n")
        proc.stdin.flush()
        assert entered.wait(3.0)
        thread.join(3.0)
        assert finished.is_set()
        assert not thread.is_alive()
    finally:
        if proc.stdin is not None and not proc.stdin.closed:
            with contextlib.suppress(OSError):
                proc.stdin.close()
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3.0)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()
        if started:
            thread.join(1.0)


def test_read_calendar_pdf_holds_cache_lock_for_cleanup_download_and_parse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index_url = "https://www.cityu.edu.mo/calendar"
    pdf_url = "https://www.cityu.edu.mo/2026-2027-calendar.pdf"
    index_html = f'<a href="{pdf_url}">2026-2027 校曆</a>'

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/calendar":
            return httpx.Response(200, text=index_html)
        return httpx.Response(404)

    cache_dir = tmp_path / "cal-cache"
    original_lock = calendar_public._calendar_cache_lock
    original_purge = calendar_public._purge_expired_calendar_cache
    lock_depth = [0]
    cleanup_depths: list[int] = []
    download_depths: list[int] = []
    read_depths: list[int] = []

    @contextlib.contextmanager
    def tracked_lock(target: Path):
        with original_lock(target):
            lock_depth[0] += 1
            try:
                yield
            finally:
                lock_depth[0] -= 1

    def tracked_purge(target: Path, ttl: int) -> None:
        cleanup_depths.append(lock_depth[0])
        original_purge(target, ttl)

    def fake_download(url: str, dest_path: Path, **kwargs: object):
        download_depths.append(lock_depth[0])
        dest_path.write_bytes(b"%PDF-1.4 fake calendar")
        return dest_path, {}, url

    class FakePage:
        def extract_text(self) -> str:
            return "Academic calendar text " * 5

    class FakeReader:
        def __init__(self, _path: str) -> None:
            read_depths.append(lock_depth[0])
            self.pages = [FakePage()]

    monkeypatch.setattr(calendar_public, "_calendar_cache_lock", tracked_lock)
    monkeypatch.setattr(calendar_public, "_purge_expired_calendar_cache", tracked_purge)
    monkeypatch.setattr(calendar_public, "stream_download_verified", fake_download)
    monkeypatch.setattr(calendar_public, "PdfReader", FakeReader)

    result = calendar_public.read_calendar_pdf(
        academic_year="2026-2027",
        track="regular",
        cache_dir=cache_dir,
        index_url=index_url,
        transport=httpx.MockTransport(handler),
    )

    assert result["ok"] is True
    assert cleanup_depths == [1]
    assert download_depths == [1]
    assert read_depths == [1]
    assert (cache_dir / ".calendar-cache.lock").exists()


def test_registry_numeric_headers_require_ascii_digits() -> None:
    class FakeResponse:
        def __init__(self, headers: dict[str, str]) -> None:
            self.headers = headers

    unicode_resp = FakeResponse({"X-WP-Total": "٦٤", "X-WP-TotalPages": "٧"})
    assert registry_public._wp_header_count(unicode_resp, "X-WP-Total") is None
    assert registry_public._wp_header_count(unicode_resp, "X-WP-TotalPages") is None

    ascii_resp = FakeResponse({"X-WP-Total": "64", "X-WP-TotalPages": "7"})
    assert registry_public._wp_header_count(ascii_resp, "X-WP-Total") == 64
    assert registry_public._wp_header_count(ascii_resp, "X-WP-TotalPages") == 7


def test_calendar_cache_lock_translates_vault_lock_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def raise_locked(*_args: object, **_kwargs: object):
        raise AppError("vault_locked", "本地會話鎖定逾時。")

    monkeypatch.setattr(calendar_public, "_cross_process_lock", raise_locked)
    with pytest.raises(AppError) as exc_info, calendar_public._calendar_cache_lock(tmp_path):
        pass
    assert exc_info.value.code == "calendar_cache_busy"
