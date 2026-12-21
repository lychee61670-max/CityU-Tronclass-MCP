"""Regression tests for Issue #14 BUG-07 Edurp external application tiles."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

EXTERNAL_URL = "https://registry.cityu.edu.mo/grad-guide"
GRAD_URL = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=GRAD_TOK"
EVAL_URL = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=EVAL_TOK"


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp",
                    domain=config.URP_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


class _PermissionsTc:
    def __init__(
        self,
        data: Any,
        keyword_urls: dict[str, str] | None = None,
    ) -> None:
        self.data = data
        self.keyword_urls = keyword_urls or {}

    def _fetch_raw_permissions(self) -> tuple[Any, str]:
        return self.data, "mock://permissions"

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        for keyword in keywords:
            if keyword in self.keyword_urls:
                return self.keyword_urls[keyword]
        return None


def _not_found_handler(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(404)


def _client(tc: Any, handler: Any = None) -> UrpServicesClient:
    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(
            handler if handler is not None else _not_found_handler
        ),
        tronclass=tc,
    )


def test_bug07_disallowed_host_is_skippable_candidate_error() -> None:
    assert "disallowed_host" in UrpServicesClient._EDURP_CANDIDATE_ERROR_CODES
    assert "needs_browser_sso" not in UrpServicesClient._EDURP_CANDIDATE_ERROR_CODES
    assert "network_error" not in UrpServicesClient._EDURP_CANDIDATE_ERROR_CODES


def test_bug07_iter_campus_app_urls_prefilters_external_tiles(isolated_env: Any) -> None:
    external_service = (
        f"https://{config.IDENTITY_HOST}/auth/realms/cityu/protocol/cas/login?service="
        + quote("https://registry.cityu.edu.mo/grad-guide", safe="")
    )
    malformed = "https://[invalid"
    data = {
        "application_groups": [
            {
                "applications": [
                    {
                        "traditional_name": "畢業文件下載說明",
                        "url": EXTERNAL_URL,
                    },
                    {
                        "traditional_name": "畢業文件下載",
                        "url": GRAD_URL,
                    },
                    {
                        "traditional_name": "教學評價",
                        "url": "https://evil.example.com/eval",
                    },
                    {
                        "traditional_name": "教學評價",
                        "url": EVAL_URL,
                    },
                    {
                        "traditional_name": "畢業文件下載",
                        "url": f"http://{config.URP_HOST}/insecure",
                    },
                    {
                        "traditional_name": "畢業文件下載",
                        "url": f"https://{config.URP_HOST}@evil.example.com/steal",
                    },
                    {
                        "traditional_name": "畢業文件下載",
                        "url": external_service,
                    },
                    {
                        "traditional_name": "畢業文件下載",
                        "url": malformed,
                    },
                ]
            }
        ]
    }

    assert _client(_PermissionsTc(data))._iter_edurp_campus_app_urls() == [
        GRAD_URL,
        EVAL_URL,
    ]


def test_bug07_iter_campus_app_urls_keeps_allowed_identity_service(
    isolated_env: Any,
) -> None:
    allowed_service = (
        f"https://{config.IDENTITY_HOST}/auth/realms/cityu/protocol/cas/login?service="
        + quote(
            f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=ID_TOK",
            safe="",
        )
    )
    data = {
        "application_groups": [
            {
                "applications": [
                    {"traditional_name": "選課", "url": EXTERNAL_URL},
                    {"traditional_name": "選課", "url": allowed_service},
                ]
            }
        ]
    }

    assert _client(_PermissionsTc(data))._iter_edurp_campus_app_urls() == [
        allowed_service
    ]


def test_bug07_bootstrap_skips_external_raw_tile_and_uses_valid_edurp_tile(
    isolated_env: Any,
) -> None:
    requested_hosts: list[str] = []
    login_others: list[str] = []
    tc = _PermissionsTc(
        {
            "application_groups": [
                {
                    "applications": [
                        {
                            "traditional_name": "畢業文件下載說明",
                            "url": EXTERNAL_URL,
                        },
                        {
                            "traditional_name": "畢業文件下載",
                            "url": GRAD_URL,
                        },
                    ]
                }
            ]
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requested_hosts.append(request.url.host or "")
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            login_others.append(json.loads(request.content.decode("utf-8"))["other"])
            return httpx.Response(200, json={"Role": "Student"})
        return httpx.Response(404)

    client = _client(tc, handler)
    with client._session_client() as http:
        client._bootstrap_edurp(http)

    assert login_others == ["GRAD_TOK"]
    assert requested_hosts
    assert set(requested_hosts) == {config.URP_HOST}
    assert config.REGISTRY_HOST not in requested_hosts


def test_bug07_bootstrap_skips_external_keyword_candidate_and_tries_next_group(
    isolated_env: Any,
) -> None:
    requested_hosts: list[str] = []
    login_others: list[str] = []
    tc = _PermissionsTc(
        {
            "application_groups": [
                {
                    "applications": [
                        {
                            "traditional_name": "畢業文件下載說明",
                            "url": EXTERNAL_URL,
                        }
                    ]
                }
            ]
        },
        {
            "畢業文件下載": EXTERNAL_URL,
            "教學評價": EVAL_URL,
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requested_hosts.append(request.url.host or "")
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            login_others.append(json.loads(request.content.decode("utf-8"))["other"])
            return httpx.Response(200, json={"Role": "Student"})
        return httpx.Response(404)

    client = _client(tc, handler)
    with client._session_client() as http:
        client._bootstrap_edurp(http)

    assert login_others == ["EVAL_TOK"]
    assert requested_hosts
    assert set(requested_hosts) == {config.URP_HOST}
    assert config.REGISTRY_HOST not in requested_hosts


@pytest.mark.parametrize(
    "keyword_url",
    [
        EXTERNAL_URL,
        "https://evil.example.com/edurp",
        f"http://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=INSECURE",
        (
            f"https://{config.IDENTITY_HOST}/auth/realms/cityu/protocol/cas/login?service="
            + quote(EXTERNAL_URL, safe="")
        ),
    ],
)
def test_bug07_bootstrap_all_invalid_candidates_raises_controlled_failure(
    isolated_env: Any,
    keyword_url: str,
) -> None:
    requested: list[str] = []
    tc = _PermissionsTc(
        {
            "application_groups": [
                {
                    "applications": [
                        {
                            "traditional_name": "畢業文件下載",
                            "url": EXTERNAL_URL,
                        },
                        {
                            "traditional_name": "教學評價",
                            "url": "https://evil.example.com/eval",
                        },
                    ]
                }
            ]
        },
        {
            "畢業文件下載": keyword_url,
            "教學評價": keyword_url,
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, json={"Role": "Student"})

    client = _client(tc, handler)
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._bootstrap_edurp(http)

    assert err.value.code == "urp_edurp_login_failed"
    assert requested == []


def test_bug07_bootstrap_propagates_needs_browser_sso_after_skipping_external_tile(
    isolated_env: Any,
) -> None:
    requested_hosts: list[str] = []
    tc = _PermissionsTc(
        {
            "application_groups": [
                {
                    "applications": [
                        {
                            "traditional_name": "畢業文件下載說明",
                            "url": EXTERNAL_URL,
                        },
                        {
                            "traditional_name": "畢業文件下載",
                            "url": GRAD_URL,
                        },
                    ]
                }
            ]
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requested_hosts.append(request.url.host or "")
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(403, text="forbidden")
        return httpx.Response(404)

    client = _client(tc, handler)
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._bootstrap_edurp(http)

    assert err.value.code == "needs_browser_sso"
    assert config.REGISTRY_HOST not in requested_hosts


def test_bug07_bootstrap_propagates_network_error_after_skipping_external_tile(
    isolated_env: Any,
) -> None:
    requested_hosts: list[str] = []
    tc = _PermissionsTc(
        {
            "application_groups": [
                {
                    "applications": [
                        {
                            "traditional_name": "畢業文件下載說明",
                            "url": EXTERNAL_URL,
                        },
                        {
                            "traditional_name": "畢業文件下載",
                            "url": GRAD_URL,
                        },
                    ]
                }
            ]
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requested_hosts.append(request.url.host or "")
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(404)

    client = _client(tc, handler)
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._bootstrap_edurp(http)

    assert err.value.code == "network_error"
    assert config.REGISTRY_HOST not in requested_hosts


@pytest.mark.parametrize("code", ["needs_browser_sso", "network_error"])
def test_bug07_bootstrap_does_not_swallow_keyword_lookup_errors(
    isolated_env: Any,
    code: str,
) -> None:
    class _RaisingKeywordTc:
        def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
            raise AppError(code, "lookup failed")

    client = _client(_RaisingKeywordTc())
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._bootstrap_edurp(http)

    assert err.value.code == code


@pytest.mark.parametrize("code", ["needs_browser_sso", "network_error"])
def test_bug07_iter_campus_app_urls_does_not_swallow_auth_or_network_errors(
    isolated_env: Any,
    code: str,
) -> None:
    class _RaisingPermissionsTc:
        def _fetch_raw_permissions(self) -> tuple[Any, str]:
            raise AppError(code, "permissions failed")

    client = _client(_RaisingPermissionsTc())
    with pytest.raises(AppError) as err:
        client._iter_edurp_campus_app_urls()

    assert err.value.code == code


def test_bug07_open_candidate_rejects_external_host_without_get(
    isolated_env: Any,
) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, text="<html>should not be requested</html>")

    client = _client(_PermissionsTc({}), handler)
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._open_edurp_candidate_url(http, EXTERNAL_URL)

    assert err.value.code == "disallowed_host"
    assert requested == []
