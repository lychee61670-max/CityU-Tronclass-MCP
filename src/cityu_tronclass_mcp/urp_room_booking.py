"""URP seminar room availability queries and single-shot booking workflow client."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .config import TRONCLASS_HOST, URP_HOST
from .errors import AppError
from .http_client import is_login_redirect_url, is_logout_redirect_url
from .privacy import strip_hidden_html
from .urp_base import UrpBaseClient
from .urp_rooms import (
    BOOKING_ERROR_TEXT_KEYS,
    BOOKING_EXPLICIT_ERROR_KEYS,
    BOOKING_NEUTRAL_TEXT_STRINGS,
    WEEKDAY_LABELS,
    RoomBookingConfig,
    RoomCampus,
    align_intervals_to_booking_grid,
    build_room_availability,
    build_room_booking_payload,
    build_venue_string,
    current_bookable_cutoff,
    extract_booking_error_message,
    extract_booking_html_error_message,
    format_minutes,
    is_booking_neutral_text,
    normalize_booking_key,
    normalize_purpose,
    normalize_room_identifier,
    parse_booking_date,
    parse_room_booking_config,
    parse_room_workflow_form,
    parse_single_day_room_timetable,
    parse_time_to_minutes,
    parse_workflow_room_templates,
    resolve_room_campus,
    rooms_for_campus,
    subtract_intervals,
)
from .urp_timetable import extract_aspnet_form_state
from .urp_workflows import (
    WORKFLOW_LIST_URL,
    WORKFLOW_MY_URL,
    WORKFLOW_NEW_URL,
    has_visible_workflow_history_link,
    looks_like_workflow_list_page,
    parse_my_workflow_applications,
)
from .vault import session_identity_digest

ROOM_CONFIG_URL = f"https://{URP_HOST}/RoomManagement/Reports/Room/customizedroomrental"
ROOM_TIMETABLE_URL = f"https://{URP_HOST}/RoomManagement/WebPage/RoomListForForm.aspx?id=DiscussionRoom"
ROOM_AVAILABLE_URL = f"https://{URP_HOST}/RoomManagement/Reports/Room/GetAvailableRoom"
_BOOKING_LOCK = threading.Lock()


def _is_discussion_room_form(form_name: str) -> bool:
    lowered = form_name.lower()
    return (
        any(marker in form_name for marker in ("研討室", "研讨室", "討論室", "讨论室"))
        or "discussion room" in lowered
    )


def _form_campus_key(form_name: str) -> str:
    lowered = form_name.lower()
    if "氹仔" in form_name or "taipa" in lowered:
        return "taipa"
    if (
        "金龍" in form_name
        or "金龙" in form_name
        or "golden dragon" in lowered
    ):
        return "golden_dragon"
    return ""


def _has_higher_application_number(
    before: dict[str, str] | None,
    after: dict[str, str] | None,
) -> bool:
    """A higher visible number is only a reason to check for concurrent changes.

    The list has no binding between the submitted room/time and a row. Even a
    higher number on the same campus can belong to another, cancelled request.
    """
    if before is None or after is None:
        return False

    def order(value: str) -> tuple[int, str]:
        digits = str(value or "").strip().lstrip("0")
        return (len(digits), digits) if _is_ascii_digits(digits) else (0, "")

    previous = max(map(order, before.values()), default=(0, ""))
    return any(order(after[key]) > previous for key in after.keys() - before.keys())


def _unknown_booking_receipt(message: str, *, list_changed: bool = False) -> AppError:
    if list_changed:
        message += "本人列表出現較高申請編號，無法判定是否為本次預約。"
    return AppError(
        "booking_result_unknown",
        message,
        hint=(
            "切勿自動重試；請先呼叫 list_my_service_applications 或到 URP「我發起的申請」"
            "核對校區、房間、借用日期、起訖時間與申請狀態。"
        ),
    )


_BOOKING_TRUE_STRINGS = frozenset(
    {"true", "1", "yes", "y", "ok", "success", "submitted", "succeed", "succeeded"}
)
_BOOKING_FALSE_STRINGS = frozenset(
    {
        "false",
        "0",
        "no",
        "n",
        "error",
        "errors",
        "failed",
        "fail",
        "failure",
        "failures",
        "rejected",
        "reject",
        "denied",
        "ko",
        "nok",
        "ng",
        "err",
        "not ok",
        "notok",
        "not-ok",
        "not_ok",
        "canceled",
        "cancelled",
        "abort",
        "aborted",
        "unauthorized",
        "forbidden",
    }
)
_BOOKING_NONNUMERIC_TRUE_STRINGS = _BOOKING_TRUE_STRINGS - {"1"}
_BOOKING_NEUTRAL_TEXT_STRINGS = BOOKING_NEUTRAL_TEXT_STRINGS
_BOOKING_FLAG_KEYS = frozenset({"ok", "success", "issuccess", "result", "status"})
_BOOKING_CODE_KINDS = {
    "code": "code",
    "errcode": "error_code",
    "errorcode": "error_code",
    "statuscode": "status_code",
}


def _booking_flag(value: Any) -> bool | None:
    """Interpret an explicit JSON success/failure flag; unknown values stay unknown."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 0:
            return False
        if value == 1:
            return True
        return None
    if isinstance(value, str):
        lowered = _booking_normalize_text(value)
        if lowered in _BOOKING_TRUE_STRINGS:
            return True
        if lowered in _BOOKING_FALSE_STRINGS:
            return False
    return None


def _booking_normalize_text(value: str) -> str:
    return " ".join(value.strip().casefold().split())


def _booking_is_neutral_text(value: str) -> bool:
    """Return True for empty or neutral/success wording (case/space normalized)."""
    return is_booking_neutral_text(value)


def _is_ascii_digits(value: str) -> bool:
    return value.isascii() and value.isdigit()


def _is_numeric_text(value: str) -> bool:
    cleaned = value.strip()
    if not cleaned:
        return False
    if cleaned[0] in "+-":
        cleaned = cleaned[1:]
    if not cleaned:
        return False
    whole, dot, fractional = cleaned.partition(".")
    if dot:
        return _is_ascii_digits(whole) and _is_ascii_digits(fractional)
    return _is_ascii_digits(whole)


def _booking_is_numeric_scalar(value: Any) -> bool:
    """Return True for bare JSON numbers or numeric strings (booleans excluded)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    return isinstance(value, str) and _is_numeric_text(value)


def _booking_response_flag(key: str, value: Any) -> tuple[bool | None, bool]:
    """Interpret response flags and mark ambiguous numeric result/status values."""
    status_like = normalize_booking_key(key) in {"result", "status"}
    if value is None:
        return None, False
    if isinstance(value, bool):
        return value, False
    if isinstance(value, (int, float)):
        if status_like:
            return None, True
        if value == 0:
            return False, False
        if value == 1:
            return True, False
        return None, True
    if isinstance(value, str):
        cleaned = _booking_normalize_text(value)
        if not cleaned:
            return None, False
        if status_like:
            if _is_numeric_text(cleaned):
                return None, True
            if cleaned in _BOOKING_NONNUMERIC_TRUE_STRINGS:
                return True, False
            if cleaned in _BOOKING_FALSE_STRINGS:
                return False, False
            # Numeric and unrecognized non-empty status/result strings
            # (e.g. "1", "conflict") must force /workflow/my verification.
            return None, True
        if cleaned in _BOOKING_TRUE_STRINGS:
            return True, False
        if cleaned in _BOOKING_FALSE_STRINGS:
            return False, False
        # Any non-empty unknown value (including unknown numeric strings)
        # must not let another success field or code=200 skip /workflow/my.
        return None, True
    return None, True


def _booking_numeric_code(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        cleaned = value.strip()
        if not _is_numeric_text(cleaned) or "." in cleaned:
            return None
        try:
            return int(cleaned)
        except ValueError:
            return None
    return None


def _booking_code_result(kind: str, value: Any) -> tuple[bool | None, bool]:
    """Classify `code`/`errorCode`/`statusCode`.

    Returns ``(flag, ambiguous)`` where ``False`` is an explicit failure,
    ``True`` is a positive success signal, ``None`` is neutral, and
    ``ambiguous=True`` means positive flags elsewhere must not skip
    `/workflow/my` verification.
    """
    if value is None:
        return None, False
    if kind == "error_code":
        if isinstance(value, bool):
            return (False, False) if value else (None, False)
        numeric = _booking_numeric_code(value)
        if numeric is not None:
            return (None, False) if numeric == 0 else (False, False)
        if isinstance(value, str):
            if _booking_is_neutral_text(value):
                return None, False
            return False, False
        return (False, False) if value else (None, False)

    if kind == "status_code":
        if isinstance(value, bool):
            return None, True
        numeric = _booking_numeric_code(value)
        if numeric is not None:
            if 200 <= numeric < 300:
                return True, False
            if numeric < 0 or numeric >= 400:
                return False, False
            return None, True
        if isinstance(value, str):
            cleaned = value.strip().lower()
            if not cleaned:
                return None, False
            if cleaned in _BOOKING_NONNUMERIC_TRUE_STRINGS:
                return True, False
            if cleaned in _BOOKING_FALSE_STRINGS:
                return False, False
            return None, True
        return None, True

    # Generic `code`: common API conventions use 0/2xx for success and
    # >=400/negative values for errors. Other numeric or unknown string
    # values are not trusted as success without /workflow/my verification.
    if isinstance(value, bool):
        return (False, False) if value is False else (None, True)
    numeric = _booking_numeric_code(value)
    if numeric is not None:
        if numeric == 0 or 200 <= numeric < 300:
            return True, False
        if numeric < 0 or numeric >= 400:
            return False, False
        return None, True
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if not cleaned:
            return None, False
        if cleaned in _BOOKING_NONNUMERIC_TRUE_STRINGS:
            return True, False
        if cleaned in _BOOKING_FALSE_STRINGS:
            return False, False
        if _booking_is_neutral_text(value):
            return None, False
        return False, False
    return None, True


def _booking_error_field_present(value: Any) -> bool:
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return not _booking_is_neutral_text(value)
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return bool(value)


def _booking_error_field_has_real_error(value: Any) -> bool:
    """Return True only when an error container carries non-neutral error content."""
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return not _booking_is_neutral_text(value)
    if isinstance(value, (list, tuple, set)):
        return any(_booking_error_field_has_real_error(item) for item in value)
    if isinstance(value, dict):
        for key, item in value.items():
            normalized_key = normalize_booking_key(key)
            if normalized_key in _BOOKING_CODE_KINDS:
                result, ambiguous = _booking_code_result(
                    _BOOKING_CODE_KINDS[normalized_key],
                    item,
                )
                if result is False:
                    return True
                if not ambiguous or _booking_numeric_code(item) == 0:
                    continue
                return True
            if normalized_key in _BOOKING_FLAG_KEYS:
                flag, ambiguous = _booking_response_flag(normalized_key, item)
                if flag is False or ambiguous:
                    return True
                continue
            if _booking_error_field_has_real_error(item):
                return True
        return False
    return bool(value)


_NEGATIVE_RECEIPT_TEXT = re.compile(
    r"(?:^|已[經经]?被?(?:自[動动])?|申[請请]|[預预][約约]|[:：])\s*取消|"
    r"撤[銷销回]|退[件回]|[駁驳]回|拒[絕绝]|失[敗败]|[未不]通[過过]|"
    r"(?:未(?:能|成功)?|[無无]法)(?:成功|提交|送出|遞交|递交|建立|受理)|"
    r"\b(?:cancelled|canceled|rejected|denied|failed|failure|returned|withdrawn|"
    r"not\s+(?:yet\s+)?(?:submitted|accepted|successful)|unsuccessful)\b",
    re.IGNORECASE,
)
_NEGATIVE_RECEIPT_FLAGS = {
    "cancelled", "canceled", "failed", "rejected", "denied", "returned", "withdrawn",
}


def _booking_receipt_has_conflict(payload: dict[str, Any]) -> bool:
    """Veto positive envelopes with contrary business status, including nested results."""
    pending: list[tuple[str, Any]] = [("", payload)]
    while pending:
        field, value = pending.pop()
        if isinstance(value, str):
            # Inspect outcome text, not echoed form labels or cancellation policies.
            if (
                field in BOOKING_ERROR_TEXT_KEYS
                or field in {"data", "detail", "description", "reason", "text"}
                or field.endswith(("status", "state", "result", "message"))
            ) and _NEGATIVE_RECEIPT_TEXT.search(value.replace("_", " ")):
                return True
            continue
        if isinstance(value, list):
            pending.extend((field, item) for item in value)
            continue
        if not isinstance(value, dict):
            continue
        for raw_key, item in value.items():
            key = normalize_booking_key(raw_key)
            if key in BOOKING_EXPLICIT_ERROR_KEYS and _booking_error_field_has_real_error(item):
                return True
            if key in _BOOKING_FLAG_KEYS and _booking_response_flag(key, item)[0] is False:
                return True
            if key in {"submitted", "issubmitted"} and _booking_flag(item) is not True:
                return True
            if key in _BOOKING_CODE_KINDS and _booking_code_result(_BOOKING_CODE_KINDS[key], item)[0] is False:
                return True
            if key.removeprefix("is") in _NEGATIVE_RECEIPT_FLAGS and _booking_flag(item) is True:
                return True
            if isinstance(item, (dict, list, str)):
                pending.append((key, item))
    return False


def _unique_receipt_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Do not let a repeated JSON key silently replace a contrary status."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate field in booking receipt")
    return result


def _extract_booking_error_text(
    response_text: str,
    fields: list[dict[str, Any]] | None,
    *,
    redact_values: Any = (),
) -> str:
    """Extract a JSON error message, scanning every normalized error alias."""
    message = extract_booking_error_message(
        response_text,
        fields,
        redact_values=redact_values,
    )
    if message and not _booking_is_neutral_text(message):
        return message
    try:
        payload = json.loads(response_text)
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    for key, value in payload.items():
        if normalize_booking_key(key) not in BOOKING_ERROR_TEXT_KEYS:
            continue
        if not _booking_error_field_present(value):
            continue
        extracted = extract_booking_error_message(
            json.dumps({key: value}, ensure_ascii=False),
            fields,
            redact_values=redact_values,
        )
        if extracted and not _booking_is_neutral_text(extracted):
            return extracted
    return ""


def _is_room_login_redirect(url: str) -> bool:
    if is_login_redirect_url(url):
        return True
    try:
        parsed = urlparse(url)
        _ = parsed.port
        path = (parsed.path or "").lower()
    except ValueError:
        return False
    return "/login" in path or "/signin" in path


def _current_macau_now() -> datetime:
    """Use the public URP services clock entry so tests and callers share one knob."""
    from . import urp_services

    return urp_services.macau_now()


class UrpRoomBookingMixin(UrpBaseClient):
    """Seminar room availability and preview/booking submission methods."""

    def _fetch_room_config(self, client: httpx.Client, campus: RoomCampus) -> RoomBookingConfig:
        resp = self._follow_urp_url(client, f"{ROOM_CONFIG_URL}?category={campus.category}")
        return parse_room_booking_config(resp.text, campus)

    def _fetch_room_timetable(self, client: httpx.Client, day: date) -> list[dict[str, Any]]:
        page = self._follow_urp_url(client, ROOM_TIMETABLE_URL)
        if self._looks_like_login_response(page):
            raise AppError(
                "needs_browser_sso",
                "URP 會話已進入登入流程，無法讀取研討室時刻表。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
            )
        soup = BeautifulSoup(page.text, "html.parser")
        form_data = extract_aspnet_form_state(soup)
        form_data["ctl00$ContentPlaceHolder1$Date$txtDate"] = day.strftime("%d/%m/%Y")
        form_data["ctl00$ContentPlaceHolder1$ucBuildSelector$DDLBuliding"] = "SR"
        form_data["ctl00$ContentPlaceHolder1$btnSubmit"] = "查詢"
        page_url = str(page.url)
        try:
            resp = self._request_post(
                client,
                page_url,
                data=form_data,
                headers={
                    "Referer": page_url,
                    "Origin": f"https://{URP_HOST}",
                },
            )
        except httpx.HTTPError as exc:
            raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
        if 300 <= resp.status_code < 400:
            location = resp.headers.get("location", "")
            if not location:
                raise AppError("urp_fetch_failed", f"讀取研討室時刻表失敗（HTTP {resp.status_code}）。")
            try:
                next_url = urljoin(page_url, location)
            except ValueError as exc:
                raise AppError(
                    "urp_fetch_failed",
                    "讀取研討室時刻表失敗（重導向網址格式異常）。",
                ) from exc
            if _is_room_login_redirect(next_url):
                raise AppError(
                    "needs_browser_sso",
                    "URP 會話已進入登入流程，無法讀取研討室時刻表。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )
            resp = self._follow_urp_url(client, next_url)
        if resp.status_code in (401, 403):
            raise AppError(
                "needs_browser_sso",
                "URP 會話已進入登入流程，無法讀取研討室時刻表。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
            )
        if resp.status_code >= 400:
            raise AppError("urp_fetch_failed", f"讀取研討室時刻表失敗（HTTP {resp.status_code}）。")
        if self._looks_like_login_response(resp):
            raise AppError(
                "needs_browser_sso",
                "URP 會話已進入登入流程，無法讀取研討室時刻表。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
            )
        return parse_single_day_room_timetable(resp.text)

    @staticmethod
    def _application_snapshot(
        applications: list[dict[str, Any]],
        *,
        campus_key: str = "",
    ) -> dict[str, str] | None:
        """Capture list changes for diagnostics only, never for proof of submission."""
        snapshot: dict[str, str] = {}
        for item in applications:
            if not isinstance(item, dict):
                continue
            form_name = str(item.get("form_name") or "").strip()
            if not _is_discussion_room_form(form_name):
                continue
            detected_campus = _form_campus_key(form_name)
            if campus_key and detected_campus and detected_campus != campus_key:
                continue
            number = str(item.get("application_no") or "").strip()
            detail_path = str(item.get("detail_path") or "").strip()
            row_key = (
                detail_path
                if detail_path and "{uid}" not in detail_path
                else (number or detail_path)
            )
            if not row_key:
                return None
            snapshot[row_key] = number
        return snapshot

    def _fetch_application_snapshot(
        self,
        client: httpx.Client | None = None,
        *,
        campus_key: str = "",
        expected_session: str | None = None,
    ) -> dict[str, str] | None:
        try:
            session = nullcontext(client) if client is not None else self._session_client(
                expected_session=expected_session
            )
            with session as verify_client:
                resp = self._follow_ican_url(verify_client, WORKFLOW_MY_URL)
                if resp.status_code != 200 or self._looks_like_login_response(resp):
                    return None
                snapshot = None
                if looks_like_workflow_list_page(resp.text):
                    applications = parse_my_workflow_applications(resp.text)
                    if applications or not has_visible_workflow_history_link(resp.text):
                        snapshot = self._application_snapshot(applications, campus_key=campus_key)
                if snapshot is None:
                    self._mark_inconclusive(resp)
                return snapshot
        except Exception:
            # The session must see a login rejection before this best-effort read degrades.
            return None

    def get_seminar_room_availability(
        self,
        campus: str,
        date: str,
        start_time: str = "",
        end_time: str = "",
    ) -> dict[str, Any]:
        """List campuses' seminar rooms, busy/free slots, and availability for a requested slot."""
        campus_info = resolve_room_campus(campus)
        day = parse_booking_date(date)
        now_dt = _current_macau_now()

        start_raw = str(start_time or "").strip()
        end_raw = str(end_time or "").strip()
        if bool(start_raw) != bool(end_raw):
            raise AppError(
                "invalid_time_range",
                "請同時提供 start_time 與 end_time，或兩者都留空。",
            )
        requested_start = parse_time_to_minutes(start_raw) if start_raw else None
        requested_end = parse_time_to_minutes(end_raw) if end_raw else None
        if requested_start is not None and requested_end is not None and requested_end <= requested_start:
            raise AppError("invalid_time_range", "結束時間必須晚於開始時間。")

        with self._session_client() as client:
            config = self._fetch_room_config(client, campus_info)
            past_date = day < now_dt.date()
            in_window = config.is_in_booking_window(day) and not past_date
            open_windows = config.open_windows_for(day)
            weekday = day.isoweekday()
            base_result: dict[str, Any] = {
                "ok": True,
                "fetched_at": datetime.now(UTC).isoformat(),
                "campus": campus_info.key,
                "campus_label": campus_info.label,
                "floor_name": config.floor_name,
                "category": campus_info.category,
                "date": day.isoformat(),
                "weekday": weekday,
                "weekday_label": WEEKDAY_LABELS.get(weekday, ""),
                "in_booking_window": in_window,
                "booking_window": {
                    "start_date": config.booking_start.isoformat(),
                    "end_date": config.booking_end.isoformat(),
                },
                "open": bool(open_windows) and not past_date,
                "open_windows": [
                    {"start": format_minutes(start), "end": format_minutes(end)}
                    for start, end in open_windows
                ],
                "reservation_rules": {
                    "min_duration_minutes": config.min_duration_minutes,
                    "max_duration_minutes": config.max_duration_minutes,
                    "time_step_minutes": 10,
                    "rent_once_in_same_day_room_ids": list(config.rent_once_room_ids),
                },
                "requested_slot": None,
                "available_rooms": None,
                "rooms": [],
            }
            if past_date:
                base_result["message"] = "所選日期已過去，無法查詢或預約。"
                return base_result
            if not in_window:
                base_result["message"] = (
                    f"所選日期不在目前可預約範圍（{config.booking_start.isoformat()} 至 "
                    f"{config.booking_end.isoformat()}）。"
                )
                return base_result
            if not open_windows:
                base_result["message"] = "該校區研討室當日不開放預約。"
                return base_result

            parsed_rooms = self._fetch_room_timetable(client, day)

        current_cutoff = current_bookable_cutoff(now_dt) if day == now_dt.date() else None
        slot_valid_for_rules = True
        slot_message = ""
        requested_slot_info: dict[str, Any] | None = None
        if requested_start is not None and requested_end is not None:
            duration = requested_end - requested_start
            if requested_start % 10 != 0 or requested_end % 10 != 0:
                slot_valid_for_rules = False
                slot_message = "所選時間必須以 10 分鐘為步長（例如 10:00、10:10）。"
            elif current_cutoff is not None and requested_start < current_cutoff:
                slot_valid_for_rules = False
                slot_message = "所選時段已過去，請選擇目前時間之後的 10 分鐘步長時段。"
            elif not any(
                open_start <= requested_start and requested_end <= open_end
                for open_start, open_end in open_windows
            ):
                slot_valid_for_rules = False
                open_text = "、".join(
                    f"{format_minutes(start)}-{format_minutes(end)}"
                    for start, end in open_windows
                )
                slot_message = f"所選時段不在開放預約時段內（{open_text}）。"
            elif duration < config.min_duration_minutes or duration > config.max_duration_minutes:
                slot_valid_for_rules = False
                slot_message = (
                    f"單筆租借時長需介於 {config.min_duration_minutes}～"
                    f"{config.max_duration_minutes} 分鐘（目前為 {duration} 分鐘）。"
                )

            requested_slot_info = {
                "start": format_minutes(requested_start),
                "end": format_minutes(requested_end),
                "duration_minutes": duration,
                "bookable_within_rules": slot_valid_for_rules,
            }

        availability = build_room_availability(
            config,
            day,
            parsed_rooms,
            requested_start=requested_start if slot_valid_for_rules else None,
            requested_end=requested_end if slot_valid_for_rules else None,
            current_minutes=current_cutoff,
        )
        base_result.update(availability)
        if requested_slot_info is not None:
            if not slot_valid_for_rules:
                base_result["requested_slot"] = requested_slot_info
                base_result["available_rooms"] = []
                base_result["message"] = slot_message
            else:
                base_result["requested_slot"] = requested_slot_info
                available_count = len(base_result.get("available_rooms") or [])
                base_result["message"] = (
                    f"該時段有 {available_count} 間可用研討室。"
                    if available_count
                    else "該時段暫無可用研討室。"
                )
        else:
            base_result["message"] = "已列出當日各研討室可預約的空閒時段。"
        return base_result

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
        campus_info = resolve_room_campus(campus)
        day = parse_booking_date(date)
        start_minutes = parse_time_to_minutes(start_time)
        end_minutes = parse_time_to_minutes(end_time)
        if end_minutes <= start_minutes:
            raise AppError("invalid_time_range", "結束時間必須晚於開始時間。")
        if start_minutes % 10 != 0 or end_minutes % 10 != 0:
            raise AppError(
                "invalid_time_range",
                "研討室預約時間必須以 10 分鐘為步長（例如 10:00、10:10）。",
            )
        now_dt = _current_macau_now()
        is_today = day == now_dt.date()
        current_cutoff = current_bookable_cutoff(now_dt) if is_today else None
        if day < now_dt.date():
            raise AppError(
                "date_not_bookable",
                "無法預約已過去的日期。",
                hint="請選擇澳門時間今天或之後的可預約日期。",
            )
        if is_today and current_cutoff is not None and start_minutes < current_cutoff:
            raise AppError(
                "past_time_slot",
                "無法預約當日已經過去的時段。",
                hint="請選擇目前澳門時間之後的可預約時段。",
            )
        purpose_value = normalize_purpose(purpose)
        normalized_room_id = normalize_room_identifier(room_id)
        if not normalized_room_id:
            raise AppError("invalid_room", "請提供要預約的研討室房間編號。")

        with self._session_client(expected_session=expected_session) as client:
            config = self._fetch_room_config(client, campus_info)
            if not config.is_in_booking_window(day):
                raise AppError(
                    "date_not_bookable",
                    f"所選日期不在目前可預約範圍（{config.booking_start.isoformat()} 至 "
                    f"{config.booking_end.isoformat()}）。",
                )
            open_windows = config.open_windows_for(day)
            if not open_windows:
                raise AppError("date_not_bookable", "該校區研討室當日不開放預約。")
            duration = end_minutes - start_minutes
            if duration < config.min_duration_minutes or duration > config.max_duration_minutes:
                raise AppError(
                    "invalid_time_range",
                    f"單筆租借時長需介於 {config.min_duration_minutes}～"
                    f"{config.max_duration_minutes} 分鐘（目前為 {duration} 分鐘）。",
                )
            if not any(
                open_start <= start_minutes and end_minutes <= open_end
                for open_start, open_end in open_windows
            ):
                open_text = "、".join(
                    f"{format_minutes(start)}-{format_minutes(end)}"
                    for start, end in open_windows
                )
                raise AppError(
                    "outside_open_hours",
                    f"所選時段不在開放預約時段內（{open_text}）。",
                )

            parsed_rooms = self._fetch_room_timetable(client, day)
            campus_rooms = rooms_for_campus(parsed_rooms, campus_info)
            matched_room = next(
                (
                    room
                    for room in campus_rooms
                    if normalize_room_identifier(str(room.get("room_id") or "")) == normalized_room_id
                ),
                None,
            )
            if matched_room is None:
                raise AppError(
                    "room_not_found",
                    f"在 {campus_info.label} 找不到房間：{room_id}",
                    hint="請先呼叫 get_seminar_room_availability 查詢可用房間與空閒時段。",
                )
            effective_open_windows = open_windows
            if is_today and current_cutoff is not None and current_cutoff > 0:
                effective_open_windows = subtract_intervals(
                    open_windows,
                    [(0, current_cutoff)],
                )
            free_intervals = align_intervals_to_booking_grid(
                subtract_intervals(
                    effective_open_windows,
                    list(matched_room.get("busy_intervals") or []),
                )
            )
            if not any(
                start <= start_minutes and end_minutes <= end
                for start, end in free_intervals
            ):
                free_text = "、".join(
                    f"{format_minutes(start)}-{format_minutes(end)}"
                    for start, end in free_intervals
                    if end - start >= config.min_duration_minutes
                )
                raise AppError(
                    "room_unavailable",
                    f"{matched_room.get('room_name')} 在 {day.isoformat()} "
                    f"{format_minutes(start_minutes)}-{format_minutes(end_minutes)} 已不可預約"
                    + (f"；當日其餘空閒時段：{free_text}。" if free_text else "。"),
                )

            params = [
                ("StartHours", f"{start_minutes // 60:02d}"),
                ("StartMinutes", f"{start_minutes % 60:02d}"),
                ("EndHours", f"{end_minutes // 60:02d}"),
                ("EndMinutes", f"{end_minutes % 60:02d}"),
                ("StartDate", f"{day.isoformat()}T00:00:00.000"),
                ("EndDate", f"{day.isoformat()}T00:00:00.000"),
                ("UseClass", "00"),
                ("ActuFunction", "21"),
                ("BuildingId", "SR"),
                ("LevelId", campus_info.level_id),
                ("DaysOfWeek", str(day.isoweekday() % 7)),
                ("RoomLimitIds", ""),
            ]
            try:
                avail_resp = self._request_get(client, ROOM_AVAILABLE_URL, params=params)
            except httpx.HTTPError as exc:
                raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
            if 300 <= avail_resp.status_code < 400:
                location = avail_resp.headers.get("location", "")
                if not location:
                    raise AppError(
                        "urp_fetch_failed",
                        f"確認研討室即時可用狀態失敗（HTTP {avail_resp.status_code}）。",
                    )
                try:
                    next_url = urljoin(ROOM_AVAILABLE_URL, location)
                except ValueError as exc:
                    raise AppError(
                        "urp_fetch_failed",
                        "確認研討室即時可用狀態失敗（重導向網址格式異常）。",
                    ) from exc
                if _is_room_login_redirect(next_url):
                    raise AppError(
                        "needs_browser_sso",
                        "URP 會話已進入登入流程，無法確認研討室狀態。",
                        hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                    )
                avail_resp = self._follow_urp_url(client, next_url)
            if avail_resp.status_code in (401, 403):
                raise AppError(
                    "needs_browser_sso",
                    "URP 會話已進入登入流程，無法確認研討室狀態。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )
            if avail_resp.status_code >= 400:
                raise AppError(
                    "urp_fetch_failed",
                    f"確認研討室即時可用狀態失敗（HTTP {avail_resp.status_code}）。",
                )
            if self._looks_like_login_response(avail_resp):
                raise AppError(
                    "needs_browser_sso",
                    "URP 會話已進入登入流程，無法確認研討室狀態。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )
            try:
                avail_payload = avail_resp.json()
            except ValueError as exc:
                raise AppError("urp_parse_error", "URP 回傳的研討室可用狀態格式異常。") from exc
            if not isinstance(avail_payload, list):
                raise AppError("unexpected_upstream_schema", "URP 研討室可用狀態缺少陣列。")
            api_room = next(
                (
                    item
                    for item in avail_payload
                    if isinstance(item, dict)
                    and normalize_room_identifier(str(item.get("RoomId") or ""))
                    == normalized_room_id
                ),
                None,
            )
            if api_room is None:
                raise AppError(
                    "room_unavailable",
                    f"{matched_room.get('room_name')} 在指定時段已不可預約（可能剛被他人預約）。",
                    hint="請重新呼叫 get_seminar_room_availability 查詢最新空閒時段。",
                )
            api_room_id = str(api_room.get("RoomId") or "").strip()
            api_room_name = str(api_room.get("RoomName") or matched_room.get("room_name") or "").strip()
            if not api_room_id or not api_room_name:
                raise AppError("unexpected_upstream_schema", "URP 回傳的研討室資料不完整。")
            venue = build_venue_string(
                config,
                day,
                start_minutes,
                end_minutes,
                api_room_id,
                api_room_name,
            )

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
                venue=venue,
                purpose=purpose_value,
            )
            capacity = api_room.get("MaxCapacity")
            try:
                capacity_value = int(capacity) if capacity is not None else matched_room.get("capacity")
            except (TypeError, ValueError):
                capacity_value = matched_room.get("capacity")
            if not submit:
                return {
                    "ok": True,
                    "status": "preview",
                    "message": (
                        "已核對研討室即時可用狀態與表單內容，尚未提交；"
                        "請向使用者確認後再提供確認令牌提交。"
                    ),
                    "campus": campus_info.key,
                    "campus_label": campus_info.label,
                    "floor_name": config.floor_name,
                    "date": day.isoformat(),
                    "weekday_label": WEEKDAY_LABELS.get(day.isoweekday(), ""),
                    "start_time": format_minutes(start_minutes),
                    "end_time": format_minutes(end_minutes),
                    "duration_minutes": end_minutes - start_minutes,
                    "room_id": api_room_id,
                    "room_name": api_room_name,
                    "capacity": capacity_value,
                    "purpose": purpose_value,
                    "venue_description": venue,
                    "approval_required": True,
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
            "campus": campus_info.key,
            "campus_label": campus_info.label,
            "floor_name": config.floor_name,
            "date": day.isoformat(),
            "weekday_label": WEEKDAY_LABELS.get(day.isoweekday(), ""),
            "start_time": format_minutes(start_minutes),
            "end_time": format_minutes(end_minutes),
            "duration_minutes": end_minutes - start_minutes,
            "room_id": api_room_id,
            "room_name": api_room_name,
            "capacity": capacity_value,
            "purpose": purpose_value,
            "venue_description": venue,
            "approval_required": True,
            "submitted": True,
            "submitted_at": datetime.now(UTC).isoformat(),
        }
