"""Regression tests for Issue #13 privacy and TronClass findings (P1-14..18, P2-10/11/15/19)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import config, privacy, probe
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient, _extract_global_user_id
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

HOME_HTML = "<html><body><script>globalData = { user: { id: 85584 } };</script></body></html>"


def _seed_vault(
    *,
    cookie_value: str = "tc",
    saved_at: str = "2026-09-01T00:00:00+00:00",
    account_hint: str = "B22****34",
    account_key: str = "account-key-1",
    login_lineage_id: str = "lineage-1",
) -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="session",
                    value=cookie_value,
                    domain=config.TRONCLASS_HOST,
                )
            ],
            saved_at=saved_at,
            auth_method="browser_sso",
            account_hint=account_hint,
            account_key=account_key,
            login_lineage_id=login_lineage_id,
        )
    )
    return vault


def test_p1_14_session_cache_key_isolates_accounts_and_blocks_none_cache(isolated_env: Path) -> None:
    vault = _seed_vault(cookie_value="one")
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        if request.url.path == "/user/index":
            request_count += 1
            return httpx.Response(200, text=f"loadApps(1, 2, 'UID{request_count}')")
        if request.url.path.endswith("/permissions"):
            return httpx.Response(200, json={"groups": [{"apps": [{"name": "課表"}]}]})
        return httpx.Response(404)

    http_client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    tc = TronClassClient(http_client)

    assert tc.get_student_uid() == "UID1"
    assert tc.get_student_uid() == "UID1"
    assert request_count == 1

    # Same masked account hint/saved_at, but a different TronClass session cookie must miss cache.
    _seed_vault(cookie_value="two", login_lineage_id="lineage-1", account_key="account-key-1")
    assert tc.get_student_uid() == "UID2"
    assert request_count == 2

    # Same cookie value, but a new login lineage/account key must also miss cache.
    _seed_vault(cookie_value="two", login_lineage_id="lineage-2", account_key="account-key-2")
    assert tc.get_student_uid() == "UID3"
    assert request_count == 3

    # When the session key is unavailable, cache reads/writes are disabled entirely.
    cached_none_calls = 0

    def none_handler(request: httpx.Request) -> httpx.Response:
        nonlocal cached_none_calls
        if request.url.path == "/user/index":
            cached_none_calls += 1
            return httpx.Response(200, text="loadApps(1, 2, 'UIDNONE')")
        return httpx.Response(404)

    none_tc = TronClassClient(
        TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(none_handler))
    )
    none_tc._session_cache_key = lambda: None  # type: ignore[method-assign]
    assert none_tc.get_student_uid() == "UIDNONE"
    assert none_tc.get_student_uid() == "UIDNONE"
    assert cached_none_calls == 2
    assert none_tc._cached_uid is None


def test_p1_14_logout_does_not_return_stale_app_cache_and_analytics_invalidates(
    isolated_env: Path,
) -> None:
    vault = _seed_vault()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=HOME_HTML)
        if request.url.path == "/user/index":
            return httpx.Response(200, text="loadApps(1, 2, 'UID9')")
        if request.url.path == "/api/users/UID9/permissions":
            return httpx.Response(
                200,
                json={
                    "groups": [
                        {
                            "traditional_name": "學生",
                            "applications": [{"name": "私人應用", "url": "https://urp.cityu.edu.mo/app"}],
                        }
                    ]
                },
            )
        if request.url.path == "/api/stat/students/85584/courses/49190":
            return httpx.Response(
                302,
                headers={
                    "Location": "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login"
                },
            )
        return httpx.Response(404)

    tc = TronClassClient(TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler)))
    apps = tc.list_campus_apps()
    assert apps["app_count"] == 1
    assert "私人應用" in json.dumps(apps, ensure_ascii=False)

    vault.clear()
    with pytest.raises(AppError) as logged_out:
        tc.list_campus_apps()
    assert logged_out.value.code == "not_authenticated"

    # Even a stale cache entry keyed by None must never be served while logged out.
    vault = _seed_vault()
    tc = TronClassClient(TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler)))
    tc._cached_permissions = (
        {"groups": [{"apps": [{"name": "舊快取"}]}]},
        "https://tronclass.cityu.edu.mo:8082/old",
        time.monotonic(),
        None,
    )
    vault.clear()
    with pytest.raises(AppError) as none_key:
        tc.list_campus_apps()
    assert none_key.value.code == "not_authenticated"

    # Analytics not_authenticated must invalidate any cached internal user ID.
    vault = _seed_vault()
    tc = TronClassClient(TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler)))
    assert tc._get_internal_user_id() == "85584"
    assert tc._cached_internal_uid is not None
    with pytest.raises(AppError) as analytics_auth:
        tc.get_course_learning_analytics(49190)
    assert analytics_auth.value.code == "not_authenticated"
    assert tc._cached_internal_uid is None


def test_p1_15_privacy_sensitive_keys_plural_container_and_profile_whitelist(
    isolated_env: Path,
) -> None:
    for key in (
        "user_id",
        "created_by_id",
        "createdById",
        "author_id",
        "patron_id",
        "patronId",
        "student_name",
        "studentName",
        "username",
        "applicant_name",
        "e-mail",
        "e_mail_address",
        "emails",
        "phones",
        "tokens",
        "passwords",
    ):
        assert privacy.is_sensitive_key(key), key
    for key in ("course_name", "department_name", "instructor_name", "SirName"):
        assert not privacy.is_sensitive_key(key), key

    payload = {
        "user_id": 85584,
        "created_by_id": 999,
        "author_id": 888,
        "patron_id": "P12345",
        "student_name": "陳大文",
        "username": "B22091234",
        "applicant_name": "李四",
        "e-mail": "private@example.test",
        "emails": ["private2@example.test"],
        "phones": ("12345678",),
        "tokens": {"secret-token"},
        "passwords": ["hunter2"],
        "tuple_items": ({"email": "tuple@example.test", "user_id": 7},),
        "set_items": frozenset(),
        "user": {
            "id": 85584,
            "code": "B22091234",
            "name": "陳大文",
            "department": {"id": 5, "name": "商學院"},
            "roles": [{"id": 3, "name": "學生"}],
            "profile": {"name": "Nested Private Name"},
        },
        "students": [{"id": 1, "code": "B22090001", "name": "Student Private Name"}],
        "author": {"id": 2, "code": "A001", "name": "Author Name"},
        "course": {"id": 51860, "code": "CS202", "name": "演算法"},
        "instructors": [{"id": 10, "name": "Prof. Chan"}],
    }
    scrubbed = privacy.scrub_sensitive_fields(payload)
    dumped = json.dumps(scrubbed, ensure_ascii=False)
    for secret in (
        "85584",
        "999",
        "888",
        "P12345",
        "陳大文",
        "B22091234",
        "李四",
        "private@example.test",
        "private2@example.test",
        "12345678",
        "secret-token",
        "hunter2",
        "tuple@example.test",
        "Nested Private Name",
        "Student Private Name",
        "Author Name",
    ):
        assert secret not in dumped, secret
    assert scrubbed["user"]["department"]["name"] == "商學院"
    assert scrubbed["user"]["roles"][0]["name"] == "學生"
    assert scrubbed["course"]["name"] == "演算法"
    assert scrubbed["instructors"][0]["name"] == "Prof. Chan"
    assert isinstance(scrubbed["tuple_items"], list)

    def profile_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(
                200,
                json={
                    "id": 85584,
                    "user_id": 85584,
                    "code": "B22091234",
                    "name": "陳大文",
                    "student_name": "陳大文",
                    "email": "private@example.test",
                    "department": {"id": 5, "name": "商學院"},
                    "roles": [{"id": 3, "name": "學生"}],
                    "locale": "zh-TW",
                },
            )
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(
            _seed_vault(), rpm=6000, transport=httpx.MockTransport(profile_handler)
        )
    )
    profile = tc.get_user_profile()
    user = profile["user"]
    dumped_profile = json.dumps(profile, ensure_ascii=False)
    for secret in ("85584", "B22091234", "陳大文", "private@example.test"):
        assert secret not in dumped_profile
    for key in ("id", "user_id", "code", "name", "email"):
        assert key not in user
    assert user["department"]["name"] == "商學院"
    assert user["roles"][0]["name"] == "學生"
    assert user["locale"] == "zh-TW"


def test_p1_15_video_visit_normalizes_camel_case_and_skips_empty_dicts(
    isolated_env: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=HOME_HTML)
        if request.url.path == "/api/stat/students/85584/courses/49190":
            return httpx.Response(200, json={"study_completeness": 10})
        if request.url.path == "/api/stat/courses/49190/video-visit":
            return httpx.Response(
                200,
                json=[
                    {
                        "videoId": 9,
                        "watchTime": 120,
                        "userId": 85584,
                        "displayName": "Private Student",
                    },
                    {"unrelated": "field"},
                ],
            )
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(
            _seed_vault(), rpm=6000, transport=httpx.MockTransport(handler)
        )
    )
    result = tc.get_course_learning_analytics(49190)
    assert result["video_visits"] == [{"video_id": 9, "watch_time": 120}]
    dumped = json.dumps(result, ensure_ascii=False)
    assert "85584" not in dumped
    assert "Private Student" not in dumped


def test_p1_16_sanitize_path_identifiers_truncates_decoded_query_and_masks_singular_segments() -> None:
    cas_path = (
        "/auth/realms/cityu/protocol/cas/login?service="
        "https%3A%2F%2Furp.cityu.edu.mo%2Fportal%253Fticket%253DST-TEST-001"
        "%2526student%253DTestStudent"
    )
    sanitized = privacy.sanitize_path_identifiers(cas_path)
    assert "ticket" not in sanitized
    assert "ST-TEST-001" not in sanitized
    assert "TestStudent" not in sanitized
    assert sanitized.endswith("/login")

    assert privacy.sanitize_path_identifiers(
        "/portal%253Fticket%253DST-TEST-001%2526student%253DTestStudent%2523frag"
    ) == "/portal"
    assert privacy.sanitize_path_identifiers("/api/user/85584") == "/api/user/{uid}"
    assert privacy.sanitize_path_identifiers("/Student/F24TEST/profile") == "/Student/{uid}/profile"
    assert privacy.sanitize_path_identifiers("/api/members/12345") == "/api/members/{uid}"
    assert privacy.sanitize_path_identifiers("/api/profile/alice") == "/api/profile/{uid}"
    assert privacy.sanitize_path_identifiers("/legacy/85584") == "/legacy/{uid}"
    assert privacy.sanitize_path_identifiers("/api/courses/51860") == "/api/courses/51860"
    assert privacy.sanitize_path_identifiers("/api/courses/51860/modules") == "/api/courses/51860/modules"
    assert privacy.sanitize_path_identifiers("/api/course/51860") == "/api/course/51860"


def test_p1_17_html_to_plain_text_quoted_attributes_comments_and_rich_tags() -> None:
    assert (
        privacy.html_to_plain_text('<div data-rule="score > 60">Entire homework body!</div>')
        == "Entire homework body!"
    )
    assert privacy.html_to_plain_text('<a title="a > b">連結</a>') == "連結"
    assert privacy.html_to_plain_text("<!-- secret --><p>Visible</p>") == "Visible"
    assert "secret" not in privacy.html_to_plain_text("<!-- secret --><p>Visible</p>")
    rich = (
        '<p><font color="red">Notice</font><center><mark>Mark</mark></center>'
        "<ins>Inserted</ins><o:p></o:p><svg><path d=\"M0\"/></svg>"
        "<noscript>Fallback</noscript><template>Hidden</template></p>"
    )
    rendered = privacy.html_to_plain_text(rich)
    for forbidden in ("<font", "</font", "<center", "<mark", "<ins", "<o:p", "<svg", "<path", "<noscript", "<template"):
        assert forbidden not in rendered
    for expected in ("Notice", "Mark", "Inserted", "Fallback"):
        assert expected in rendered
    assert privacy.html_to_plain_text("Tom &amp; Jerry &lt;3") == "Tom & Jerry <3"
    assert privacy.html_to_plain_text("Use std::vector<int> here") == "Use std::vector<int> here"
    assert privacy.html_to_plain_text("<p>std::map<std::string, int></p>") == "std::map<std::string, int>"
    assert (
        privacy.html_to_plain_text("<p>std::vector<std::pair<int,int>></p>")
        == "std::vector<std::pair<int,int>>"
    )


def test_p1_18_probe_text_masks_short_chinese_names_and_compound_colon_cells() -> None:
    assert probe._sanitize_probe_text("姓名 張三") == "姓名: <redacted>"
    assert probe._sanitize_probe_text("姓名 陳大文") == "姓名: <redacted>"
    compound = probe._sanitize_probe_text("學生姓名 陳大文 | 列印時間：10:00")
    assert compound == "學生姓名: <redacted>"
    assert "陳大文" not in compound
    assert "10:00" not in compound
    assert probe._sanitize_probe_text("列印時間：10:00") == "列印時間：<redacted>"
    assert probe._sanitize_probe_text("姓名") == "姓名"
    assert probe._sanitize_probe_text("Student Name: Alice Wong") == "Student Name: <redacted>"


def test_p2_10_non_personal_org_containers_reset_personal_context() -> None:
    payload = {
        "user": {
            "name": "Private User",
            "department": {"name": "商學院"},
            "roles": [{"name": "學生"}],
            "profile": {"name": "Private Profile"},
            "info": {"name": "Private Info"},
        },
        "course": {
            "name": "演算法",
            "info": {"name": "Syllabus", "instructor": {"name": "Prof. Chan"}},
        },
        "info": {"name": "Syllabus", "instructor": {"name": "Prof. Chan"}},
        "instructor": {"name": "Prof. Lee"},
        "teacher": {"name": "Prof. Wong"},
    }
    scrubbed = privacy.scrub_sensitive_fields(payload)
    assert scrubbed["user"]["name"] == "<redacted>"
    assert scrubbed["user"]["profile"]["name"] == "<redacted>"
    assert scrubbed["user"]["info"]["name"] == "<redacted>"
    assert scrubbed["user"]["department"]["name"] == "商學院"
    assert scrubbed["user"]["roles"][0]["name"] == "學生"
    assert scrubbed["course"]["name"] == "演算法"
    assert scrubbed["course"]["info"]["name"] == "Syllabus"
    assert scrubbed["course"]["info"]["instructor"]["name"] == "Prof. Chan"
    assert scrubbed["info"]["name"] == "Syllabus"
    assert scrubbed["info"]["instructor"]["name"] == "Prof. Chan"
    assert scrubbed["instructor"]["name"] == "Prof. Lee"
    assert scrubbed["teacher"]["name"] == "Prof. Wong"


def test_p2_11_strip_hidden_html_removes_comments_hidden_inputs_and_whitespace_styles() -> None:
    html = (
        "<!-- secret comment -->"
        '<form><input type="hidden" name="password" value="secret">'
        '<input TYPE="HIDDEN" name="csrf" value="csrf-token">'
        '<input type="text" name="visible"></form>'
        '<div style="display:\tnone">hidden-tab</div>'
        '<div style="visibility:\n hidden">hidden-newline</div>'
        "<script>var secret = 1;</script><p>Visible text</p>"
    )
    visible = privacy.strip_hidden_html(html)
    for secret in ("secret comment", "password", "csrf-token", "hidden-tab", "hidden-newline", "var secret"):
        assert secret not in visible
    assert "Visible text" in visible
    assert 'type="text"' in visible


def test_p2_15_global_data_single_script_quoted_keys_and_anonymous_not_authenticated(
    isolated_env: Path,
) -> None:
    assert _extract_global_user_id('<script>globalData = {"user": {"id": 123}}</script>') == (
        True,
        "123",
    )
    cross_script = (
        "<script>globalData = { user: {} };</script>"
        "<script>var other = { user: { id: 999999 } };</script>"
    )
    assert _extract_global_user_id(cross_script) == (True, None)
    assert _extract_global_user_id("<script>var x = 1;</script>") == (False, None)

    vault = _seed_vault()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=cross_script)
        return httpx.Response(404)

    tc = TronClassClient(TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler)))
    tc._cached_internal_uid = ("85584", time.monotonic(), tc._session_cache_key())
    with pytest.raises(AppError) as anonymous:
        tc._get_internal_user_id(refresh=True)
    assert anonymous.value.code == "not_authenticated"
    assert tc._cached_internal_uid is None

    def quoted_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(
                200, text='<script>globalData = {"user": {"id": "85584"}};</script>'
            )
        return httpx.Response(404)

    quoted_tc = TronClassClient(
        TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(quoted_handler))
    )
    assert quoted_tc._get_internal_user_id(refresh=True) == "85584"


def test_p2_19_null_groups_notifications_and_course_announcement_pagination(
    isolated_env: Path,
) -> None:
    vault = _seed_vault()
    permissions_mode = ["groups_null_appgroups"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user/index":
            return httpx.Response(200, text="loadApps(1, 2, 'UID9')")
        if request.url.path == "/api/users/UID9/permissions":
            if permissions_mode[0] == "groups_null_appgroups":
                return httpx.Response(
                    200,
                    json={
                        "application_groups": None,
                        "groups": [
                            {
                                "traditional_name": "學生",
                                "applications": [
                                    {"name": "課表", "url": "https://urp.cityu.edu.mo/app"}
                                ],
                            }
                        ],
                    },
                )
            return httpx.Response(200, json={"application_groups": None})
        if request.url.path == "/api/alert/messages":
            return httpx.Response(200, json={"data": None, "messages": [{"id": 1, "title": "ok"}]})
        if request.url.path == "/api/courses/49190/bulletins":
            return httpx.Response(
                200,
                json={"bulletins": [{"id": i, "title": f"T{i}"} for i in range(5)]},
            )
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    )
    apps = tc.list_campus_apps()
    assert apps["app_count"] == 1

    permissions_mode[0] = "only_null"
    tc2 = TronClassClient(
        TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    )
    empty_apps = tc2.list_campus_apps()
    assert empty_apps["group_count"] == 0
    assert empty_apps["app_count"] == 0

    notifications = tc.list_notifications()
    assert notifications["count"] == 1
    assert notifications["messages"][0]["title"] == "ok"

    page1 = tc.list_announcements(course_id=49190, page=1, page_size=2)
    assert page1["count"] == 2
    assert page1["has_more"] is True
    assert [item["id"] for item in page1["bulletins"]] == [0, 1]

    page2 = tc.list_announcements(course_id=49190, page=2, page_size=2)
    assert page2["count"] == 2
    assert page2["has_more"] is True
    assert [item["id"] for item in page2["bulletins"]] == [2, 3]

    page3 = tc.list_announcements(course_id=49190, page=3, page_size=2)
    assert page3["count"] == 1
    assert page3["has_more"] is False
    assert [item["id"] for item in page3["bulletins"]] == [4]

    page4 = tc.list_announcements(course_id=49190, page=4, page_size=2)
    assert page4["count"] == 0
    assert page4["has_more"] is False
