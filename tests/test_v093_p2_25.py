"""Regression tests for Issue #13 P2-25 login heuristics and nested workflow tables."""

from __future__ import annotations

import json

import httpx
import pytest

from cityu_tronclass_mcp.http_client import is_login_redirect_url, is_logout_redirect_url
from cityu_tronclass_mcp.urp_base import (
    JS_REDIRECT_STUB_MAX_CHARS,
    UrpBaseClient,
    _is_login_target_url,
    looks_like_login_html,
)
from cityu_tronclass_mcp.urp_workflows import parse_my_workflow_applications


@pytest.mark.parametrize(
    "url",
    [
        "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/logout",
        "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/openid-connect/logout?post_logout_redirect_uri=https%3A%2F%2Furp.cityu.edu.mo%2Flogin",
        "https://tcidentity.cityu.edu.mo/signout",
        "https://tcidentity.cityu.edu.mo/SIGNOUT/complete",
        "https://tcidentity.cityu.edu.mo/auth/log-out;jsessionid=abc",
        "https://login.cityu.edu.mo/logout",
        "https://login.microsoftonline.com/common/oauth2/v2.0/logout",
    ],
)
def test_p2_25_login_url_detection_excludes_logout_and_signout(url: str) -> None:
    assert is_logout_redirect_url(url) is True
    assert is_login_redirect_url(url) is False
    assert _is_login_target_url(url) is False

    redirect_html = f"<html><script>window.location.href = {url!r};</script></html>"
    assert looks_like_login_html(redirect_html, "https://urp.cityu.edu.mo/") is False


@pytest.mark.parametrize(
    "url",
    [
        "https://tcidentity.cityu.edu.mo/auth/realms/cityu",
        "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login?service=https%3A%2F%2Furp.cityu.edu.mo%2F",
        "https://tronclass.cityu.edu.mo/login?next=%2Fuser%2Findex",
        "https://login.microsoftonline.com/common/oauth2/authorize",
    ],
)
def test_p2_25_login_url_detection_still_accepts_real_login_targets(url: str) -> None:
    assert is_logout_redirect_url(url) is False
    assert is_login_redirect_url(url) is True
    assert _is_login_target_url(url) is True


def test_p2_25_short_js_redirect_stub_to_login_is_detected() -> None:
    html = (
        "<html><head><script>"
        "window.location.href = 'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login';"
        "</script></head><body>Redirecting...</body></html>"
    )
    assert len(html) < JS_REDIRECT_STUB_MAX_CHARS
    assert looks_like_login_html(html, "https://urp.cityu.edu.mo/ican/workflow/my") is True

    response = httpx.Response(
        200,
        text=html,
        request=httpx.Request("POST", "https://urp.cityu.edu.mo/ican/workflow/new"),
    )
    assert UrpBaseClient._looks_like_login_response(response) is True


@pytest.mark.parametrize("padding_length", [2500, 60000])
def test_p2_25_long_normal_page_with_ajax_401_handler_is_not_login(
    padding_length: int,
) -> None:
    html = (
        "<html><head><title>URP Services</title><script>"
        "function handleAjaxError(xhr) {"
        "  if (xhr.status === 401) {"
        "    window.location.href = 'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login';"
        "  }"
        "}"
        "</script></head><body><h1>My Applications</h1><p>"
        + ("Course and application content. " * (padding_length // 30 + 1))
        + "</p></body></html>"
    )
    assert len(html) >= padding_length
    assert len(html) >= JS_REDIRECT_STUB_MAX_CHARS
    assert looks_like_login_html(html, "https://urp.cityu.edu.mo/ican/workflow/my") is False

    response = httpx.Response(
        200,
        text=html,
        request=httpx.Request("GET", "https://urp.cityu.edu.mo/ican/workflow/my"),
    )
    assert UrpBaseClient._looks_like_login_response(response) is False


def test_p2_25_visible_login_form_still_detected_on_long_page() -> None:
    html = (
        "<html><body>"
        "<p>" + ("Normal page content. " * 200) + "</p>"
        "<form method='post'><input type='password' name='password'></form>"
        "</body></html>"
    )
    assert len(html) >= JS_REDIRECT_STUB_MAX_CHARS
    assert looks_like_login_html(html) is True


def test_p2_25_identity_logout_response_is_not_treated_as_login_response() -> None:
    response = httpx.Response(
        200,
        text="<html><body><h1>You have signed out.</h1></body></html>",
        request=httpx.Request(
            "GET",
            "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/logout",
        ),
    )
    assert UrpBaseClient._looks_like_login_response(response) is False


def test_p2_25_nested_workflow_tables_do_not_duplicate_applications() -> None:
    html = """
    <html><body>
      <table class="layout">
        <tr>
          <td><a href="/urp/ican/workflow/9001/history-task">9001 - 申請人甲/S00000001 - 研討室借用</a></td>
          <td>圖書館研討室借用</td>
          <td>申請人甲</td>
          <td>圖書館</td>
          <td>審批中</td>
          <td>2026-12-20 10:00</td>
        </tr>
        <tr>
          <td colspan="6">
            <table class="inner">
              <tbody>
                <tr>
                  <td><a href="/urp/ican/workflow/9002/history-task">9002 - 申請人乙/S00000002 - 成績證明申請</a></td>
                  <td>成績證明申請</td>
                  <td>申請人乙</td>
                  <td>教務處</td>
                  <td>已完成</td>
                  <td>2026-12-21 11:30</td>
                </tr>
              </tbody>
            </table>
          </td>
        </tr>
      </table>
    </body></html>
    """
    applications = parse_my_workflow_applications(html)
    assert [item["application_no"] for item in applications] == ["9001", "9002"]
    assert [item["form_name"] for item in applications] == ["圖書館研討室借用", "成績證明申請"]
    assert applications[0]["detail_path"] == "/urp/ican/workflow/9001/history-task"
    assert applications[1]["detail_path"] == "/urp/ican/workflow/9002/history-task"
    dumped = json.dumps(applications, ensure_ascii=False)
    assert "申請人甲" not in dumped
    assert "S00000001" not in dumped
    assert "申請人乙" not in dumped
    assert "S00000002" not in dumped
