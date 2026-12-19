"""Personal CityU Library (Primo VE) account loans, requests, fines, and renewal."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from .config import (
    DEFAULT_USER_AGENT,
    PRIMO_HOST,
    PRIMO_VID,
    build_ssl_context,
)
from .errors import AppError
from .http_client import (
    build_valid_cookies,
    collect_jar_keys,
    ensure_allowed_url,
    get_shared_circuit_breaker,
    get_shared_rate_limiter,
    persist_cookie_jar_updates,
    request_get_with_retry,
    request_post_with_retry,
)
from .privacy import is_sensitive_key, normalize_key_name, scrub_sensitive_fields
from .vault import SessionVault

PRIMO_INST = "853CUM_INST"
PRIMO_LANG = "zh_TW"
PRIMO_ACCOUNT_BASE = f"https://{PRIMO_HOST}/primaws/rest/priv/myaccount"
PRIMO_ALLOWED_HOSTS = frozenset({PRIMO_HOST})
PRIMO_DROP_KEYS = frozenset(
    {
        "patronId",
        "patron_id",
        "patronName",
        "patron_name",
        "userId",
        "user_id",
        "requesterId",
        "requester_id",
        "email",
        "phone",
        "address",
    }
)
_RAW_PRIMO_SAFE_KEYS = (
    "status",
    "ok",
    "data",
    "loan",
    "loans",
    "request",
    "requests",
    "fine",
    "fines",
    "blockMessage",
    "blocksMessages",
    "blocks",
    "messages",
    "timezone",
    "historicLoans",
    "showMore",
    "hasAlerts",
    "fineSum",
    "fineType",
    "fineDate",
    "fineId",
    "fineComment",
    "currency",
    "amount",
    "sum",
    "message",
    "description",
    "type",
    "code",
    "title",
    "titleShort",
    "author",
    "year",
    "publicationDate",
    "dueDate",
    "dueTime",
    "loanDate",
    "returnDate",
    "location",
    "library",
    "libraryName",
    "mainLocation",
    "subLocation",
    "callNumber",
    "renew",
    "renewed",
    "renewStatus",
    "renewMessage",
    "canRenew",
    "id",
    "loanId",
    "requestId",
    "requestType",
    "requestDate",
    "expiryDate",
    "pickupLocation",
    "placeInQueue",
    "queuePosition",
    "canCancel",
    "holdStatus",
    "mmsId",
    "recordId",
    "count",
    "total",
    "counters",
    "overdues",
    "overdue",
    "item",
    "items",
    "details",
    "itemCategory",
)
PRIMO_SAFE_KEYS = frozenset(normalize_key_name(key) for key in _RAW_PRIMO_SAFE_KEYS)
PRIMO_SAFE_COLLAPSED = frozenset(key.replace("_", "") for key in PRIMO_SAFE_KEYS)
PRIMO_DROP_NORMALIZED = frozenset(normalize_key_name(key) for key in PRIMO_DROP_KEYS)


def _sanitize_record(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return "<truncated>"
    if isinstance(value, list):
        return [_sanitize_record(item, depth=depth + 1) for item in value[:200]]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            normalized = normalize_key_name(key_str)
            if normalized in PRIMO_DROP_NORMALIZED or is_sensitive_key(key_str):
                continue
            if normalized not in PRIMO_SAFE_KEYS and normalized.replace("_", "") not in PRIMO_SAFE_COLLAPSED:
                continue
            cleaned[key_str] = _sanitize_record(item, depth=depth + 1)
        return scrub_sensitive_fields(cleaned)
    if isinstance(value, str):
        return scrub_sensitive_fields(value)
    return value


def _primo_truthy(value: Any) -> bool:
    """Parse Primo's mixed bool/string flags without treating ``"N"`` or ``"false"`` as true."""
    if value is None:
        return False
    return value is True or str(value).strip().lower() in {"y", "yes", "true", "1"}


def _lookup_ci(mapping: dict[str, Any], key: str) -> tuple[bool, Any]:
    """Look up a key ignoring case and underscore/camelCase spelling differences."""
    target = normalize_key_name(key).replace("_", "")
    for candidate, value in mapping.items():
        if normalize_key_name(str(candidate)).replace("_", "") == target:
            return True, value
    return False, None


def _pick_first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        found, val = _lookup_ci(mapping, key)
        if found and val not in (None, ""):
            return val
    return None


def _has_alerts_in(value: Any, *, depth: int = 0) -> bool:
    """Find a truthy hasAlerts flag at any shallow response layer."""
    if depth > 3:
        return False
    if isinstance(value, list):
        return any(_has_alerts_in(item, depth=depth + 1) for item in value)
    if not isinstance(value, dict):
        return False
    found, raw = _lookup_ci(value, "hasAlerts")
    if found and _primo_truthy(raw):
        return True
    return any(
        _has_alerts_in(item, depth=depth + 1)
        for item in value.values()
        if isinstance(item, (dict, list))
    )


def _extract_items(data: Any, candidate_keys: tuple[str, ...], *, depth: int = 0) -> list[Any]:
    if isinstance(data, list):
        return data
    if not isinstance(data, dict) or depth > 3:
        return []
    for key in candidate_keys:
        found, value = _lookup_ci(data, key)
        if not found:
            continue
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            nested = _extract_items(value, candidate_keys, depth=depth + 1)
            if nested:
                return nested
    return []


def _format_loan(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    sanitized = _sanitize_record(item)
    if not isinstance(sanitized, dict):
        return {}
    loan_id = _pick_first(sanitized, "id", "loanId", "loan_id", "loanid")
    title = _pick_first(sanitized, "title", "titleShort", "title_short", "titleshort")
    due_date = _pick_first(sanitized, "dueDate", "due_date", "duedate")
    loan_date = _pick_first(sanitized, "loanDate", "loan_date", "loandate")
    location = _pick_first(
        sanitized,
        "location",
        "library",
        "libraryName",
        "library_name",
        "mainLocation",
        "main_location",
        "subLocation",
        "sub_location",
        "sublocation",
    )
    call_number = _pick_first(sanitized, "callNumber", "call_number", "callnumber")
    can_renew = any(
        _primo_truthy(value)
        for value in (
            _pick_first(sanitized, "canRenew", "can_renew", "canrenew"),
            _pick_first(sanitized, "renew"),
        )
        if value is not None
    )
    output: dict[str, Any] = {
        "loan_id": str(loan_id) if loan_id is not None else "",
        "title": str(title or ""),
        "author": str(sanitized.get("author") or ""),
        "due_date": str(due_date or ""),
        "loan_date": str(loan_date or ""),
        "status": str(sanitized.get("status") or ""),
        "location": str(location or ""),
        "call_number": str(call_number or ""),
        "can_renew": can_renew,
        "renewed": sanitized.get("renewed"),
        "details": sanitized,
    }
    return output


def _format_request(item: Any) -> Any:
    sanitized = _sanitize_record(item)
    if not isinstance(sanitized, dict):
        return sanitized
    req_id = _pick_first(sanitized, "requestId", "request_id", "id")
    formatted: dict[str, Any] = {
        **sanitized,
        "id": str(req_id) if req_id is not None else "",
        "request_id": str(req_id) if req_id is not None else "",
        "title": str(_pick_first(sanitized, "title", "titleShort", "title_short") or ""),
        "status": str(_pick_first(sanitized, "status", "holdStatus", "hold_status") or ""),
        "pickup_location": str(
            _pick_first(sanitized, "pickupLocation", "pickup_location", "location", "library") or ""
        ),
        "request_date": str(_pick_first(sanitized, "requestDate", "request_date") or ""),
        "expiry_date": str(_pick_first(sanitized, "expiryDate", "expiry_date") or ""),
        "place_in_queue": _pick_first(sanitized, "placeInQueue", "place_in_queue", "queuePosition"),
    }
    return formatted


def _format_fine(item: Any) -> Any:
    sanitized = _sanitize_record(item)
    if not isinstance(sanitized, dict):
        return sanitized
    fine_id = _pick_first(sanitized, "fineId", "fine_id", "id")
    raw_amount = _pick_first(sanitized, "fineSum", "fine_sum", "finesum", "amount", "sum")
    formatted: dict[str, Any] = {
        **sanitized,
        "fine_id": str(fine_id) if fine_id is not None else "",
        "title": str(_pick_first(sanitized, "title", "titleShort", "title_short") or ""),
        "fine_type": str(_pick_first(sanitized, "fineType", "fine_type", "type") or ""),
        "fine_date": str(_pick_first(sanitized, "fineDate", "fine_date") or ""),
        "amount": raw_amount,
    }
    return formatted


class LibraryAccountClient:
    """Read/renew client for the authenticated Primo VE personal account."""

    def __init__(
        self,
        vault: SessionVault | None = None,
        *,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.vault = vault or SessionVault()
        self.timeout = timeout
        self._transport = transport
        self.rate_limiter = get_shared_rate_limiter(PRIMO_HOST, rpm=30)
        self.circuit_breaker = get_shared_circuit_breaker(PRIMO_HOST)

    def _build_client(self) -> httpx.Client:
        return self._build_client_for_record(self.vault.load())

    def _build_client_for_record(self, record: Any) -> httpx.Client:
        jar = (
            build_valid_cookies(record, allowed_hosts={PRIMO_HOST})
            if record is not None
            else httpx.Cookies()
        )
        if not jar.jar:
            raise AppError(
                "library_not_authenticated",
                "尚未登入圖書館個人帳戶（Primo VE），或會話已過期。",
                hint=(
                    "請在本機終端執行 `cityu-tronclass-mcp login-library`，"
                    "在開啟的瀏覽器視窗輸入學校帳號密碼完成圖書館登入。"
                ),
            )
        kwargs: dict[str, Any] = {
            "cookies": jar,
            "headers": {"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
            "timeout": self.timeout,
            "follow_redirects": False,
            "verify": build_ssl_context(),
            "trust_env": False,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        retry: bool = True,
    ) -> tuple[Any, str]:
        url = f"{PRIMO_ACCOUNT_BASE}/{path.lstrip('/')}"
        ensure_allowed_url(url, allowed_hosts=PRIMO_ALLOWED_HOSTS, error_code="disallowed_library_host")
        merged_params = {"vid": PRIMO_VID, "lang": PRIMO_LANG}
        if params:
            merged_params.update({k: v for k, v in params.items() if v is not None})
        record = self.vault.load()
        with self._build_client_for_record(record) as client:
            sent_keys = collect_jar_keys(client.cookies)
            try:
                if method == "GET":
                    resp = request_get_with_retry(
                        client,
                        url,
                        params=merged_params,
                        rate_limiter=self.rate_limiter,
                        circuit_breaker=self.circuit_breaker,
                    )
                else:
                    resp = request_post_with_retry(
                        client,
                        url,
                        params=merged_params,
                        json_body=json_body if json_body is not None else {},
                        headers={"Accept": "application/json", "Content-Type": "application/json"},
                        rate_limiter=self.rate_limiter,
                        circuit_breaker=self.circuit_breaker,
                        max_retries=2 if retry else 0,
                    )
            except httpx.HTTPError as exc:
                if method == "POST" and not isinstance(exc, httpx.ConnectError):
                    raise AppError(
                        "library_renew_result_unknown",
                        "提交續借時連線中斷，無法確認圖書館是否已處理。",
                        hint="請先重新查詢目前借閱清單確認，勿立即重複續借。",
                    ) from exc
                raise AppError("network_error", f"連線至圖書館系統失敗：{type(exc).__name__}") from exc
            finally:
                if record is not None:
                    persist_cookie_jar_updates(
                        self.vault,
                        record,
                        client.cookies.jar,
                        sent_keys=sent_keys,
                    )

        if 300 <= resp.status_code < 400:
            location = str(resp.headers.get("location") or "")
            loc_host = (urlparse(location).hostname or "").lower()
            raise AppError(
                "library_login_required",
                "圖書館個人帳戶會話已過期，需要重新登入。",
                hint=(
                    "請執行 `cityu-tronclass-mcp login-library` 重新登入 Primo VE；"
                    f"重導向網域：{loc_host or '未提供'}"
                ),
            )
        if resp.status_code in (401, 403):
            raise AppError(
                "library_login_required",
                "圖書館個人帳戶會話已失效或權限不足。",
                hint="請執行 `cityu-tronclass-mcp login-library` 重新登入 Primo VE。",
            )
        if resp.status_code >= 400:
            raise AppError(
                "library_fetch_failed",
                f"圖書館系統回傳 HTTP {resp.status_code}。",
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise AppError("invalid_json", "圖書館系統回傳非 JSON 資料。") from exc
        if isinstance(payload, dict) and str(payload.get("status") or "").lower() == "failed":
            reply_code = str(payload.get("reply-code") or "")
            reply_text = str(payload.get("reply-text") or "")
            if reply_code in {"0002", "0003", "0004"} or "patron" in reply_text.lower():
                raise AppError(
                    "library_login_required",
                    "圖書館個人帳戶尚未登入或登入已失效。",
                    hint="請執行 `cityu-tronclass-mcp login-library` 重新登入 Primo VE。",
                )
            raise AppError(
                "library_request_failed",
                reply_text or "圖書館系統拒絕了本次操作。",
            )
        return payload, resp.url.path

    def get_loans(self, *, loan_type: str = "active", bulk: int = 50, offset: int = 1) -> dict[str, Any]:
        """Read current or historic Primo VE loans."""
        normalized = (loan_type or "active").strip().lower()
        if normalized not in {"active", "history"}:
            raise AppError("invalid_loan_type", "loan_type 僅支援 `active` 或 `history`。")
        safe_bulk = max(1, min(bulk, 100))
        safe_offset = max(1, offset)
        payload, path = self._request(
            "loans",
            params={
                "inst": PRIMO_INST,
                "type": normalized,
                "bulk": safe_bulk,
                "offset": safe_offset,
            },
        )
        data = payload.get("data") if isinstance(payload, dict) else {}
        loans_node = data.get("loans") if isinstance(data, dict) else {}
        items_raw = _extract_items(loans_node, ("loan", "loans"))
        loans = [loan for loan in (_format_loan(item) for item in items_raw) if loan]
        found_showmore, showmore = (
            _lookup_ci(loans_node, "showMore") if isinstance(loans_node, dict) else (False, None)
        )
        if isinstance(showmore, list):
            has_more = bool(showmore) and _primo_truthy(showmore[0])
        else:
            has_more = found_showmore and _primo_truthy(showmore)
        found_historic, historic_value = (
            _lookup_ci(loans_node, "historicLoans")
            if isinstance(loans_node, dict)
            else (False, None)
        )
        historic_loans_available = found_historic and _primo_truthy(historic_value)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "loan_type": normalized,
            "count": len(loans),
            "has_more": has_more,
            "timezone": scrub_sensitive_fields(
                _pick_first(loans_node, "timezone") if isinstance(loans_node, dict) else ""
            ),
            "historic_loans_available": historic_loans_available,
            "has_alerts": _has_alerts_in(payload),
            "loans": loans,
            "source_path": path,
        }

    def _get_collection(
        self,
        endpoint: str,
        *,
        candidate_keys: tuple[str, ...],
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload, path = self._request(endpoint, params=params)
        data = payload.get("data") if isinstance(payload, dict) else payload
        items = _extract_items(data, candidate_keys)
        sanitized_items = [_sanitize_record(item) for item in items]
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "count": len(sanitized_items),
            "items": sanitized_items,
            "details": _sanitize_record(data),
            "has_alerts": _has_alerts_in(payload),
            "source_path": path,
        }

    def get_requests(self) -> dict[str, Any]:
        """Read active library requests."""
        result = self._get_collection(
            "requests",
            candidate_keys=("request", "requests"),
        )
        result["items"] = [_format_request(item) for item in (result.get("items") or [])]
        return result

    def get_fines(self) -> dict[str, Any]:
        """Read library fines."""
        result = self._get_collection("fines", candidate_keys=("fine", "fines"))
        fines = [_format_fine(item) for item in (result.get("items") or [])]
        result["items"] = fines
        balance = 0.0
        for item in fines:
            if not isinstance(item, dict):
                continue
            for key in ("fineSum", "fine_sum", "finesum", "amount", "sum"):
                raw = item.get(key)
                if raw is not None:
                    with contextlib.suppress(ValueError):
                        balance += float(str(raw).replace(",", ""))
                    break
        result["total_fines"] = round(balance, 2)
        return result

    def get_blocks(self) -> dict[str, Any]:
        """Read library account blocks/messages."""
        return self._get_collection(
            "blocks_messages",
            candidate_keys=("blockmessage", "blocksmessages", "blocks", "messages"),
        )

    def get_counters(self) -> dict[str, Any]:
        """Read library account counters (loans/requests/fines counts)."""
        payload, path = self._request("counters")
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "counters": _sanitize_record(payload.get("data") if isinstance(payload, dict) else payload),
            "source_path": path,
        }

    def get_account(self, *, section: str = "summary", loan_type: str = "active") -> dict[str, Any]:
        """Return an account summary or a specific section (`loans`, `requests`, `fines`, `blocks`)."""
        normalized = (section or "summary").strip().lower()
        allowed = {"summary", "loans", "requests", "fines", "blocks", "all"}
        if normalized not in allowed:
            raise AppError(
                "invalid_section",
                f"不支援的圖書館帳戶區段：{section}",
                hint="請使用 summary、loans、requests、fines、blocks 或 all。",
            )
        output: dict[str, Any] = {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "section": normalized,
        }
        if normalized == "loans":
            output["loans"] = self.get_loans(loan_type=loan_type)
            return output
        if normalized == "requests":
            output["requests"] = self.get_requests()
            return output
        if normalized == "fines":
            output["fines"] = self.get_fines()
            return output
        if normalized == "blocks":
            output["blocks"] = self.get_blocks()
            return output

        output["counters"] = self.get_counters()
        if normalized in {"summary", "all"}:
            output["loans"] = self.get_loans(loan_type=loan_type)
        if normalized == "all":
            output["requests"] = self.get_requests()
            output["fines"] = self.get_fines()
            output["blocks"] = self.get_blocks()
        return output

    def renew_loans(
        self,
        *,
        loan_id: str = "",
        renew_all: bool = False,
        submit: bool = True,
    ) -> dict[str, Any]:
        """Renew one loan or all renewable loans (explicit user request; no automatic retry)."""
        cleaned_id = str(loan_id or "").strip()
        if renew_all and cleaned_id:
            raise AppError("invalid_input", "請勿同時提供 loan_id 與 renew_all。")
        if not renew_all and not cleaned_id:
            raise AppError(
                "invalid_input",
                "請提供要續借的 loan_id，或設定 renew_all=true 續借全部可續借項目。",
            )
        if not submit:
            active = self.get_loans(loan_type="active", bulk=100)
            loans = active.get("loans") or []
            if renew_all:
                targets = [loan for loan in loans if loan.get("can_renew")]
                if not targets:
                    raise AppError("no_renewable_loans", "目前沒有可續借的館藏。")
                action = "renew_all"
            else:
                target = next((loan for loan in loans if loan.get("loan_id") == cleaned_id), None)
                if target is None:
                    raise AppError("loan_not_found", f"找不到借閱項目：{cleaned_id}")
                if not target.get("can_renew"):
                    raise AppError("loan_not_renewable", "此借閱項目目前不可續借。")
                targets = [target]
                action = "renew_one"
            return {
                "ok": True,
                "status": "preview",
                "action": action,
                "loan_id": cleaned_id,
                "fetched_at": datetime.now(UTC).isoformat(),
                "loans": targets,
                "submitted": False,
                "message": "已核對目前借閱狀態，尚未提交續借；請向使用者確認後再提供確認令牌提交。",
            }
        if renew_all:
            payload, path = self._request(
                "renew_all_loans",
                method="POST",
                json_body={"lang": PRIMO_LANG},
                retry=False,
            )
            action = "renew_all"
        else:
            payload, path = self._request(
                "renew_loans",
                method="POST",
                json_body={"id": cleaned_id, "lang": PRIMO_LANG},
                retry=False,
            )
            action = "renew_one"
        data = payload.get("data") if isinstance(payload, dict) else {}
        loans_node = data.get("loans") if isinstance(data, dict) else {}
        items_raw = _extract_items(loans_node, ("loan", "loans"))
        renewed_items = [loan for loan in (_format_loan(item) for item in items_raw) if loan]
        renewed_ok = [
            loan
            for loan in renewed_items
            if str(loan.get("renewed") or "").strip().upper() in {"Y", "TRUE", "1"}
        ]
        not_renewed_count = len(renewed_items) - len(renewed_ok)
        return {
            "ok": True,
            "action": action,
            "loan_id": cleaned_id,
            "fetched_at": datetime.now(UTC).isoformat(),
            "renewed_count": len(renewed_ok),
            "not_renewed_count": not_renewed_count,
            "all_renewed": not_renewed_count == 0 and bool(renewed_items),
            "loans": renewed_items,
            "details": _sanitize_record(data),
            "source_path": path,
            "message": (
                "已提交全部續借請求；"
                + (
                    "全部項目續借成功。"
                    if not not_renewed_count and renewed_items
                    else f"其中 {len(renewed_ok)} 項續借成功、{not_renewed_count} 項未成功。"
                )
                if renew_all
                else (
                    "續借成功。"
                    if renewed_ok
                    else "已提交續借請求，但圖書館未核准續借；請查看 renewed 欄位。"
                )
            ),
        }
