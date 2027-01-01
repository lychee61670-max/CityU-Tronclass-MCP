"""Archived clients for the isolated regression suite only.

The installed distribution has no methods for these operations. These
test-only subclasses use synthetic transports. Production modules never
import them and they are not part of any server, CLI, or wheel.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

import httpx

from cityu_tronclass_mcp.config import TRONCLASS_HOST, URP_HOST
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    TronClassHttpClient,
    ensure_allowed_url,
    is_login_redirect_url,
    is_logout_redirect_url,
)
from cityu_tronclass_mcp.privacy import strip_hidden_html
from cityu_tronclass_mcp.tronclass import (
    DISCUSSION_TOPIC_DETAIL_FIELDS,
    _checked_listing,
    _discussion_metadata,
    _now_iso,
    _page_continuation,
    _sanitize_discussion_reply,
    _sanitize_discussion_topic,
)
from cityu_tronclass_mcp.tronclass import TronClassClient as BaseTronClassClient
from cityu_tronclass_mcp.urp_academic import (
    EDURP_BASE_URL,
    SURVEY_MANAGEMENT_API_URL,
    SURVEY_SERVICE_API_URL,
    THESIS_BASE_URL,
    ensure_json_not_error_envelope,
    parse_survey_plans,
    parse_thesis_categories_html,
    parse_thesis_search_result_html,
    sanitize_survey_text,
)
from cityu_tronclass_mcp.urp_edurp import _safe_urlparse
from cityu_tronclass_mcp.urp_room_booking import (
    _BOOKING_CODE_KINDS,
    _BOOKING_FLAG_KEYS,
    _BOOKING_LOCK,
    _booking_code_result,
    _booking_error_field_has_real_error,
    _booking_flag,
    _booking_is_numeric_scalar,
    _booking_receipt_has_conflict,
    _booking_response_flag,
    _extract_booking_error_text,
    _has_higher_application_number,
    _unique_receipt_keys,
    _unknown_booking_receipt,
)
from cityu_tronclass_mcp.urp_rooms import (
    BOOKING_EXPLICIT_ERROR_KEYS,
    build_room_booking_payload,
    extract_booking_html_error_message,
    normalize_booking_key,
    parse_room_workflow_form,
    parse_workflow_room_templates,
)
from cityu_tronclass_mcp.urp_services import UrpServicesClient as BaseUrpServicesClient
from cityu_tronclass_mcp.urp_workflows import WORKFLOW_LIST_URL, WORKFLOW_NEW_URL
from cityu_tronclass_mcp.vault import session_identity_digest


class TronClassClient(BaseTronClassClient):
    """Run the retained topic handler against an in-memory HTTP double."""

    def get_discussion_topic(
        self,
        topic_id: int,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fetch a TronClass forum topic with sanitized replies and nested comments."""
        if isinstance(self.http, TronClassHttpClient) and not isinstance(self.http._transport, httpx.MockTransport):
            raise AssertionError("Archived topic reader requires a mock transport")
        if topic_id <= 0:
            raise AppError("invalid_id", "討論主題 ID 必須為正整數。")
        safe_limit = max(1, min(limit, 200))
        safe_offset = max(0, offset)
        data, source_url = self.http.get_json(
            f"/api/topics/{topic_id}",
            params={
                "fields": DISCUSSION_TOPIC_DETAIL_FIELDS,
                "offset": safe_offset,
                "limit": safe_limit,
            },
        )
        payload = _checked_listing(data, "討論主題")
        topic = _sanitize_discussion_topic(payload)
        if "topic_id" in topic and topic["topic_id"] != topic_id:
            raise AppError("topic_mismatch", "TronClass 回傳的主題與指定主題不一致。")
        if topic.get("is_deleted"):
            raise AppError("not_found", "TronClass 討論主題已刪除。")
        if not topic and not isinstance(payload.get("replies"), list):
            raise AppError("unexpected_upstream_schema", "TronClass 回傳缺少可核對的討論主題資料。")
        gaps: list[str] = []
        if "topic_id" not in topic:
            gaps.append("missing_topic_id")
        replies_out: list[dict[str, Any]] = []
        raw_replies = payload.get("replies")
        page_replies: list[Any] = []
        declared_total_replies = _discussion_metadata(
            (payload,),
            ("reply_count", "total_replies", "total_reply_count", "total", "total_count"),
            "reply_totals",
            gaps,
        )
        declared_offset = _discussion_metadata((payload,), ("offset",), "offset", gaps)
        declared_page = _discussion_metadata((payload,), ("page",), "page", gaps)
        declared_pages = _discussion_metadata((payload,), ("pages", "total_pages"), "pages", gaps)
        declared_more = _page_continuation((payload,), gaps)
        if declared_offset is not None and declared_offset != safe_offset:
            gaps.append("offset_mismatch")
        if safe_offset == 0 and declared_page is not None and declared_page != 1:
            gaps.append("page_mismatch")
        local_truncated = False
        offset_ignored = False
        if isinstance(raw_replies, list):
            raw_count = len(raw_replies)
            if safe_offset > 0 and raw_count > 0:
                if declared_total_replies is not None and declared_total_replies > 0:
                    remaining_after_offset = max(0, declared_total_replies - safe_offset)
                    if raw_count > remaining_after_offset:
                        # More replies than could remain after the requested offset:
                        # upstream returned the full list and ignored offset.
                        offset_ignored = True
                elif raw_count > safe_limit:
                    # Without a declared total, a response larger than the requested
                    # page size is the only reliable sign that paging was ignored.
                    offset_ignored = True
            if offset_ignored:
                page_replies = raw_replies[safe_offset : safe_offset + safe_limit]
                local_truncated = safe_offset + len(page_replies) < raw_count
            else:
                page_replies = raw_replies[:safe_limit]
                local_truncated = raw_count > safe_limit
            replies_out = [
                entry
                for entry in (
                    _sanitize_discussion_reply(reply, topic_id=topic_id, gaps=gaps)
                    for reply in page_replies
                )
                if entry
            ]
        else:
            gaps.append("missing_replies")
        reply_ids = [row["reply_id"] for row in replies_out if "reply_id" in row]
        if len(reply_ids) != len(page_replies):
            gaps.append("invalid_reply")
        if len(reply_ids) != len(set(reply_ids)):
            gaps.append("duplicate_reply")
        explicit_has_more = payload.get("has_more")
        if isinstance(explicit_has_more, bool):
            has_more = explicit_has_more
        elif declared_total_replies is not None:
            has_more = safe_offset + len(page_replies) < declared_total_replies
        else:
            has_more = len(page_replies) >= safe_limit
        if offset_ignored or local_truncated:
            has_more = local_truncated
        if not page_replies:
            has_more = False
            if declared_more is True:
                gaps.append("empty_continuation")
        # A server may supply one complete page that has to be sliced locally.
        # In that case the local continuation is independent of its page count.
        if not offset_ignored and not local_truncated:
            if declared_more is not None and declared_more != has_more:
                gaps.append("conflicting_has_more")
            page = declared_page if declared_page is not None else (1 if safe_offset == 0 else None)
            if declared_pages is not None and page is not None and (
                (page_replies and page > declared_pages) or has_more != (page < declared_pages)
            ):
                gaps.append("conflicting_pages")
        if declared_total_replies is not None:
            consumed = safe_offset + len(page_replies)
            if (page_replies and consumed > declared_total_replies) or (
                has_more != (consumed < declared_total_replies)
            ):
                gaps.append("total_mismatch")
        elif not isinstance(explicit_has_more, bool):
            gaps.append("unknown_reply_total")
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "topic": topic,
            "offset": safe_offset,
            "limit": safe_limit,
            "has_more": has_more,
            "next_offset": safe_offset + len(page_replies) if has_more else None,
            "source_total": declared_total_replies,
            "topic_identity_verified": "topic_id" in topic,
            "replies_available": isinstance(raw_replies, list),
            "complete": safe_offset == 0 and not has_more and not gaps,
            "gaps": list(dict.fromkeys(gaps)),
            "reply_count": len(replies_out),
            "replies": replies_out,
        }


class UrpServicesClient(BaseUrpServicesClient):
    """Retain prior behavior only on isolated httpx test transports."""

    def _require_mock_transport(self):
        if not isinstance(self._transport, httpx.MockTransport):
            raise AssertionError("Archived service requires a mock transport")

    def get_graduation_document_download_link(
        self,
        document: str,
        *,
        download_broker: Any = None,
    ) -> dict[str, Any]:
        """Return a short-lived local one-time brokered download URL for an eligible graduation document."""
        self._require_mock_transport()
        query = document.strip().casefold() if isinstance(document, str) else ""
        if not query:
            raise AppError("invalid_document", "請指定畢業文件名稱或文件代碼。")
        owner = self._graduation_owner()
        with self._session_client() as client:
            _, docs = self._graduation_listing(client, owner, require_eligible=True)
            # Even a no-match hint can disclose the previous owner's document codes.
            self._require_graduation_owner(owner)
            matches = [
                doc
                for doc in docs
                if any(query == doc[key].casefold() for key in ("document_id", "name", "name_en"))
            ]
            if not matches:
                raise AppError(
                    "document_not_found",
                    "找不到指定的畢業文件。",
                    hint="可用代碼：" + "、".join(str(doc["document_id"]) for doc in docs),
                )
            target = matches[0]
            code = target["document_id"].casefold()
            if len(matches) != 1 or sum(doc["document_id"].casefold() == code for doc in docs) != 1:
                raise AppError(
                    "ambiguous_document",
                    "畢業文件名稱或代碼對應多項資料，無法安全確定下載項目。",
                    hint="請核對 get_graduation_documents 清單並指定唯一的文件代碼。",
                )
            # This GET may issue a private link. Re-check the owner just before
            # sending and never replay it after a timeout or an uncertain response.
            self._require_graduation_owner(owner)
            response = self._request_get(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/Download/{target['document_id']}",
                headers={"Accept": "application/json"},
                max_retries=0,
            )
            self._ensure_urp_session_response(response, context="URP 畢業文件")
            if response.status_code != 200:
                raise AppError("urp_fetch_failed", f"讀取 URP 資料失敗（HTTP {response.status_code}）。")
            try:
                raw_url = response.json()
            except ValueError as exc:
                raise AppError("invalid_json", "URP 回傳非 JSON 資料。") from exc
            if not isinstance(raw_url, str):
                raise AppError("unexpected_upstream_schema", "URP 畢業文件連結格式異常。")
            upstream_url = raw_url.strip()
            ensure_allowed_url(
                upstream_url,
                allowed_hosts={URP_HOST},
                error_code="unexpected_upstream_schema",
            )

        broker = download_broker
        if broker is None:
            broker = self._get_default_download_broker()
            if self._transport is not None:
                broker.media_transport = self._transport

        self._require_graduation_owner(owner)
        ticket_info = broker.issue_external_url(
            external_url=upstream_url,
            filename=f"{target['document_id']}.pdf",
            allowed_hosts={URP_HOST},
            use_auth_cookies=True,
            resource_key=f"graduation_document:{target['document_id']}",
        )
        self._require_graduation_owner(owner)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "document_id": target["document_id"],
            "name": target["name"],
            "name_en": target["name_en"],
            **ticket_info,
        }

    def _search_thesis_keywords(
        self, client: httpx.Client, index: httpx.Response, query: str
    ) -> httpx.Response:
        """Mirror the simple search page. Keep every request on the fixed URP origin."""
        self._require_mock_transport()
        from cityu_tronclass_mcp.thesis_search import require_keyword_panel, simple_search_defaults

        require_keyword_panel(index.text, str(index.url))
        # The form is inserted into the index by an AJAX GET. EasySearch is
        # not the submitting document. Do not copy launch secrets into headers.
        form = self._request_get(
            client,
            f"{THESIS_BASE_URL}/EasySearch",
            headers={"Accept": "*/*", "X-Requested-With": "XMLHttpRequest", "Referer": THESIS_BASE_URL},
        )
        self._ensure_urp_session_response(form, context="URP 論文庫簡易查詢")
        if form.status_code != 200:
            raise AppError("urp_fetch_failed", f"未能讀取論文庫查詢表單（HTTP {form.status_code}）。")
        fields = simple_search_defaults(form.text, query)
        response = self._request_post(
            client,
            f"{THESIS_BASE_URL}/SearchResult",
            data=fields,
            headers={
                "Accept": "text/html,application/xhtml+xml",
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": f"https://{URP_HOST}",
                "Referer": THESIS_BASE_URL,
            },
            # Search-history recording is unknown. Never repeat a query automatically.
            max_retries=0,
        )
        self._ensure_urp_session_response(response, context="URP 論文庫查詢")
        if response.status_code != 200:
            raise AppError("urp_fetch_failed", f"論文庫查詢失敗（HTTP {response.status_code}）。")
        return response

    def search_thesis_base(
        self,
        *,
        query: str = "",
        faculty: str = "",
        subject: str = "",
        limit: int = 20,
        offset: int = 0,
        local_keyword: str = "",
        year: int | None = None,
        citation_format: str = "none",
    ) -> dict[str, Any]:
        """Search or browse the CityU thesis base."""
        self._require_mock_transport()
        from cityu_tronclass_mcp.search_text import search_key
        from cityu_tronclass_mcp.thesis_search import refine_theses, validate_options

        validate_options(local_keyword=local_keyword, year=year, citation_format=citation_format)
        term = str(query or "").strip()
        faculty_value = str(faculty or "").strip()
        subject_value = str(subject or "").strip()
        provided_filters = [
            name
            for name, value in (
                ("query", term),
                ("faculty", faculty_value),
                ("subject", subject_value),
            )
            if value
        ]
        if not provided_filters:
            raise AppError("invalid_query", "請提供 query、faculty 或 subject 其中一項。")
        if len(provided_filters) > 1:
            raise AppError(
                "invalid_query",
                "query、faculty、subject 一次只能提供一項，不可合併使用。",
                hint="請分開查詢：關鍵字使用 query，學院使用 faculty，學科使用 subject。",
            )
        safe_limit = max(1, min(limit, 50))
        safe_offset = max(0, offset)

        with self._session_client() as client:
            x2z, index = self._open_thesis_base(client)
            if term:
                resp = self._search_thesis_keywords(client, index, term)
                filter_echo: dict[str, Any] = {"query": term, "search_scope": "urp_keyword_result_table"}
            else:
                easy = self._follow_urp_url(
                    client,
                    f"{THESIS_BASE_URL}/EasySearch?{urlencode({'x2z': x2z})}",
                )
                categories = parse_thesis_categories_html(easy.text)["categories"]
                wanted = subject_value or faculty_value
                preferred_type = "AcademicSubjectGroup" if subject_value else "Sdept"
                valid_categories = [
                    cat for cat in categories if isinstance(cat, dict) and str(cat.get("label") or "").strip()
                ]
                target = self._match_thesis_category(
                    valid_categories,
                    wanted,
                    preferred_type,
                )
                if target is None or str(target.get("search_type")).casefold() != preferred_type.casefold():
                    # Fall back to script-insensitive labels only. Always use
                    # the original URP category ID and search key for requests.
                    folded = self._match_thesis_category(
                        [dict(cat, label=search_key(cat["label"]), original=cat) for cat in valid_categories],
                        search_key(wanted),
                        preferred_type,
                    )
                    if folded and (
                        target is None or str(folded.get("search_type")).casefold() == preferred_type.casefold()
                    ):
                        target = folded["original"]
                if target is None:
                    raise AppError(
                        "thesis_category_not_found",
                        f"找不到論文庫分類：{wanted}",
                        hint="請先呼叫 list_thesis_categories 查看可用學院與學科名稱。",
                    )
                matched_label = " ".join(str(target.get("label") or "").split())
                matched_search_id = str(target.get("search_id") or "").strip()
                matched_search_key = str(target.get("search_key") or "").strip()
                actual_type = str(target.get("search_type") or "").strip()
                resp = self._follow_urp_url(
                    client,
                    f"{THESIS_BASE_URL}/SearchResult?"
                    + urlencode(
                        {
                            "searchId": matched_search_id,
                            "searchKey": matched_search_key,
                            "searchType": actual_type,
                            "x2z": x2z,
                        }
                    ),
                )
                filter_echo: dict[str, Any] = {
                    ("subject" if subject_value else "faculty"): matched_label,
                    "search_type": actual_type,
                    "matched_category": {
                        "label": matched_label,
                        "count": target.get("count"),
                        "search_id": matched_search_id,
                        "search_key": matched_search_key,
                        "search_type": actual_type,
                    },
                }

            category_count = filter_echo.get("matched_category", {}).get("count")
            try:
                parsed = parse_thesis_search_result_html(
                    resp.text, include_coverage=True, category_count=category_count
                )
            except AppError as exc:
                if exc.code == "thesis_search_failed" and term:
                    raise AppError(
                        exc.code,
                        exc.message,
                        hint="校方頁面提示使用繁體字。亦可從 list_thesis_categories 選擇 faculty 或 subject，以 local_keyword 篩選該分類。",
                        details={"scope": "urp_keyword_search", "results_available": False},
                    ) from exc
                raise
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **filter_echo,
            "coverage": parsed["coverage"],
            **refine_theses(
                parsed["results"],
                local_keyword=local_keyword,
                year=year,
                citation_format=citation_format,
                limit=safe_limit,
                offset=safe_offset,
                category_count=category_count,
            ),
        }

    @staticmethod
    def _survey_headers(token: Any) -> dict[str, str]:
        if (
            not isinstance(token, str)
            or not token.strip()
            or not token.isascii()
            or not token.isprintable()
        ):
            raise AppError("urp_evaluation_auth_failed", "教學評價系統未回傳有效登入憑證。")
        return {"Authorization": f"Bearer {token.strip()}", "Accept": "application/json"}

    def _optional_survey_read(
        self,
        client: httpx.Client,
        url: str,
        headers: dict[str, str],
        params: dict[str, Any] | None = None,
    ) -> tuple[Any, str | None]:
        """A missing optional list must not discard a valid personal canWrite result."""
        self._require_mock_transport()
        try:
            response = self._request_get(client, url, params=params, headers=headers, record_403=False)
            if response.status_code != 403:
                self._ensure_urp_session_response(response, context="URP 教學評價")
            if response.status_code != 200:
                return None, f"http_{response.status_code}"
            try:
                return response.json(), None
            except ValueError:
                self._mark_inconclusive(response)
                return None, "invalid_json"
        except AppError as exc:
            if exc.code in {"needs_browser_sso", "not_authenticated", "session_changed"}:
                raise
            return None, exc.code

    def _student_expired_surveys(
        self,
        client: httpx.Client,
        bearer: dict[str, str],
        user_id: str | int,
    ) -> tuple[list[dict[str, Any]] | None, str, str | None]:
        """Follow the student page's exact display gate. Never probe a hidden list."""
        self._require_mock_transport()
        settings, issue = self._optional_survey_read(
            client,
            f"{SURVEY_MANAGEMENT_API_URL}/system-setting",
            bearer,
            {"keys": "Survey.IsShowExpiredSurvey"},
        )
        if issue:
            return None, "unavailable", issue
        if not isinstance(settings, dict):
            return None, "invalid", "invalid_setting"
        try:
            ensure_json_not_error_envelope(settings, context="URP 問卷顯示設定")
        except AppError as exc:
            return None, "invalid", exc.code
        # mySurvey.vue uses strict string equality, not JavaScript truthiness.
        if "surveyIsShowExpiredSurvey" not in settings:
            return None, "unspecified", "setting_absent"
        flag = settings["surveyIsShowExpiredSurvey"]
        if flag == "false":
            return None, "disabled", "not_enabled"
        if flag != "true":
            return None, "invalid", "invalid_setting"
        payload, issue = self._optional_survey_read(
            client, f"{SURVEY_SERVICE_API_URL}/plans/me/expired", bearer, {"userId": user_id}
        )
        if issue:
            return None, "enabled", issue
        try:
            rows = parse_survey_plans(payload, student_list=True)
        except AppError as exc:
            return None, "enabled", exc.code
        return [{**row, "is_expired": True} for row in rows], "enabled", None

    def get_teaching_evaluations(self) -> dict[str, Any]:
        """Read 'My Survey' lists. No answer, submission, or general plan-history request."""
        self._require_mock_transport()
        with self._session_client() as client:
            self._bootstrap_edurp(client)
            survey_url = self._resolve_edurp_app_url(
                client,
                name_contains="教學評價",
                path_equals="survey",
            )
            parsed_survey_url = _safe_urlparse(survey_url)
            other_values = (
                parse_qs(parsed_survey_url.query).get("other", [])
                if parsed_survey_url is not None
                else []
            )
            other = other_values[0] if other_values else ""
            if not other:
                raise AppError("urp_evaluation_auth_failed", "URP 未回傳教學評價授權參數。")
            verify = self._request_get(
                client,
                f"{SURVEY_MANAGEMENT_API_URL}/users/verify",
                params={"other": other},
                headers={"Accept": "application/json"},
                max_retries=0,
            )
            self._ensure_urp_session_response(verify, context="URP 教學評價驗證")
            if verify.status_code != 200:
                raise AppError(
                    "urp_evaluation_auth_failed",
                    f"教學評價系統驗證失敗（HTTP {verify.status_code}）。",
                )
            try:
                verify_payload = verify.json()
            except ValueError as exc:
                raise AppError("invalid_json", "教學評價驗證回應格式異常。") from exc
            if isinstance(verify_payload, dict):
                ensure_json_not_error_envelope(verify_payload, context="URP 教學評價授權")
            raw_access_token = (
                verify_payload.get("access_token")
                if isinstance(verify_payload, dict)
                else None
            )
            bearer = self._survey_headers(raw_access_token)
            me = self._edurp_get_json(
                client,
                f"{SURVEY_MANAGEMENT_API_URL}/users/me",
                headers=bearer,
            )
            if isinstance(me, dict):
                ensure_json_not_error_envelope(me, context="URP 教學評價使用者驗證")
            user_id = me.get("id") if isinstance(me, dict) else None
            if not (
                (type(user_id) is int and user_id > 0)
                or (isinstance(user_id, str) and user_id.strip() and user_id.isprintable())
            ):
                raise AppError("unexpected_upstream_schema", "教學評價系統缺少使用者識別。")
            # The portal updates its active credential on /users/me. Never
            # expose either the initial credential or its replacement.
            current = me.get("token")
            if isinstance(current, dict) and "accessToken" in current:
                ensure_json_not_error_envelope(current, context="URP 教學評價使用者授權")
                bearer = self._survey_headers(current["accessToken"])
            seme_raw, semester_issue = self._optional_survey_read(
                client, f"{SURVEY_MANAGEMENT_API_URL}/seme/type/me", bearer
            )
            seme_type = sanitize_survey_text(str(seme_raw)) if type(seme_raw) in (str, int) else ""
            pending_resp = self._request_get(
                client,
                f"{SURVEY_SERVICE_API_URL}/plans/me/canWrite",
                params={"userId": user_id, "planStatus": "InProgress"},
                headers=bearer,
            )
            self._ensure_urp_session_response(pending_resp, context="URP 教學評價問卷")
            if pending_resp.status_code != 200:
                raise AppError(
                    "urp_evaluation_fetch_failed",
                    f"讀取教學評價問卷失敗（HTTP {pending_resp.status_code}）。",
                )
            try:
                pending_raw = pending_resp.json()
            except ValueError as exc:
                raise AppError("invalid_json", "教學評價問卷回應格式異常。") from exc
            pending = parse_survey_plans(pending_raw, student_list=True)
            expired, display, expired_issue = self._student_expired_surveys(client, bearer, user_id)

        # Student rows describe targets, not personal submission receipts.
        # Keep source rows intact even when the same plan has multiple targets.
        pending_message = (
            f"目前可填清單有 {len(pending)} 份教學評價問卷。" if pending else "目前可填問卷清單為空。"
        )
        if expired is not None:
            expired_message = f"「我的問卷」另列 {len(expired)} 份已逾期問卷。"
        elif display == "disabled":
            expired_message = "校方未啟用逾期清單顯示，未讀取逾期問卷。"
        elif display == "unspecified":
            expired_message = "校方頁面未提供啟用標記，未讀取逾期問卷。"
        else:
            expired_message = "未能核實逾期問卷清單，請在「我的問卷」核對。"
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "semester_type": seme_type,
            "semester_type_available": bool(seme_type),
            "semester_type_issue": None if seme_type else semester_issue or "invalid_semester_type",
            "pending_available": True,
            "pending_count": len(pending),
            "pending": pending,
            "expired_available": expired is not None,
            "expired_setting": display,
            "expired_issue": expired_issue,
            "expired_count": len(expired) if expired is not None else None,
            "expired_without_completion_evidence": expired,
            # Legacy available refers to both semester metadata and history.
            # The student view has no personal submission-history list.
            "history_available": False,
            "history_issue": "not_in_student_view",
            "available": False,
            "completed_count": 0,
            "completed": [],
            "completion_evidence": "unknown",
            "all_completed": None,
            "student_view": {
                "source": "我的問卷",
                "pending_filter": "InProgress",
                "expired_requested": display == "enabled",
                "scope": (
                    "依本人可填及校方啟用的逾期清單逐列顯示。同一計劃可有不同評價對象，"
                    "兩清單不按計劃編號合併。計劃狀態不證明個人提交。"
                ),
            },
            "message": (
                pending_message + expired_message
                + "未取得個人提交歷史，完成情況未知。可填為零、逾期或 completed_count 為零均不能證明是否完成。"
            ),
        }

    def book_seminar_room(
        self,
        campus: str,
        date: str,
        start_time: str,
        end_time: str,
        room_id: str,
        purpose: str = "自習",
        *,
        submit: bool = True,
        on_before_submit: Callable[[], None] | None = None,
        expected_session: str | None = None,
    ) -> dict[str, Any]:
        """Submit a seminar room booking through URP `服務申請` (explicit user request only)."""
        self._require_mock_transport()
        if not isinstance(submit, bool):
            raise AppError("invalid_submit", "submit 必須為布林值，預覽請使用 False。")
        if expected_session is None:
            expected_session = session_identity_digest(self._load_record(), URP_HOST, TRONCLASS_HOST)
        if not submit:
            return self._book_seminar_room_impl(
                campus,
                date,
                start_time,
                end_time,
                room_id,
                purpose,
                submit=False,
                expected_session=expected_session,
                on_before_submit=None,
            )
        with _BOOKING_LOCK:
            return self._book_seminar_room_impl(
                campus,
                date,
                start_time,
                end_time,
                room_id,
                purpose,
                submit=True,
                expected_session=expected_session,
                on_before_submit=on_before_submit,
            )

    def _book_seminar_room_impl(
        self,
        campus: str,
        date: str,
        start_time: str,
        end_time: str,
        room_id: str,
        purpose: str = "自習",
        *,
        submit: bool = True,
        on_before_submit: Callable[[], None] | None = None,
        expected_session: str | None = None,
    ) -> dict[str, Any]:
        self._require_mock_transport()
        with self._checked_room_slot(
            campus, date, start_time, end_time, room_id, purpose, expected_session=expected_session
        ) as (client, campus_info, slot):
            list_resp = self._follow_ican_url(client, WORKFLOW_LIST_URL)
            templates = parse_workflow_room_templates(list_resp.text)
            template_id = templates.get(campus_info.key) or campus_info.template_id
            form_url = f"{WORKFLOW_NEW_URL}?templateId={template_id}"
            form_resp = self._follow_ican_url(client, form_url)
            form_info = parse_room_workflow_form(form_resp.text)
            if str(form_info.get("metadata_id") or "") != str(template_id):
                raise AppError(
                    "urp_template_mismatch",
                    "URP 研討室借用表單版本與預期不一致，已中止提交。",
                )
            payload = build_room_booking_payload(
                form_info,
                campus=campus_info,
                venue=slot["venue_description"],
                purpose=slot["purpose"],
            )
            if not submit:
                return {
                    "ok": True,
                    "status": "preview",
                    "message": (
                        "已核對研討室即時可用狀態與表單內容，尚未提交；"
                        "請向使用者確認後再提供確認令牌提交。"
                    ),
                    **slot,
                    "submitted": False,
                }

            headers = {
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": form_url,
                "Origin": f"https://{URP_HOST}",
            }
            before_apps = self._fetch_application_snapshot(
                client,
                campus_key=campus_info.key,
            )
            if session_identity_digest(self._load_record(), URP_HOST, TRONCLASS_HOST) != expected_session:
                raise AppError("confirmation_mismatch", "會話已變更，請重新預覽研討室預約。")
            if on_before_submit is not None:
                on_before_submit()
            try:
                post_resp = self._request_post_once(
                    client,
                    WORKFLOW_NEW_URL,
                    data=payload,
                    headers=headers,
                )
            except httpx.ConnectError as exc:
                raise AppError(
                    "network_error",
                    "連線至 URP 失敗，未能提交研討室預約申請。",
                ) from exc
            except httpx.HTTPError as exc:
                raise AppError(
                    "booking_result_unknown",
                    "提交研討室預約申請時連線中斷，無法確認學校是否已收到申請。",
                    hint="請先到 URP「我發起的申請」檢查，確認未提交後再重試。",
                ) from exc

        status = post_resp.status_code
        redact_vals = (
            form_info.get("create_for_no"),
            form_info.get("create_for_id"),
            form_info.get("title"),
        )
        if 300 <= status < 400:
            # A redirect is not a receipt. Do not follow it or replay the POST.
            location = post_resp.headers.get("location", "").strip()
            try:
                next_url = urljoin(WORKFLOW_NEW_URL, location)
                parsed_next = urlparse(next_url)
                _ = parsed_next.port
                next_host = (parsed_next.hostname or "").lower()
            except ValueError as exc:
                raise AppError(
                    "booking_result_unknown",
                    f"URP 回傳的重新導向網址格式異常（HTTP {status}），無法確認預約申請是否已建立。",
                    hint=(
                        "切勿自動重試；請先呼叫 list_my_service_applications "
                        "或到 URP「我發起的申請」檢查是否已產生新單號。"
                    ),
                ) from exc
            next_path = (parsed_next.path or "").lower()
            if (
                next_host != URP_HOST
                or is_login_redirect_url(next_url)
                or is_logout_redirect_url(next_url)
                or "/login" in next_path
                or "/signin" in next_path
            ):
                raise AppError(
                    "needs_browser_sso",
                    "URP 會話已進入登入流程，無法提交預約申請。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )
            after_apps = self._fetch_application_snapshot(
                campus_key=campus_info.key, expected_session=expected_session
            )
            raise _unknown_booking_receipt(
                f"URP 回傳未預期的重導向（HTTP {status}），無法確認預約申請是否已建立。",
                list_changed=_has_higher_application_number(before_apps, after_apps),
            )
        elif 500 <= status < 600:
            # A server error can follow a committed write. Even an unchanged
            # list cannot rule out a delayed update, so never retry the POST.
            after_apps = self._fetch_application_snapshot(
                campus_key=campus_info.key, expected_session=expected_session
            )
            raise _unknown_booking_receipt(
                f"URP 提交時發生伺服器錯誤（HTTP {status}），無法確認預約申請是否已建立。",
                list_changed=_has_higher_application_number(before_apps, after_apps),
            )
        elif not (200 <= status < 300):
            if status in (401, 403):
                raise AppError(
                    "needs_browser_sso",
                    "URP 拒絕提交預約申請，會話可能已過期或權限不足。",
                    hint="請先執行 `cityu-tronclass-mcp login-browser` 重新登入，再檢查 URP 權限。",
                )
            message = _extract_booking_error_text(
                post_resp.text,
                form_info.get("fields") if isinstance(form_info.get("fields"), list) else None,
                redact_values=redact_vals,
            )
            raise AppError(
                "urp_booking_failed",
                "URP 拒絕研討室預約申請"
                + (f"：{message}" if message else f"（HTTP {status}）。"),
                hint="請確認日期、時段、房間與用途，或先到 URP 服務申請頁面檢查表單要求。",
            )
        else:
            body_text = post_resp.text.strip()
            if self._looks_like_login_response(post_resp):
                raise AppError(
                    "needs_browser_sso",
                    "URP 回傳登入頁面，未能確認預約申請已提交。",
                    hint="請先執行 `cityu-tronclass-mcp login-browser` 重新登入，並檢查 URP「我發起的申請」。",
                )
            parsed_body: Any = None
            json_valid = False
            explicit_success = False
            ambiguous_response = False
            scalar_numeric_ambiguous = False
            if body_text:
                try:
                    parsed_body = json.loads(body_text, object_pairs_hook=_unique_receipt_keys)
                    json_valid = True
                except ValueError:
                    parsed_body = None

            if json_valid and isinstance(parsed_body, dict):
                flag_values: list[bool] = []
                has_ambiguous_flag = False
                code_failure = False
                code_success = False
                code_ambiguous = False
                error_present = False
                for raw_key, raw_value in parsed_body.items():
                    normalized_key = normalize_booking_key(raw_key)
                    if normalized_key in _BOOKING_FLAG_KEYS:
                        flag, ambiguous = _booking_response_flag(
                            normalized_key,
                            raw_value,
                        )
                        if ambiguous:
                            has_ambiguous_flag = True
                        elif flag is not None:
                            flag_values.append(flag)
                    elif normalized_key in _BOOKING_CODE_KINDS:
                        result, ambiguous = _booking_code_result(
                            _BOOKING_CODE_KINDS[normalized_key],
                            raw_value,
                        )
                        if result is False:
                            code_failure = True
                        elif result is True:
                            code_success = True
                        elif ambiguous:
                            code_ambiguous = True
                    elif (
                        normalized_key in BOOKING_EXPLICIT_ERROR_KEYS
                        and _booking_error_field_has_real_error(raw_value)
                    ):
                        error_present = True
                if (
                    any(flag is False for flag in flag_values)
                    or error_present
                    or code_failure
                ):
                    message = _extract_booking_error_text(
                        body_text,
                        form_info.get("fields") if isinstance(form_info.get("fields"), list) else None,
                        redact_values=redact_vals,
                    )
                    raise AppError(
                        "urp_booking_failed",
                        "URP 拒絕研討室預約申請"
                        + (f"：{message}" if message else "（伺服器回傳失敗狀態）。"),
                        hint="請確認日期、時段、房間與用途，或先到 URP 服務申請頁面檢查表單要求。",
                    )
                explicit_success = (
                    (any(flag is True for flag in flag_values) or code_success)
                    and not has_ambiguous_flag
                    and not code_ambiguous
                )
                if explicit_success and _booking_receipt_has_conflict(parsed_body):
                    raise _unknown_booking_receipt("URP 回執狀態互相矛盾，無法確認預約申請是否已建立。")
                ambiguous_response = has_ambiguous_flag or code_ambiguous
            elif json_valid and not isinstance(parsed_body, dict):
                if _booking_is_numeric_scalar(parsed_body):
                    # Bare numeric scalars have contradictory conventions
                    # (0 can mean success in some APIs and failure in others);
                    # the list cannot resolve that ambiguity.
                    ambiguous_response = True
                    scalar_numeric_ambiguous = True
                else:
                    scalar_flag = _booking_flag(parsed_body)
                    if scalar_flag is False:
                        raise AppError(
                            "urp_booking_failed",
                            "URP 拒絕研討室預約申請（伺服器回傳失敗狀態）。",
                            hint="請確認日期、時段、房間與用途，或先到 URP 服務申請頁面檢查表單要求。",
                        )
                    explicit_success = scalar_flag is True

            if not explicit_success:
                after_apps = self._fetch_application_snapshot(
                    expected_session=expected_session,
                    campus_key=campus_info.key,
                )
                list_changed = _has_higher_application_number(before_apps, after_apps)
                if not list_changed:
                    if "<" in body_text:
                        visible_html = strip_hidden_html(body_text)
                        visible_lower = visible_html.lower()
                        if "<form" in visible_lower and (
                            'name="password"' in visible_lower
                            or 'type="password"' in visible_lower
                        ):
                            raise AppError(
                                "needs_browser_sso",
                                "URP 回傳登入頁面，未能確認預約申請已提交。",
                                hint="請先執行 `cityu-tronclass-mcp login-browser` 重新登入，並檢查 URP「我發起的申請」。",
                            )
                    # If a higher number appeared, broad policy text or a dormant
                    # JS alert must not imply a definite failure and invite retries.
                    snapshots_available = (
                        before_apps is not None and after_apps is not None
                    )
                    if "<" in body_text:
                        html_err = extract_booking_html_error_message(
                            body_text,
                            redact_values=redact_vals,
                            include_plain=snapshots_available,
                        )
                        if html_err:
                            raise AppError(
                                "urp_booking_failed",
                                "URP 回傳拒絕或錯誤頁面，預約申請未成功"
                                + (f"：{html_err}" if html_err else "。"),
                                hint="請先到 URP「我發起的申請」檢查，確認未提交後再重試。",
                            )
                    # Broad page/JSON wording can also appear in success pages
                    # (for example historical or policy text). Only treat it
                    # as a confirmed failure when both the pre- and post-submit
                    # application snapshots were actually available; otherwise
                    # the honest result is "unknown" so callers do not retry
                    # blindly.
                    if (
                        snapshots_available
                        and "<" not in body_text
                        and json_valid
                        and ambiguous_response
                        and not scalar_numeric_ambiguous
                    ):
                        json_err = _extract_booking_error_text(
                            body_text,
                            form_info.get("fields") if isinstance(form_info.get("fields"), list) else None,
                            redact_values=redact_vals,
                        )
                        if json_err:
                            raise AppError(
                                "urp_booking_failed",
                                "URP 拒絕研討室預約申請" + f"：{json_err}",
                                hint="請確認日期、時段、房間與用途，或先到 URP 服務申請頁面檢查表單要求。",
                            )
                raise _unknown_booking_receipt(
                    f"URP 回傳未識別的 HTTP {status} 內容，無法正向確認預約申請是否已建立。",
                    list_changed=list_changed,
                )

        return {
            "ok": True,
            "status": "submitted",
            "message": (
                "已向 URP 提交研討室借用申請；仍需圖書館審批，"
                "請到 URP「我發起的申請」查看結果。"
            ),
            **slot,
            "submitted": True,
            "submitted_at": datetime.now(UTC).isoformat(),
        }
