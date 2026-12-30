"""URP status changes require terminal session evidence, including during booking."""

from datetime import datetime
from unittest.mock import Mock

import httpx
import pytest
from test_issue16_booking import EMPTY_MY_HTML, MALFORMED_MY_HTML
from test_urp_rooms import WORKFLOW_LIST_HTML, RoomMockServer, _seed_vault
from test_urp_services import SAMPLE_STUDY_MAP_HTML, SAMPLE_TUITION_HTML
from test_v093_p1_19 import THESIS_CATEGORIES_HTML

from cityu_tronclass_mcp.config import IDENTITY_HOST, URP_HOST
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_services import UrpServicesClient

MAINTENANCE = "<html><body><h1>系統維護中</h1></body></html>"


def _client(handler, *, valid=False):
    vault = _seed_vault()
    vault.record_session_check(vault.load(), URP_HOST, valid=valid)
    tc = Mock()
    tc.find_campus_app_url.return_value = f"https://{URP_HOST}/start?x2z=mock"
    return UrpServicesClient(vault, transport=httpx.MockTransport(handler), tronclass=tc, rpm=6000)


@pytest.mark.parametrize(
    "method,kwargs",
    [
        ("get_academic_records", {}),
        ("get_course_selection_list", {}),
        ("get_tuition_bills", {}),
        ("list_service_application_templates", {}),
        ("get_service_application_template", {"template_id": 4145}),
        ("list_my_service_applications", {}),
        ("get_student_status", {}),
        ("get_thesis_plan", {}),
        ("search_thesis_base", {"faculty": "金融學"}),
        ("get_thesis_detail", {"thesis_id": 1}),
    ],
)
def test_parse_error_does_not_verify_urp_session(method, kwargs):
    def handler(request):
        path = request.url.path
        if method == "get_tuition_bills" and path == "/start":
            if request.method == "POST":
                return httpx.Response(302, headers={"Location": "/result"})
            return httpx.Response(200, text=SAMPLE_TUITION_HTML)
        if method == "get_service_application_template" and path == "/urp/ican/workflow":
            return httpx.Response(200, text=WORKFLOW_LIST_HTML)
        if path.endswith("/EasySearch"):
            return httpx.Response(200, text=THESIS_CATEGORIES_HTML)
        if path.endswith("/RegisterData"):
            return httpx.Response(200, text="<script>$scope.registerData = [];</script>")
        return httpx.Response(200, text="<h1>系統維護中</h1>")

    client = _client(handler)
    with pytest.raises(AppError) as err:
        getattr(client, method)(**kwargs)
    assert err.value.code == "urp_parse_error"
    assert client.vault.status()["urp_state"] == "invalid"


@pytest.mark.parametrize(
    "method,html",
    [
        ("get_study_map", SAMPLE_STUDY_MAP_HTML),
        ("get_thesis_plan", "<html><body>目前暫無計畫</body></html>"),
        ("list_thesis_categories", THESIS_CATEGORIES_HTML),
    ],
)
def test_inconclusive_result_preserves_contract_and_only_recognized_pages_verify(method, html):
    page = MAINTENANCE
    client = _client(lambda _: httpx.Response(200, text=page))
    assert getattr(client, method)()["ok"]
    assert client.vault.status()["urp_state"] == "invalid"
    page = html
    assert getattr(client, method)()["ok"]
    assert client.vault.status()["urp_state"] == "verified"


@pytest.mark.parametrize("malformed", [MAINTENANCE, MALFORMED_MY_HTML])
def test_snapshot_distinguishes_bad_page_from_valid_empty_history(malformed):
    pages = iter([malformed, EMPTY_MY_HTML])
    client = _client(lambda _: httpx.Response(200, text=next(pages)))
    assert client._fetch_application_snapshot() is None
    assert client.vault.status()["urp_state"] == "invalid"
    assert client._fetch_application_snapshot() == {}
    assert client.vault.status()["urp_state"] == "verified"


def test_identity_login_during_snapshot_marks_rejection():
    def handler(request):
        if request.url.host == URP_HOST:
            return httpx.Response(302, headers={"Location": f"https://{IDENTITY_HOST}/login"})
        return httpx.Response(200, text="<body>Sign in</body>")

    client = _client(handler, valid=True)
    assert client._fetch_application_snapshot() is None
    assert client.vault.status()["urp_state"] == "invalid"


@pytest.mark.parametrize("method", ["get_academic_records", "list_my_service_applications"])
@pytest.mark.parametrize("target", ["/urp/logout", "/urp/%73ign-out"])
def test_js_logout_stub_rejects_without_following(method, target):
    urls = []

    def handler(request):
        urls.append(request.url)
        return httpx.Response(200, text=f"<script>window.location.href='{target}'</script>")

    client = _client(handler, valid=True)
    with pytest.raises(AppError) as err:
        getattr(client, method)()
    assert err.value.code == "needs_browser_sso"
    assert len(urls) == 1
    assert client.vault.status()["urp_state"] == "invalid"


@pytest.mark.parametrize(
    "content",
    [
        "<button onclick=\"window.location.href='/urp/logout'\">退出</button>",
        "<script>function leave(){ window.location.href='/urp/logout'; }</script>",
        "<script>// window.location.href='/urp/logout';</script>",
        "<body>Applications<script>window.location.href='/urp/logout';</script></body>",
        '<template><script>window.location.href="/urp/logout"</script></template>',
        '''{"value":"<script>window.location.href='/urp/logout';</script>"}''',
    ],
)
def test_logout_control_or_content_is_not_a_redirect(content):
    client = _client(lambda _: httpx.Response(200, text=content))
    with client._session_client() as http:
        response = client._follow_urp_url(http, f"https://{URP_HOST}/portal")
    assert response.text == content
    assert client.vault.status()["urp_state"] == "verified"


def test_booking_post_logout_is_not_followed_or_reconciled(monkeypatch):
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: datetime(2026, 12, 18, 8))
    room = RoomMockServer()
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.method == "POST" and request.url.path.endswith("/workflow/new"):
            return httpx.Response(302, headers={"Location": "/urp/logout"})
        return room.handler(request)

    client = _client(handler, valid=True)
    with pytest.raises(AppError) as err:
        client.book_seminar_room("taipa", "2026-12-19", "10:00", "11:00", "HLG101")
    assert err.value.code == "needs_browser_sso"
    assert paths.count("/urp/ican/workflow/my") == 1
    assert paths[-1] == "/urp/ican/workflow/new"
    assert client.vault.status()["urp_state"] == "invalid"
