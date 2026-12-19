"""URP Edurp portal, student status, thesis base, graduation documents, and evaluations."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from .config import URP_HOST
from .errors import AppError
from .urp_academic import (
    EDURP_APP_CENTER_URL,
    EDURP_APP_URL_TEMPLATE,
    EDURP_BASE_URL,
    EDURP_LOGIN_URL,
    STUDENT_DATA_BASE_URL,
    SURVEY_MANAGEMENT_API_URL,
    SURVEY_SERVICE_API_URL,
    THESIS_BASE_URL,
    parse_graduation_documents,
    parse_graduation_status,
    parse_student_registration_html,
    parse_student_transcript_html,
    parse_survey_plans,
    parse_thesis_categories_html,
    parse_thesis_detail_html,
    parse_thesis_plan_html,
    parse_thesis_search_result_html,
)
from .urp_base import UrpBaseClient


class UrpEdurpMixin(UrpBaseClient):
    """Student status, thesis plan/base, graduation documents, and teaching evaluations."""

    def _bootstrap_edurp(self, client: httpx.Client) -> None:
        """Login to the Edurp.Web portal using a fresh token from any available Edurp Student Center tile."""
        candidate_groups: tuple[tuple[str, ...], ...] = (
            ("畢業文件下載", "Graduation file download"),
            ("教學評價", "教学评价", "Teaching Evaluation", "Teaching evaluation"),
            ("選課", "选课", "Course Selection", "選科"),
            ("應用中心", "System Application Center", "Edurp"),
        )
        resp: httpx.Response | None = None
        other = ""
        for keywords in candidate_groups:
            try:
                candidate_resp = self._open_campus_app(client, keywords)
            except AppError as exc:
                if exc.code in {"campus_app_not_found", "urp_app_not_found", "not_found"}:
                    continue
                raise
            candidate_other = parse_qs(urlparse(str(candidate_resp.url)).query).get("other", [""])[0]
            if candidate_other:
                resp = candidate_resp
                other = candidate_other
                break
        if not other or resp is None:
            raise AppError(
                "urp_edurp_login_failed",
                "無法取得 URP Edurp 登入憑證。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話後重試。",
            )
        login_resp = self._request_post(
            client,
            EDURP_LOGIN_URL,
            json_body={"other": other},
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Referer": str(resp.url),
            },
        )
        if login_resp.status_code >= 400:
            raise AppError(
                "urp_edurp_login_failed",
                f"URP Edurp 登入失敗（HTTP {login_resp.status_code}）。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話後重試。",
            )

    def _edurp_get_json(
        self,
        client: httpx.Client,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        merged_headers = {"Accept": "application/json"}
        if headers:
            merged_headers.update(headers)
        try:
            resp = self._request_get(client, url, params=params, headers=merged_headers)
        except httpx.HTTPError as exc:
            raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
        if resp.status_code in (401, 403):
            raise AppError(
                "needs_browser_sso",
                "URP 子系統會話已過期或無權存取。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話。",
            )
        if resp.status_code >= 400:
            raise AppError("urp_fetch_failed", f"讀取 URP 資料失敗（HTTP {resp.status_code}）。")
        try:
            return resp.json()
        except ValueError as exc:
            raise AppError("invalid_json", "URP 回傳非 JSON 資料。") from exc

    def _resolve_edurp_app_url(
        self,
        client: httpx.Client,
        *,
        name_contains: str,
        path_equals: str = "",
    ) -> str:
        apps = self._edurp_get_json(client, EDURP_APP_CENTER_URL)
        if not isinstance(apps, list):
            raise AppError("unexpected_upstream_schema", "URP 應用中心清單格式異常。")
        target: dict[str, Any] | None = None
        for item in apps:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").strip("/").lower()
            name = str(item.get("name") or "")
            if path_equals and path == path_equals.strip("/").lower():
                target = item
                break
            if name_contains and name_contains in name:
                target = item
                break
        if target is None or target.get("id") is None:
            raise AppError("urp_app_not_found", f"在 URP 應用中心找不到入口：{name_contains}")
        url = str(
            self._edurp_get_json(
                client,
                EDURP_APP_URL_TEMPLATE.format(app_id=target["id"]),
            )
            or ""
        ).strip()
        if not url:
            raise AppError("urp_app_not_found", "URP 未回傳子系統入口網址。")
        self._ensure_allowed_host(url)
        return url

    def get_graduation_documents(self) -> dict[str, Any]:
        """Read graduation-file download eligibility and available document types."""
        with self._session_client() as client:
            self._bootstrap_edurp(client)
            status_raw = self._edurp_get_json(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GraduationStatus",
            )
            docs_raw = self._edurp_get_json(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GetExportFilePara",
            )
        status = parse_graduation_status(status_raw)
        documents = parse_graduation_documents(docs_raw)
        for doc in documents:
            doc["downloadable"] = status["eligible"]
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **status,
            "count": len(documents),
            "documents": documents,
        }

    def get_graduation_document_download_link(
        self,
        document: str,
        *,
        download_broker: Any = None,
    ) -> dict[str, Any]:
        """Return a short-lived local one-time brokered download URL for an eligible graduation document."""
        query = str(document or "").strip()
        if not query:
            raise AppError("invalid_document", "請指定畢業文件名稱或文件代碼。")
        with self._session_client() as client:
            self._bootstrap_edurp(client)
            status = parse_graduation_status(
                self._edurp_get_json(
                    client,
                    f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GraduationStatus",
                )
            )
            if not status["eligible"]:
                raise AppError(
                    "graduation_not_eligible",
                    status["message"] or "目前不符合畢業文件下載資格。",
                )
            docs = parse_graduation_documents(
                self._edurp_get_json(
                    client,
                    f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GetExportFilePara",
                )
            )
            target = next(
                (
                    doc
                    for doc in docs
                    if query == doc["document_id"]
                    or query.lower() == doc["document_id"].lower()
                    or query == doc["name"]
                    or query.lower() == doc["name_en"].lower()
                ),
                None,
            )
            if target is None:
                raise AppError(
                    "document_not_found",
                    f"找不到畢業文件：{document}",
                    hint="可用代碼：" + "、".join(str(doc["document_id"]) for doc in docs),
                )
            raw_url = self._edurp_get_json(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/Download/{target['document_id']}",
            )
        upstream_url = str(raw_url or "").strip()
        parsed = urlparse(upstream_url)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != URP_HOST:
            raise AppError("unexpected_upstream_schema", "URP 回傳的畢業文件下載連結不在允許網域。")

        broker = download_broker
        if broker is None:
            from .config import resolve_paths
            from .download_links import DownloadLinkBroker
            from .http_client import TronClassHttpClient
            from .tronclass import TronClassClient

            http_cli = TronClassHttpClient(self.vault, transport=self._transport)
            broker = DownloadLinkBroker(
                self.vault,
                http_client=http_cli,
                tronclass=self._tronclass or TronClassClient(http_cli),
                cache_dir=resolve_paths().cache_dir,
                allow_local_server=True,
            )
            broker.media_transport = self._transport

        ticket_info = broker.issue_external_url(
            external_url=upstream_url,
            filename=f"{target['document_id']}.pdf",
            allowed_hosts={URP_HOST},
            use_auth_cookies=True,
        )
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "document_id": target["document_id"],
            "name": target["name"],
            "name_en": target["name_en"],
            **ticket_info,
        }

    def get_student_status(self) -> dict[str, Any]:
        """Read URP registration history and transcript availability (no personal contact PII)."""
        with self._session_client() as client:
            self._open_campus_app(client, ("學籍資訊", "Student Status Info"))
            register_resp = self._follow_urp_url(
                client,
                f"{STUDENT_DATA_BASE_URL}/RegisterData",
            )
            transcript_resp = self._follow_urp_url(
                client,
                f"{STUDENT_DATA_BASE_URL}/StudentTranscript",
            )
        registration = parse_student_registration_html(register_resp.text)
        transcript = parse_student_transcript_html(transcript_resp.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "registration": registration,
            "transcript": transcript,
        }

    def get_thesis_plan(self) -> dict[str, Any]:
        """Read the student's thesis plan list from URP."""
        with self._session_client() as client:
            resp = self._open_campus_app(client, ("論文計劃", "Thesis Plan"))
        parsed = parse_thesis_plan_html(resp.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def _open_thesis_base(self, client: httpx.Client) -> tuple[str, httpx.Response]:
        resp = self._open_campus_app(client, ("論文庫", "Thesis Base"))
        x2z = parse_qs(urlparse(str(resp.url)).query).get("x2z", [""])[0]
        if not x2z:
            raise AppError("urp_fetch_failed", "未能取得論文庫暫時授權參數。")
        return x2z, resp

    def list_thesis_categories(self) -> dict[str, Any]:
        """List accepted thesis-base browse categories (faculties and subjects)."""
        with self._session_client() as client:
            x2z, _ = self._open_thesis_base(client)
            easy = self._follow_urp_url(
                client,
                f"{THESIS_BASE_URL}/EasySearch?{urlencode({'x2z': x2z})}",
            )
        parsed = parse_thesis_categories_html(easy.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def search_thesis_base(
        self,
        *,
        query: str = "",
        faculty: str = "",
        subject: str = "",
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search or browse the CityU thesis base."""
        term = str(query or "").strip()
        faculty_value = str(faculty or "").strip()
        subject_value = str(subject or "").strip()
        if not (term or faculty_value or subject_value):
            raise AppError("invalid_query", "請提供 query、faculty 或 subject 其中一項。")
        safe_limit = max(1, min(limit, 50))
        safe_offset = max(0, offset)

        with self._session_client() as client:
            x2z, _ = self._open_thesis_base(client)
            easy = self._follow_urp_url(
                client,
                f"{THESIS_BASE_URL}/EasySearch?{urlencode({'x2z': x2z})}",
            )
            if term:
                resp = self._request_post(
                    client,
                    f"{THESIS_BASE_URL}/SearchResult?{urlencode({'x2z': x2z})}",
                    data={
                        "SearchKey": term,
                        "IsAnything": "False",
                        "IsElectronicFullText": "false",
                        "IsTopicTitle": "true",
                        "IsStudent": "true",
                        "IsAdvisor": "true",
                        "IsKeyword": "true",
                        "IsAbstract": "true",
                    },
                    headers={
                        "Accept": "text/html,application/xhtml+xml",
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Referer": str(easy.url),
                    },
                )
                if resp.status_code >= 400:
                    raise AppError("urp_fetch_failed", f"論文庫查詢失敗（HTTP {resp.status_code}）。")
                filter_echo: dict[str, Any] = {"query": term}
            else:
                categories = parse_thesis_categories_html(easy.text)["categories"]
                wanted = subject_value or faculty_value
                preferred_type = "AcademicSubjectGroup" if subject_value else "Sdept"
                candidates = [cat for cat in categories if wanted in cat["label"] or cat["label"] in wanted]
                if not candidates:
                    raise AppError(
                        "thesis_category_not_found",
                        f"找不到論文庫分類：{wanted}",
                        hint="請先呼叫 list_thesis_categories 查看可用學院與學科名稱。",
                    )
                target = next(
                    (cat for cat in candidates if cat["search_type"] == preferred_type),
                    candidates[0],
                )
                resp = self._follow_urp_url(
                    client,
                    f"{THESIS_BASE_URL}/SearchResult?"
                    + urlencode(
                        {
                            "searchId": target["search_id"],
                            "searchKey": target["search_key"],
                            "searchType": target["search_type"],
                            "x2z": x2z,
                        }
                    ),
                )
                filter_echo = (
                    {"subject": target["label"]} if subject_value else {"faculty": target["label"]}
                )

        parsed = parse_thesis_search_result_html(resp.text)
        all_results = parsed["results"]
        sliced = all_results[safe_offset : safe_offset + safe_limit]
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **filter_echo,
            "total_results": parsed["total_results"],
            "offset": safe_offset,
            "count": len(sliced),
            "results": sliced,
        }

    def get_thesis_detail(self, thesis_id: int) -> dict[str, Any]:
        """Read a thesis detail record from the CityU thesis base."""
        if thesis_id <= 0:
            raise AppError("invalid_id", "論文編號必須為正整數。")
        with self._session_client() as client:
            x2z, _ = self._open_thesis_base(client)
            resp = self._follow_urp_url(
                client,
                f"{THESIS_BASE_URL}/TopicDetail/{thesis_id}?{urlencode({'x2z': x2z})}",
            )
        parsed = parse_thesis_detail_html(resp.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "thesis_id": thesis_id,
            **parsed,
        }

    def get_teaching_evaluations(self) -> dict[str, Any]:
        """Read pending teaching-evaluation questionnaires from URP's survey system."""
        with self._session_client() as client:
            self._bootstrap_edurp(client)
            survey_url = self._resolve_edurp_app_url(
                client,
                name_contains="教學評價",
                path_equals="survey",
            )
            other = parse_qs(urlparse(survey_url).query).get("other", [""])[0]
            if not other:
                raise AppError("urp_evaluation_auth_failed", "URP 未回傳教學評價授權參數。")
            verify = self._request_get(
                client,
                f"{SURVEY_MANAGEMENT_API_URL}/users/verify",
                params={"other": other},
                headers={"Accept": "application/json"},
            )
            if verify.status_code >= 400:
                raise AppError(
                    "urp_evaluation_auth_failed",
                    f"教學評價系統驗證失敗（HTTP {verify.status_code}）。",
                )
            try:
                access_token = str(verify.json().get("access_token") or "")
            except (ValueError, AttributeError) as exc:
                raise AppError("invalid_json", "教學評價驗證回應格式異常。") from exc
            if not access_token:
                raise AppError("urp_evaluation_auth_failed", "教學評價系統未回傳有效登入憑證。")
            bearer = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
            me = self._edurp_get_json(
                client,
                f"{SURVEY_MANAGEMENT_API_URL}/users/me",
                headers=bearer,
            )
            user_id = me.get("id") if isinstance(me, dict) else None
            if not user_id:
                raise AppError("unexpected_upstream_schema", "教學評價系統缺少使用者識別。")
            seme_type_resp = self._request_get(
                client,
                f"{SURVEY_MANAGEMENT_API_URL}/seme/type/me",
                headers=bearer,
            )
            seme_type = ""
            if seme_type_resp.status_code == 200:
                try:
                    seme_type = str(seme_type_resp.json() or "")
                except ValueError:
                    seme_type = ""
            pending_resp = self._request_get(
                client,
                f"{SURVEY_SERVICE_API_URL}/plans/me/canWrite",
                params={"userId": user_id, "planStatus": "InProgress"},
                headers=bearer,
            )
            if pending_resp.status_code >= 400:
                raise AppError(
                    "urp_evaluation_fetch_failed",
                    f"讀取教學評價問卷失敗（HTTP {pending_resp.status_code}）。",
                )
            try:
                pending_raw = pending_resp.json()
            except ValueError as exc:
                raise AppError("invalid_json", "教學評價問卷回應格式異常。") from exc
            pending = parse_survey_plans(pending_raw)

            completed: list[dict[str, Any]] = []
            history_available = False
            history_resp = self._request_get(
                client,
                f"{SURVEY_SERVICE_API_URL}/plans/me",
                params={"userId": user_id},
                headers=bearer,
            )
            if history_resp.status_code == 200:
                try:
                    all_plans = parse_survey_plans(history_resp.json())
                    pending_ids = {plan.get("plan_id") for plan in pending}
                    completed_statuses = {"completed", "finished", "done", "submitted"}
                    completed = [
                        plan
                        for plan in all_plans
                        if plan.get("plan_id") not in pending_ids
                        and str(plan.get("status") or "").strip().lower() in completed_statuses
                    ]
                    history_available = True
                except (ValueError, AppError):
                    pass

        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "semester_type": seme_type,
            "pending_count": len(pending),
            "pending": pending,
            "history_available": history_available,
            "completed_count": len(completed),
            "completed": completed,
            "message": (
                "目前沒有需要填寫的教學評價問卷。"
                if not pending
                else f"目前有 {len(pending)} 份可填寫的教學評價問卷。"
            ),
        }
