"""URP Edurp portal, student status, thesis index and graduation status."""

from __future__ import annotations

import weakref
from datetime import UTC, datetime
from typing import Any
from urllib.parse import ParseResult, parse_qs, urlencode, urlparse

import httpx

from .academic_progress import document_guide, thesis_milestones
from .config import IDENTITY_HOST, URP_HOST
from .errors import AppError
from .urp_academic import (
    EDURP_APP_CENTER_URL,
    EDURP_APP_URL_TEMPLATE,
    EDURP_BASE_URL,
    EDURP_LOGIN_URL,
    STUDENT_DATA_BASE_URL,
    THESIS_BASE_URL,
    ensure_json_not_error_envelope,
    parse_graduation_documents,
    parse_graduation_status,
    parse_student_registration_html,
    parse_student_transcript_html,
    parse_thesis_categories_html,
    parse_thesis_detail_html,
    parse_thesis_plan_html,
)
from .urp_base import UrpBaseClient
from .vault import session_identity_digest


def _safe_urlparse(url: Any) -> ParseResult | None:
    try:
        return urlparse(str(url or ""))
    except ValueError:
        return None


class UrpEdurpMixin(UrpBaseClient):
    """Student status, thesis plan/index and graduation status."""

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

    @staticmethod
    def _edurp_login_page(url: str) -> bool:
        # Campus tiles can share the generic login handoff. The tile title
        # never authorizes navigation to a survey, file, or other application.
        parsed = _safe_urlparse(url)
        return bool(
            parsed is not None
            and parsed.hostname == URP_HOST
            and not parsed.params
            and parsed.path.casefold().rstrip("/") in {
                "/edurp.web/outerloginforstudent", "/edurp.web", "/edurp.web/index.html",
            }
        )

    @classmethod
    def _edurp_candidate_target(cls, url: str) -> str:
        candidate = str(url or "").strip()
        parsed = _safe_urlparse(candidate)
        if parsed is None:
            return ""
        try:
            target = candidate
            if parsed.hostname == IDENTITY_HOST:
                UrpBaseClient._ensure_allowed_host(candidate)
                services = parse_qs(parsed.query, keep_blank_values=True).get("service", [])
                if len(services) != 1:
                    return ""
                target = services[0]
            UrpBaseClient._ensure_allowed_host(target)
            return target if cls._edurp_login_page(target) else ""
        except (AppError, ValueError):
            return ""

    @classmethod
    def _is_allowed_edurp_candidate_url(cls, url: str) -> bool:
        return bool(cls._edurp_candidate_target(url))

    def _open_edurp_candidate_url(self, client: httpx.Client, app_url: str) -> httpx.Response:
        target = self._edurp_candidate_target(app_url)
        if not target:
            raise AppError("disallowed_host", "此連結並非 Edurp 共用登入入口。")
        return self._follow_urp_url(client, target, allowed_target=self._edurp_login_page)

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
            max_retries=0,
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
        if resp.status_code != 200:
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

    def _graduation_owner(self) -> tuple[str, str]:
        record = self.vault.load()
        return session_identity_digest(record, URP_HOST), record.account_key if record else ""

    def _require_graduation_owner(self, owner: tuple[str, str]) -> None:
        if owner != self._graduation_owner():
            raise AppError("session_changed", "讀取文件期間登入已變更，請重新核對畢業文件。")

    def _graduation_listing(
        self, client: httpx.Client, owner: tuple[str, str], *, require_eligible: bool
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        self._require_graduation_owner(owner)
        self._bootstrap_edurp(client)
        self._require_graduation_owner(owner)
        status = parse_graduation_status(
            self._edurp_get_json(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GraduationStatus",
            )
        )
        self._require_graduation_owner(owner)
        if require_eligible and not status["eligible"]:
            raise AppError(
                "graduation_not_eligible",
                status["message"] or "目前不符合畢業文件下載資格。",
            )
        documents = parse_graduation_documents(
            self._edurp_get_json(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GetExportFilePara",
            )
        )
        return status, documents

    def get_graduation_documents(self) -> dict[str, Any]:
        """Read graduation-file download eligibility and available document types."""
        owner = self._graduation_owner()
        with self._session_client() as client:
            status, documents = self._graduation_listing(client, owner, require_eligible=False)
        self._require_graduation_owner(owner)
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
