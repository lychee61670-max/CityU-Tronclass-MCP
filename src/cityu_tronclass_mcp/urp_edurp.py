"""URP Edurp portal, student status, thesis base, graduation documents, and evaluations."""

from __future__ import annotations

import weakref
from datetime import UTC, datetime
from typing import Any
from urllib.parse import ParseResult, parse_qs, urlencode, urlparse

import httpx

from .academic_progress import document_guide, thesis_milestones
from .config import IDENTITY_HOST, URP_HOST
from .errors import AppError
from .http_client import ensure_allowed_url
from .urp_academic import (
    EDURP_APP_CENTER_URL,
    EDURP_APP_URL_TEMPLATE,
    EDURP_BASE_URL,
    EDURP_LOGIN_URL,
    STUDENT_DATA_BASE_URL,
    SURVEY_MANAGEMENT_API_URL,
    SURVEY_SERVICE_API_URL,
    THESIS_BASE_URL,
    ensure_json_not_error_envelope,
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
from .vault import session_identity_digest


def _safe_urlparse(url: Any) -> ParseResult | None:
    try:
        return urlparse(str(url or ""))
    except ValueError:
        return None


class UrpEdurpMixin(UrpBaseClient):
    """Student status, thesis plan/base, graduation documents, and teaching evaluations."""

    _EDURP_CANDIDATE_KEYWORD_GROUPS: tuple[tuple[str, ...], ...] = (
        ("畢業文件下載", "Graduation file download"),
        ("教學評價", "教学评价", "Teaching Evaluation", "Teaching evaluation"),
        ("選課", "选课", "Course Selection"),
        ("Edurp", "outerLogin"),
        ("選科",),
        ("應用中心", "System Application Center"),
    )
    _EDURP_CANDIDATE_ERROR_CODES = frozenset(
        {
            "campus_app_not_found",
            "urp_app_not_found",
            "not_found",
            "urp_fetch_failed",
            "too_many_redirects",
            "disallowed_host",
        }
    )

    @staticmethod
    def _edurp_other_from_url(url: str) -> str:
        parsed = _safe_urlparse(url)
        if parsed is None:
            return ""
        values = parse_qs(parsed.query).get("other", [])
        if values and values[0].strip():
            return values[0].strip()
        for service in parse_qs(parsed.query).get("service", []):
            inner = _safe_urlparse(service)
            if inner is None:
                continue
            inner_values = parse_qs(inner.query).get("other", [])
            if inner_values and inner_values[0].strip():
                return inner_values[0].strip()
        return ""

    @staticmethod
    def _looks_like_edurp_other_url(url: str, other: str) -> bool:
        if not other:
            return False
        lowered = str(url or "").lower()
        return "edurp" in lowered or "outerlogin" in lowered

    def _open_edurp_candidate_url(self, client: httpx.Client, app_url: str) -> httpx.Response:
        parsed = _safe_urlparse(app_url)
        if parsed is None:
            raise AppError("disallowed_host", "URL 格式或埠號無效。")
        service_values = parse_qs(parsed.query).get("service", [])
        if (parsed.hostname or "").lower() == IDENTITY_HOST and service_values:
            service_url = service_values[0]
            self._ensure_allowed_host(service_url)
            return self._follow_urp_url(client, service_url)
        self._ensure_allowed_host(app_url)
        return self._follow_urp_url(client, app_url)

    @staticmethod
    def _is_allowed_edurp_candidate_url(url: str) -> bool:
        """Return True only when opening the candidate would target ALLOWED_AUTH_HOSTS."""
        candidate = str(url or "").strip()
        if not candidate:
            return False
        parsed = _safe_urlparse(candidate)
        if parsed is None:
            return False
        try:
            service_values = parse_qs(parsed.query).get("service", [])
            target = (
                service_values[0]
                if (parsed.hostname or "").lower() == IDENTITY_HOST and service_values
                else candidate
            )
            UrpBaseClient._ensure_allowed_host(target)
        except (AppError, ValueError):
            return False
        return True

    def _iter_edurp_campus_app_urls(self) -> list[str]:
        """Enumerate raw Application Center URLs when the TronClass client exposes them."""

        def _dict_items(value: Any) -> list[dict[str, Any]]:
            if not isinstance(value, list):
                return []
            return [item for item in value if isinstance(item, dict)]

        tc = self._get_tronclass()
        fetcher = getattr(tc, "_fetch_raw_permissions", None)
        if not callable(fetcher):
            return []
        try:
            data, _ = fetcher()
        except AppError as exc:
            if exc.code in {"needs_browser_sso", "network_error"}:
                raise
            return []
        except Exception:
            return []
        if isinstance(data, list):
            raw_groups = _dict_items(data)
        elif isinstance(data, dict):
            raw_groups: list[dict[str, Any]] = []
            for key in ("application_groups", "groups"):
                candidate = _dict_items(data.get(key))
                if candidate:
                    raw_groups = candidate
                    break
            if not raw_groups:
                for value in data.values():
                    candidate = _dict_items(value)
                    if candidate:
                        raw_groups = candidate
                        break
        else:
            raw_groups = []
        priority_keywords = (
            "畢業文件",
            "graduation",
            "教學評價",
            "教学评价",
            "teaching evaluation",
            "選課",
            "选课",
            "course selection",
            "edurp",
            "outerlogin",
            "選科",
            "應用中心",
            "system application",
        )
        scored: list[tuple[int, str]] = []
        seen: set[str] = set()
        for grp in raw_groups:
            raw_apps: list[dict[str, Any]] = []
            for key in ("applications", "apps"):
                candidate = _dict_items(grp.get(key))
                if candidate:
                    raw_apps = candidate
                    break
            for item in raw_apps:
                raw_url = ""
                for key in ("url", "href"):
                    candidate_url = item.get(key)
                    if isinstance(candidate_url, str) and candidate_url.strip():
                        raw_url = candidate_url.strip()
                        break
                if not raw_url or raw_url in seen:
                    continue
                if not self._is_allowed_edurp_candidate_url(raw_url):
                    continue
                labels = " ".join(
                    str(item.get(key) or "")
                    for key in ("traditional_name", "name", "english_name", "code")
                ).lower()
                hay = f"{labels} {raw_url.lower()}"
                score = 100
                for index, keyword in enumerate(priority_keywords):
                    if keyword in hay:
                        score = min(score, index)
                if score >= 100:
                    continue
                if "選科小表" in labels or "classselect" in raw_url.lower():
                    score = max(score, 50)
                seen.add(raw_url)
                scored.append((score, raw_url))
        scored.sort(key=lambda item: item[0])
        return [url for _, url in scored]

    def _bootstrap_edurp(self, client: httpx.Client) -> None:
        """Login to the Edurp.Web portal using a fresh token from any available Edurp Student Center tile."""
        resp: httpx.Response | None = None
        other = ""
        tried_urls: set[str] = set()
        for app_url in self._iter_edurp_campus_app_urls():
            if not app_url or app_url in tried_urls:
                continue
            tried_urls.add(app_url)
            if not self._is_allowed_edurp_candidate_url(app_url):
                continue
            try:
                candidate_resp = self._open_edurp_candidate_url(client, app_url)
            except AppError as exc:
                if exc.code in self._EDURP_CANDIDATE_ERROR_CODES:
                    continue
                raise
            for candidate_url in (str(candidate_resp.url), app_url):
                candidate_other = self._edurp_other_from_url(candidate_url)
                if self._looks_like_edurp_other_url(
                    candidate_url, candidate_other
                ) or self._looks_like_edurp_other_url(app_url, candidate_other):
                    resp = candidate_resp
                    other = candidate_other
                    break
            if other:
                break
        if not other:
            tc = self._get_tronclass()
            find_app_url = getattr(tc, "find_campus_app_url", None)
            keyword_groups = (
                self._EDURP_CANDIDATE_KEYWORD_GROUPS if callable(find_app_url) else ()
            )
            for keywords in keyword_groups:
                app_url = ""
                try:
                    app_url = find_app_url(keywords) or ""
                    if not app_url or app_url in tried_urls:
                        continue
                    tried_urls.add(app_url)
                    if not self._is_allowed_edurp_candidate_url(app_url):
                        continue
                    candidate_resp = self._open_edurp_candidate_url(client, app_url)
                except AppError as exc:
                    if exc.code in self._EDURP_CANDIDATE_ERROR_CODES:
                        continue
                    raise
                for candidate_url in (str(candidate_resp.url), app_url):
                    candidate_other = self._edurp_other_from_url(candidate_url)
                    if self._looks_like_edurp_other_url(
                        candidate_url, candidate_other
                    ):
                        resp = candidate_resp
                        other = candidate_other
                        break
                if other:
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
        self._ensure_urp_session_response(login_resp, context="URP Edurp 登入")
        if login_resp.status_code >= 400:
            raise AppError(
                "urp_edurp_login_failed",
                f"URP Edurp 登入失敗（HTTP {login_resp.status_code}）。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話後重試。",
            )
        try:
            login_payload = login_resp.json()
        except ValueError:
            login_payload = None
        if isinstance(login_payload, dict):
            ensure_json_not_error_envelope(login_payload, context="URP Edurp 登入")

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
        self._ensure_urp_session_response(resp, context="URP 子系統")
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
        if path_equals:
            wanted_path = path_equals.strip("/").lower()
            for item in apps:
                if not isinstance(item, dict):
                    continue
                path = str(item.get("path") or "").strip("/").lower()
                if path == wanted_path:
                    target = item
                    break
        if target is None and name_contains:
            for item in apps:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "")
                if name_contains in name:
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

    def _get_default_download_broker(self) -> Any:
        with self._default_download_broker_lock:
            existing = self._default_download_broker
            if existing is not None:
                return existing
            broker_cls = globals().get("DownloadLinkBroker")
            if broker_cls is None:
                from .download_links import DownloadLinkBroker as broker_cls
            from .http_client import TronClassHttpClient
            from .tronclass import TronClassClient

            http_cli = TronClassHttpClient(self.vault, transport=self._transport)
            broker = broker_cls(
                self.vault,
                http_client=http_cli,
                tronclass=self._tronclass or TronClassClient(http_cli),
                cache_dir=self.vault.paths.cache_dir,
                allow_local_server=True,
            )
            broker.media_transport = self._transport
            self._default_download_broker = broker
            close_fn = getattr(broker, "close", None)
            if callable(close_fn):
                self._default_download_broker_finalizer = weakref.finalize(self, close_fn)
            return broker

    def close(self) -> None:
        """Release the lazily-created fallback broker and its local HTTP server."""
        with self._default_download_broker_lock:
            broker = self._default_download_broker
            self._default_download_broker = None
            finalizer = getattr(self, "_default_download_broker_finalizer", None)
            if finalizer is not None:
                finalizer.detach()
                self._default_download_broker_finalizer = None
            if broker is not None:
                close_fn = getattr(broker, "close", None)
                if callable(close_fn):
                    close_fn()

    def get_graduation_documents(self) -> dict[str, Any]:
        """Read graduation-file download eligibility and available document types."""
        with self._session_client() as client:
            self._bootstrap_edurp(client)
            status_raw = self._edurp_get_json(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GraduationStatus",
            )
            status = parse_graduation_status(status_raw)
            docs_raw = self._edurp_get_json(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GetExportFilePara",
            )
            documents = parse_graduation_documents(docs_raw)
        for doc in documents:
            doc["downloadable"] = status["eligible"]
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **status,
            "count": len(documents),
            "documents": documents,
            "document_guide": document_guide(),
        }

    def get_graduation_document_download_link(
        self,
        document: str,
        *,
        download_broker: Any = None,
    ) -> dict[str, Any]:
        """Return a short-lived local one-time brokered download URL for an eligible graduation document."""
        owner = session_identity_digest(self.vault.load(), URP_HOST)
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

        if owner != session_identity_digest(self.vault.load(), URP_HOST):
            raise AppError("session_changed", "讀取文件期間登入已變更，未簽發下載連結。")
        ticket_info = broker.issue_external_url(
            external_url=upstream_url,
            filename=f"{target['document_id']}.pdf",
            allowed_hosts={URP_HOST},
            use_auth_cookies=True,
            resource_key=f"graduation_document:{target['document_id']}",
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
            registration = parse_student_registration_html(register_resp.text)
            transcript_resp = self._follow_urp_url(
                client,
                f"{STUDENT_DATA_BASE_URL}/StudentTranscript",
            )
            transcript = parse_student_transcript_html(transcript_resp.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "registration": registration,
            "transcript": transcript,
            "document_guide": document_guide(),
        }

    def get_thesis_plan(self) -> dict[str, Any]:
        """Read the student's thesis plan list from URP."""
        with self._session_client() as client:
            resp = self._open_campus_app(client, ("論文計劃", "Thesis Plan"))
            parsed = parse_thesis_plan_html(resp.text)
            if parsed["has_plan"] and not (parsed["tables"] or parsed["links"]):
                self._mark_inconclusive(resp)
                parsed["message"] = "未取得可核對的論文計劃欄位，請在 URP 確認。"
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
            "milestones": thesis_milestones(parsed),
        }

    def _open_thesis_base(self, client: httpx.Client) -> tuple[str, httpx.Response]:
        resp = self._open_campus_app(client, ("論文庫", "Thesis Base"))
        parsed_url = _safe_urlparse(str(resp.url))
        x2z = (
            parse_qs(parsed_url.query).get("x2z", [""])[0]
            if parsed_url is not None
            else ""
        )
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
            if not parsed["categories"]:
                self._mark_inconclusive(easy)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    @staticmethod
    def _match_thesis_category(
        categories: list[dict[str, Any]],
        wanted: str,
        preferred_type: str,
    ) -> dict[str, Any] | None:
        def _normalize(value: Any) -> str:
            return " ".join(str(value or "").split()).casefold()

        wanted_fold = _normalize(wanted)
        if not wanted_fold:
            return None
        preferred_fold = _normalize(preferred_type)
        normalized: list[tuple[dict[str, Any], str, str]] = []
        for category in categories:
            if not isinstance(category, dict):
                continue
            label = " ".join(str(category.get("label") or "").split())
            search_id = str(category.get("search_id") or "").strip()
            search_key = str(category.get("search_key") or "").strip()
            if not label or not search_id or not search_key:
                continue
            search_type = _normalize(category.get("search_type"))
            normalized.append((category, label.casefold(), search_type))
        if not normalized:
            return None
        preferred = [
            item for item in normalized if preferred_fold and item[2] == preferred_fold
        ]
        for pool in (preferred, normalized):
            if not pool:
                continue
            matches = [category for category, label, _ in pool if label == wanted_fold]
            if not matches:
                matches = [category for category, label, _ in pool if wanted_fold in label]
            if not matches:
                matches = [category for category, label, _ in pool if label in wanted_fold]
            if matches:
                return matches[0]
        return None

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
        from .search_text import search_key
        from .thesis_search import refine_theses, validate_options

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
                self._ensure_urp_session_response(resp, context="URP 論文庫查詢")
                if resp.status_code >= 400:
                    raise AppError("urp_fetch_failed", f"論文庫查詢失敗（HTTP {resp.status_code}）。")
                filter_echo: dict[str, Any] = {"query": term}
            else:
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

            try:
                parsed = parse_thesis_search_result_html(resp.text)
            except AppError as exc:
                if exc.code == "thesis_search_failed" and term:
                    raise AppError(
                        exc.code,
                        exc.message,
                        hint="請從 list_thesis_categories 選擇 faculty 或 subject，另用 local_keyword 篩選該分類。",
                        details={"scope": "urp_keyword_search", "results_available": False},
                    ) from exc
                raise
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **filter_echo,
            **refine_theses(
                parsed["results"],
                local_keyword=local_keyword,
                year=year,
                citation_format=citation_format,
                limit=safe_limit,
                offset=safe_offset,
                category_count=filter_echo.get("matched_category", {}).get("count"),
            ),
        }

    def get_thesis_detail(self, thesis_id: int, *, citation_format: str = "none") -> dict[str, Any]:
        """Read a thesis detail record from the CityU thesis base."""
        from .thesis_search import citations, validate_options

        validate_options(citation_format=citation_format)
        if thesis_id <= 0:
            raise AppError("invalid_id", "論文編號必須為正整數。")
        with self._session_client() as client:
            x2z, _ = self._open_thesis_base(client)
            resp = self._follow_urp_url(
                client,
                f"{THESIS_BASE_URL}/TopicDetail/{thesis_id}?{urlencode({'x2z': x2z})}",
            )
            parsed = parse_thesis_detail_html(resp.text)
        payload = {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "thesis_id": thesis_id,
            **parsed,
        }
        if citation_format != "none":
            payload["citations"] = citations(
                [payload], citation_format=citation_format, year_field="publication_year"
            )
        return payload

    def get_teaching_evaluations(self) -> dict[str, Any]:
        """Read current questionnaires and any visible plan-status history."""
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
            )
            self._ensure_urp_session_response(verify, context="URP 教學評價驗證")
            if verify.status_code >= 400:
                raise AppError(
                    "urp_evaluation_auth_failed",
                    f"教學評價系統驗證失敗（HTTP {verify.status_code}）。",
                )
            try:
                verify_payload = verify.json()
            except ValueError as exc:
                raise AppError("invalid_json", "教學評價驗證回應格式異常。") from exc
            raw_access_token = (
                verify_payload.get("access_token")
                if isinstance(verify_payload, dict)
                else None
            )
            if (
                not isinstance(raw_access_token, str)
                or not raw_access_token.strip()
                or not raw_access_token.isascii()
                or any(
                    ord(char) < 0x20 or ord(char) == 0x7F
                    for char in raw_access_token
                )
            ):
                raise AppError("urp_evaluation_auth_failed", "教學評價系統未回傳有效登入憑證。")
            access_token = raw_access_token.strip()
            bearer = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
            me = self._edurp_get_json(
                client,
                f"{SURVEY_MANAGEMENT_API_URL}/users/me",
                headers=bearer,
            )
            user_id = me.get("id") if isinstance(me, dict) else None
            if not user_id:
                raise AppError("unexpected_upstream_schema", "教學評價系統缺少使用者識別。")
            semester_type_available = False
            seme_type_resp = self._request_get(
                client,
                f"{SURVEY_MANAGEMENT_API_URL}/seme/type/me",
                headers=bearer,
                record_403=False,
            )
            seme_type = ""
            if seme_type_resp.status_code != 403:
                self._ensure_urp_session_response(seme_type_resp, context="URP 教學評價學期")
                if seme_type_resp.status_code == 200:
                    try:
                        seme_raw = seme_type_resp.json()
                    except ValueError:
                        seme_raw = None
                    if isinstance(seme_raw, str):
                        candidate = seme_raw.strip()
                        if candidate:
                            seme_type = candidate
                            semester_type_available = True
                    elif isinstance(seme_raw, int) and not isinstance(seme_raw, bool):
                        seme_type = str(seme_raw)
                        semester_type_available = True
            pending_resp = self._request_get(
                client,
                f"{SURVEY_SERVICE_API_URL}/plans/me/canWrite",
                params={"userId": user_id, "planStatus": "InProgress"},
                headers=bearer,
            )
            self._ensure_urp_session_response(pending_resp, context="URP 教學評價問卷")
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

            history_issue = ""
            all_plans: list[dict[str, Any]] = []
            try:
                history_resp = self._request_get(
                    client,
                    f"{SURVEY_SERVICE_API_URL}/plans/me",
                    params={"userId": user_id},
                    headers=bearer,
                    record_403=False,
                )
                if history_resp.status_code != 403:
                    self._ensure_urp_session_response(history_resp, context="URP 教學評價歷史")
                if history_resp.status_code == 200:
                    all_plans = parse_survey_plans(history_resp.json())
                else:
                    history_issue = f"http_{history_resp.status_code}"
            except ValueError:
                history_issue = "invalid_json"
            except AppError as exc:
                # A login rejection invalidates the query. A broken optional
                # history endpoint must not hide a valid set of pending plans.
                if exc.code in {"needs_browser_sso", "not_authenticated", "session_changed"}:
                    raise
                history_issue = exc.code

        def plan_key(plan: dict[str, Any]) -> str:
            value = plan.get("plan_id")
            return str(value).strip() if type(value) in (int, str) else ""

        pending_ids = {key for plan in pending if (key := plan_key(plan))}
        completed = []
        expired_without_completion = []
        for plan in all_plans:
            if plan_key(plan) in pending_ids:
                continue
            state = str(plan.get("status") or "").strip().casefold()
            if state in {"completed", "finished", "done", "submitted"}:
                completed.append(plan)
            elif state in {"expired", "closed", "ended"} or plan.get("is_expired") is True:
                expired_without_completion.append(plan)
        history_available = not history_issue
        pending_message = (
            f"目前可填清單有 {len(pending)} 份教學評價問卷。" if pending else "目前可填問卷清單為空。"
        )
        history_message = (
            "只統計可見的計劃狀態，截止不能證明已完成。"
            if history_available
            else "歷史不可讀，過往完成情況未知。"
        )
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "semester_type": seme_type,
            "semester_type_available": semester_type_available,
            "pending_count": len(pending),
            "pending": pending,
            "history_available": history_available,
            "available": semester_type_available and history_available,
            "completed_count": len(completed),
            "completed": completed,
            "history_issue": history_issue or None,
            "expired_without_completion_evidence": expired_without_completion if history_available else None,
            "completion_evidence": "visible_plan_status" if history_available else "unknown",
            "all_completed": None,
            "message": pending_message + history_message,
        }
