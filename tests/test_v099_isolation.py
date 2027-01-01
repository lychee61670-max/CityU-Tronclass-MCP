"""Offline boundary tests. No live sessions, calendar requests, or booking forms."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
from datetime import date
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from test_issue13_central import _freeze_macau_clock
from test_urp_rooms import TIMETABLE_GET_HTML, RoomMockServer, _seed_vault
from test_v093_p2_01 import BOOKING_ARGS

from cityu_tronclass_mcp.changes import ChangeStore
from cityu_tronclass_mcp.config import IDENTITY_HOST, URP_HOST
from cityu_tronclass_mcp.confirmation import ConfirmationStore
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.server import DISABLE_TOOLS_ENV, SERVER_INSTRUCTIONS, build_server
from cityu_tronclass_mcp.tool_policy import WITHHELD_TOOLS
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.urp_room_booking import ROOM_TIMETABLE_URL
from cityu_tronclass_mcp.urp_services import UrpServicesClient

OLD_INPUTS = {
    "get_discussion_topic": {"topic_id": 1, "limit": 5},
    "get_graduation_document_download_link": {"document": "GradCert"},
    "get_teaching_evaluations": {"include_term_checklist": True},
    "search_thesis_base": {"query": "測試"},
    "book_seminar_room": {**BOOKING_ARGS, "confirmation_token": "retired"},
}


def _no_names(text):
    assert all(not re.search(rf"\b{key}\b", text) for key in OLD_INPUTS)


def _response(server, name, **args):
    result = asyncio.run(server.call_tool(name, args))
    data = json.loads(result.content[0].text)
    assert result.is_error == (not data["ok"])
    _no_names(result.content[0].text)
    return data


def _forbidden(*args, **kwargs):
    pytest.fail("A blocked call reached a service or storage")


@pytest.mark.parametrize(("profile", "total"), [("full", 62), ("minimal", 49)])
@pytest.mark.parametrize("config", ["default", "explicit_empty", "legacy_list", "environment"])
def test_cannot_publish_or_call_retired_names(profile, total, config, monkeypatch):
    assert set(OLD_INPUTS) == WITHHELD_TOOLS
    env = ",".join(OLD_INPUTS) if config == "environment" else ""
    monkeypatch.setenv(DISABLE_TOOLS_ENV, env)
    disabled = {"explicit_empty": [], "legacy_list": list(OLD_INPUTS)}.get(config)
    vault = _seed_vault()
    old_client = Mock()
    for key in OLD_INPUTS:
        setattr(old_client, key, _forbidden)
    app = build_server(
        profile=profile, vault=vault, disabled_tools=disabled, tronclass=old_client,
        urp_services=old_client, urp_client=old_client, allow_local_download_server=False,
    )
    tools = asyncio.run(app.list_tools())
    caps = _response(app, "get_capabilities")
    assert len(tools) == total
    assert caps["disabled_tool_count"] == 62 - total
    assert {t.name for t in tools} == {
        "get_capabilities", *caps["public_tools"], *caps["authenticated_tools"]
    }
    _no_names(SERVER_INSTRUCTIONS)
    for tool in tools:
        _no_names(tool.model_dump_json())
        if tool.name == "get_changes":
            assert "evaluations" not in tool.model_dump_json()
        if tool.name == "preview_seminar_room_booking":
            assert set(tool.input_schema["properties"]) == set(BOOKING_ARGS)
    for name in OLD_INPUTS:
        for client in (TronClassClient, UrpServicesClient):
            assert not hasattr(client, name)
            assert not hasattr(client, "_" + name)
    assert not hasattr(UrpServicesClient, "_book_seminar_room_impl")
    assert not hasattr(UrpServicesClient, "_search_thesis_keywords")
    monkeypatch.setattr(vault, "load", _forbidden)
    monkeypatch.setattr(DownloadLinkBroker, "issue_external_url", _forbidden)
    monkeypatch.setattr(ConfirmationStore, "issue", _forbidden)
    for name, old_data in OLD_INPUTS.items():
        for candidate, value in ((name, {}), (name, old_data), (name, {"bad": []}), ("_" + name, {})):
            with pytest.raises(ToolError) as err:
                asyncio.run(app.call_tool(candidate, value))
            assert str(err.value) == f"Unknown tool: {candidate}"
    assert not old_client.method_calls


@pytest.mark.parametrize("profile", ["full", "minimal"])
@pytest.mark.parametrize("action", ["check", "clear"])
def test_old_change_source_cannot_read_or_even_clear_an_existing_file(profile, action, monkeypatch):
    vault = _seed_vault()
    before = b"fixture: this existing file must never be opened"
    vault.changes_file.write_bytes(before)
    service = Mock()
    app = build_server(vault=vault, urp_services=service, profile=profile)
    monkeypatch.setattr(vault, "change_session", _forbidden)
    with pytest.raises(ToolError, match="literal_error"):
        asyncio.run(app.call_tool("get_changes", {"source": "evaluations", "action": action}))
    store = ChangeStore(vault)
    with pytest.raises(AppError) as err:
        if action == "clear":
            store.clear("evaluations")
        else:
            store.observe("evaluations", scope={}, fetch=_forbidden)
    assert err.value.code == "invalid_source"
    assert vault.changes_file.read_bytes() == before and not service.method_calls


@pytest.mark.parametrize(("name", "key"), [("list_todos", "todos"), ("list_course_materials", "activities")])
@pytest.mark.parametrize("keep_one", [True, False])
def test_filtered_rows_never_look_complete_or_advertise_retired_reader(name, key, keep_one):
    tc = Mock()
    rows = [{"type": "urp_pending_survey", "title": "private-evaluation", "id": 5}]
    if keep_one:
        rows.append({"type": "homework", "title": "Visible", "id": 7})
    source = {"ok": True, "count": len(rows), key: rows, "complete": True}
    getattr(tc, name).return_value = source
    args = {} if key == "todos" else {"course_id": 1}
    result = _response(build_server(tronclass=tc), name, **args)
    assert result["policy_filtered"] and result["complete"] is False
    assert result["count"] == len(result[key]) == int(keep_one)
    assert "private-evaluation" not in str(result)
    assert source["complete"] and len(source[key]) == 1 + int(keep_one)


@pytest.mark.parametrize("extra", [{"submit": True}, {"confirmation_token": "retired"}, {"submit": False}])
def test_preview_rejects_legacy_action_flags_before_lookup(extra):
    svc = Mock()
    app = build_server(urp_services=svc)
    result = _response(app, "preview_seminar_room_booking", **BOOKING_ARGS, **extra)
    assert not svc.method_calls
    assert result["error"]["code"] == "invalid_preview_arguments"


def test_real_preview_implementation_uses_only_synthetic_slot_queries(monkeypatch):
    _freeze_macau_clock(monkeypatch)
    monkeypatch.setattr(ConfirmationStore, "issue", _forbidden)
    sample = RoomMockServer()
    trace = []

    def respond(request):
        trace.append((request.method, request.url.path))
        if not request.url.path.startswith("/RoomManagement/"):
            pytest.fail("Preview reached a workflow")
        return sample.handler(request)

    vault = _seed_vault()
    client = UrpServicesClient(vault, rpm=6000, transport=httpx.MockTransport(respond))
    app = build_server(vault=vault, urp_services=client)
    result = _response(app, "preview_seminar_room_booking", **BOOKING_ARGS)
    assert result["ok"] and result["status"] == "preview" and result["submitted"] is False
    assert all(result[k] == v for k, v in BOOKING_ARGS.items())
    assert "confirmation" not in str(result) and not sample.booking_forms
    assert trace == [
        ("GET", "/RoomManagement/Reports/Room/customizedroomrental"),
        ("GET", "/RoomManagement/WebPage/RoomListForForm.aspx"),
        ("POST", "/RoomManagement/WebPage/RoomListForForm.aspx"),
        ("GET", "/RoomManagement/Reports/Room/GetAvailableRoom"),
    ]


def test_preview_drops_confirmation_fields_and_rejects_missing_evidence():
    svc = Mock()
    app = build_server(urp_services=svc)
    safe = {**BOOKING_ARGS, "ok": True, "status": "preview", "submitted": False}
    svc.preview_seminar_room_booking.return_value = {
        **safe, "token": "unexpected", "confirmation_token": "unexpected",
        "message": "unexpected", "room_name": {"token": "unexpected"}, "confirmation": {"x": 1},
    }
    result = _response(app, "preview_seminar_room_booking", **BOOKING_ARGS)
    assert result["ok"] and "unexpected" not in str(result) and "confirmation" not in str(result)
    for field in safe:
        svc.preview_seminar_room_booking.return_value = {k: v for k, v in safe.items() if k != field}
        error = _response(app, "preview_seminar_room_booking", **BOOKING_ARGS)
        assert error["error"]["code"] == "booking_preview_mismatch"


@pytest.mark.parametrize("step", ["config", "after_timetable", "availability"])
def test_preview_rejects_workflow_redirects_during_room_queries(step, monkeypatch):
    _freeze_macau_clock(monkeypatch)
    mock = RoomMockServer()
    visits = []

    def respond(request):
        code = request.url.path.rsplit("/", 1)[-1]
        assert request.url.path.startswith("/RoomManagement/")
        visits.append((request.method, code))
        if (
            (step == "config" and code == "customizedroomrental")
            or (step == "after_timetable" and request.method == "POST")
            or (step == "availability" and code == "GetAvailableRoom")
        ):
            return httpx.Response(302, headers={"Location": "/urp/ican/workflow/new"})
        return mock.handler(request)

    service = UrpServicesClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(respond))
    with pytest.raises(AppError, match="允許範圍") as exc:
        service.preview_seminar_room_booking(**BOOKING_ARGS)
    assert exc.value.code == "disallowed_host"
    assert len(visits) == {"config": 1, "after_timetable": 3, "availability": 4}[step]
    assert not mock.booking_forms


@pytest.mark.parametrize("mode", ["http", "script", "form", "event", "method", "missing", "no_method", "query"])
def test_timetable_refuses_an_alternate_form_or_endpoint_before_post(mode):
    seen = []

    def respond(req):
        seen.append((req.method, str(req.url)))
        assert len(seen) == 1
        target = "/urp/ican/workflow/new"
        if mode == "http":
            return httpx.Response(302, headers={"Location": target})
        if mode == "query":
            return httpx.Response(302, headers={"Location": ROOM_TIMETABLE_URL + "&other=1"})
        html = {
            "script": f'<script>window.location.href="{target}";</script>',
            "form": TIMETABLE_GET_HTML.replace("./RoomListForForm.aspx?id=DiscussionRoom", target),
            "event": TIMETABLE_GET_HTML.replace("__VIEWSTATE", "__EVENTTARGET"),
            "method": TIMETABLE_GET_HTML.replace('method="post"', 'method="get"'),
            "missing": "<html>No form</html>",
            "no_method": '<form><input type="hidden" name="__VIEWSTATE" value="v"></form>',
        }[mode]
        return httpx.Response(200, text=html)

    client = UrpServicesClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(respond))
    with client._session_client() as http, pytest.raises(AppError) as raised:
        client._fetch_room_timetable(http, date(2026, 12, 19))
    assert raised.value.code in {"disallowed_host", "unexpected_upstream_schema"}
    assert seen == [("GET", ROOM_TIMETABLE_URL)]


@pytest.mark.parametrize("path", [
    "/survey", "/survey-service-api/api/v1/plans/me/expired",
    "/Edurp.Web/api/acade/GraduateDocDownload/Download/123", "/Edurp.web/outerLoginForStudent/../survey",
    "/thesisManagement/ThesBase/SearchResult",
])
def test_edurp_candidate_not_an_application_page(path):
    url = f"https://{URP_HOST}{path}?other=test"
    wrapped = f"https://{IDENTITY_HOST}/auth/login?service={quote(url, safe='')}"
    client = UrpServicesClient(_seed_vault(), transport=httpx.MockTransport(_forbidden))
    for candidate in (url, wrapped):
        assert not client._is_allowed_edurp_candidate_url(candidate)
        with client._session_client() as http, pytest.raises(AppError) as raised:
            client._open_edurp_candidate_url(http, candidate)
        assert raised.value.code == "disallowed_host"


@pytest.mark.parametrize("script", [True, False])
@pytest.mark.parametrize(("target", "code"), [
    (f"https://{IDENTITY_HOST}/auth/realms/cityu/protocol/cas/login", "needs_browser_sso"),
    (f"https://{URP_HOST}/survey", "disallowed_host"),
    (f"https://{URP_HOST}/Edurp.Web/api/acade/GraduateDocDownload/Download/1", "disallowed_host"),
])
def test_common_login_does_not_follow_redirect_to_application_or_identity(target, code, script):
    url = f"https://{URP_HOST}/Edurp.web/outerLoginForStudent?other=fixture"
    trace = []

    def respond(req):
        trace.append(str(req.url))
        if script:
            return httpx.Response(200, text=f'<script>window.location.href="{target}";</script>')
        return httpx.Response(302, headers={"Location": target})

    client = UrpServicesClient(_seed_vault(), transport=httpx.MockTransport(respond))
    with client._session_client() as http, pytest.raises(AppError) as raised:
        client._open_edurp_candidate_url(http, url)
    assert raised.value.code == code
    assert trace == [url]


def test_release_check_detects_same_size_swap_and_duplicates():
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("verify_build", root / "scripts" / "build_release.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tools = [{"name": t.name} for t in asyncio.run(build_server(profile="full").list_tools())]
    module._verify_public_registry(tools)
    for other in [*OLD_INPUTS, "mistyped_new_tool", tools[1]["name"]]:
        with pytest.raises(AssertionError):
            module._verify_public_registry([{"name": other}, *tools[1:]])
    module._verify_discovery_text("list_discussion_topics / preview_seminar_room_booking")
    for legacy in [*OLD_INPUTS, "_book_seminar_room", "rooms book", "confirmation_token"]:
        with pytest.raises(AssertionError):
            module._verify_public_registry([{**tools[0], "description": f"請使用{legacy}操作"}, *tools[1:]])
