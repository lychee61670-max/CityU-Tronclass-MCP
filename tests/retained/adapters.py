"""Retained validation and confirmation code, tested only with isolated fixtures.

These functions have no tool registration, transport, client construction or entry point.
The wheel contains neither this fixture nor a switch to mount these adapters.
"""

from __future__ import annotations

import inspect
import json
import threading
from typing import Annotated, Any, Literal

from pydantic import Field

from cityu_tronclass_mcp.config import TRONCLASS_HOST, URP_HOST
from cityu_tronclass_mcp.confirmation import ConfirmationStore
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_rooms import (
    format_minutes,
    normalize_purpose,
    normalize_room_identifier,
    parse_booking_date,
    parse_time_to_minutes,
    resolve_room_campus,
)
from cityu_tronclass_mcp.vault import session_identity_digest


def isolated_handlers(*, session_vault, tc, urp_svc, download_broker, disabled, load_calendar):
    confirmations = ConfirmationStore()
    booking_lock = threading.Lock()

    def _session_identity() -> str:
        return session_identity_digest(session_vault.load(), URP_HOST, TRONCLASS_HOST)

    def _require_booking_session(expected: str) -> None:
        if _session_identity() != expected:
            raise AppError("confirmation_mismatch", "會話已變更，請重新預覽研討室預約。")

    def _booking_parameters() -> set[str]:
        # A **kwargs service can silently ignore hooks. Only explicit parameters
        # opt into session binding and deferred confirmation consumption.
        try:
            return set(inspect.signature(urp_svc.book_seminar_room).parameters)
        except (TypeError, ValueError):
            return set()

    def _booking_fingerprint(
        session: str,
        campus: str,
        date: str,
        start_time: str,
        end_time: str,
        room_id: str,
        purpose: str,
    ) -> str:
        resolved_campus = resolve_room_campus(campus)
        booking_day = parse_booking_date(date)
        start_min = parse_time_to_minutes(start_time)
        end_min = parse_time_to_minutes(end_time)
        return json.dumps(
            {
                "session": session,
                "campus": resolved_campus.key,
                "date": booking_day.isoformat(),
                "start_time": format_minutes(start_min),
                "end_time": format_minutes(end_min),
                "room_id": normalize_room_identifier(room_id),
                "purpose": normalize_purpose(purpose),
            },
            ensure_ascii=False,
            sort_keys=True,
        )

    def get_discussion_topic(
        topic_id: Annotated[int, Field(ge=1, description="討論帖子 topic_id")],
        limit: Annotated[int, Field(ge=1, le=200, description="最多回傳的回覆筆數")] = 100,
        offset: Annotated[int, Field(ge=0, description="回覆分頁起始偏移量（從 0 開始）")] = 0,
    ) -> dict[str, Any]:
        """僅按本人可讀清單的 topic_id 查詢主題及回覆。檢查 gaps，依 has_more 和 offset 續查。校方可能記錄已讀。"""
        return tc.get_discussion_topic(topic_id, limit=limit, offset=offset)

    def get_graduation_document_download_link(
        document: Annotated[
            str,
            Field(description="畢業文件代碼或名稱（由 get_graduation_documents 取得）"),
        ],
    ) -> dict[str, Any]:
        """先送出學生登入 POST，核對資格與文件後取檔，提供短時一次性本機下載連結。僅在明確要求下載時使用。"""
        if "get_graduation_documents" in disabled:
            raise AppError("tool_disabled", "畢業文件來源已停用。")
        return urp_svc.get_graduation_document_download_link(
            document,
            download_broker=download_broker,
        )

    def book_seminar_room(
        campus: Annotated[
            str,
            Field(description="研討室校區：taipa（氹仔）或 golden_dragon（金龍）"),
        ],
        date: Annotated[str, Field(description="預約日期（YYYY-MM-DD）")],
        start_time: Annotated[str, Field(description="開始時間（HH:MM，10 分鐘步長）")],
        end_time: Annotated[str, Field(description="結束時間（HH:MM，10 分鐘步長，時長 30–180 分鐘）")],
        room_id: Annotated[str, Field(description="研討室房間編號（如 HLG101 或 GDCF2026）")],
        purpose: Annotated[
            str,
            Field(description="借用用途：自習、會議或其他（亦支援 study／meeting／other）"),
        ] = "自習",
        confirmation_token: Annotated[
            str,
            Field(description="由 preview_seminar_room_booking 簽發並經使用者明確確認的一次性確認令牌"),
        ] = "",
    ) -> dict[str, Any]:
        """向 URP 服務申請提交指定校區研討室預約（taipa 氹仔／golden_dragon 金龍；purpose：自習／會議／其他）。必須先呼叫 preview_seminar_room_booking 並取得 confirmation_token；僅在用戶明確要求時提交；提交後仍需學校審批。"""
        with booking_lock:
            session = _session_identity()
            fingerprint = _booking_fingerprint(
                session,
                campus,
                date,
                start_time,
                end_time,
                room_id,
                purpose,
            )
            confirmations.ensure_present(
                confirmation_token,
                "book_seminar_room",
                precheck_payload=fingerprint,
            )
            consumed = threading.Event()

            def _consume_before_submit() -> None:
                _require_booking_session(session)
                confirmations.consume(
                    confirmation_token,
                    "book_seminar_room",
                    fingerprint,
                )
                consumed.set()

            parameters = _booking_parameters()
            call_kwargs: dict[str, Any] = {
                "campus": campus,
                "date": date,
                "start_time": start_time,
                "end_time": end_time,
                "room_id": room_id,
                "purpose": purpose,
            }
            if "expected_session" in parameters:
                call_kwargs["expected_session"] = session
            if "on_before_submit" in parameters:
                call_kwargs["on_before_submit"] = _consume_before_submit
                result = urp_svc.book_seminar_room(**call_kwargs)
                if not consumed.is_set():
                    # Compatibility fallback for duck-typed services that accept
                    # the hook parameter but never invoke it.
                    confirmations.consume(
                        confirmation_token,
                        "book_seminar_room",
                        fingerprint,
                    )
                return result
            # Compatibility fallback for services without the hook: consume the
            # token before calling them so an invalid token can never submit.
            _consume_before_submit()
            return urp_svc.book_seminar_room(**call_kwargs)

    def get_teaching_evaluations(
        include_term_checklist: Annotated[
            bool, Field(description="另讀允許的校曆、學籍及成績等來源核對期末事項")
        ] = False,
        academic_year: Annotated[str, Field(description="校曆學年，例如 2026-2027")] = "",
        track: Annotated[
            Literal["regular", "evening_4_term"], Field(description="普通或夜間四段校曆")
        ] = "regular",
    ) -> dict[str, Any]:
        """透過教務學生登入查詢可填評價及校方啟用的逾期清單。待填為零或逾期均不能證明已完成。不代填。"""
        evaluations = urp_svc.get_teaching_evaluations()
        if not include_term_checklist:
            return evaluations
        from cityu_tronclass_mcp.academic_progress import with_term_checklist

        return with_term_checklist(
            evaluations,
            urp_svc,
            disabled,
            academic_year=academic_year,
            track=track,
            calendar_loader=load_calendar,
        )

    def search_thesis_base(
        query: Annotated[
            str, Field(description="傳送至校方的簡易檢索詞，中文請用繁體。校方可能記錄檢索歷史。")
        ] = "",
        faculty: Annotated[str, Field(description="學院分類名稱（由 list_thesis_categories 取得）")] = "",
        subject: Annotated[str, Field(description="學科分類名稱（由 list_thesis_categories 取得）")] = "",
        limit: Annotated[int, Field(ge=1, le=50, description="回傳論文筆數上限")] = 20,
        offset: Annotated[int, Field(ge=0, description="分頁偏移量")] = 0,
        local_keyword: Annotated[
            str, Field(max_length=120, description="只篩選本次已取得的資料，支援繁簡中英文")
        ] = "",
        year: Annotated[
            int | None, Field(ge=1000, le=9999, description="列表年度，可能與畢業學年度不同")
        ] = None,
        citation_format: Annotated[
            Literal["none", "bibtex", "ris"], Field(description="依可見欄位輸出引用文字")
        ] = "none",
    ) -> dict[str, Any]:
        """以 faculty 或 subject 限定分類，再用 local_keyword 篩選。query 會另向校方送出表單，表單不符時停止。"""
        extra = {}
        if local_keyword or year is not None or citation_format != "none":
            extra = dict(local_keyword=local_keyword, year=year, citation_format=citation_format)
        return urp_svc.search_thesis_base(
            **extra,
            query=query,
            faculty=faculty,
            subject=subject,
            limit=limit,
            offset=offset,
        )

    def preview_seminar_room_booking(
        campus: Annotated[
            str,
            Field(description="研討室校區：taipa（氹仔）或 golden_dragon（金龍）"),
        ],
        date: Annotated[str, Field(description="預約日期（YYYY-MM-DD）")],
        start_time: Annotated[str, Field(description="開始時間（HH:MM，10 分鐘步長）")],
        end_time: Annotated[str, Field(description="結束時間（HH:MM，10 分鐘步長，時長 30–180 分鐘）")],
        room_id: Annotated[str, Field(description="研討室房間編號（如 HLG101 或 GDCF2026）")],
        purpose: Annotated[
            str,
            Field(description="借用用途：自習、會議或其他（亦支援 study／meeting／other）"),
        ] = "自習",
    ) -> dict[str, Any]:
        """預覽研討室借用申請。透過 POST 查詢時刻表並載入申請表，核對後取得一次性確認令牌。不提交借用申請。"""
        session = _session_identity()
        requested = dict(
            campus=campus,
            date=date,
            start_time=start_time,
            end_time=end_time,
            room_id=room_id,
            purpose=purpose,
        )
        fingerprint = _booking_fingerprint(session, **requested)
        preview = urp_svc.book_seminar_room(
            **({"expected_session": session} if "expected_session" in _booking_parameters() else {}),
            **requested,
            submit=False,
        )
        _require_booking_session(session)
        # Legacy services may return only ok/status. Check every field they do
        # return using exactly the same normalization as confirmation consumption.
        mismatch = AppError("booking_preview_mismatch", "預覽未成功或資料與要求不符，未簽發預約確認令牌。")
        if (
            not isinstance(preview, dict)
            or preview.get("ok") is not True
            or preview.get("status") != "preview"
            or preview.get("submitted", False) is not False
            or preview.get("error")
        ):
            raise mismatch
        shown = {key: preview.get(key, value) for key, value in requested.items()}
        if not all(isinstance(value, str) and value.strip() for value in shown.values()):
            raise mismatch
        try:
            preview_fingerprint = _booking_fingerprint(session, **shown)
        except AppError:
            raise mismatch from None
        if preview_fingerprint != fingerprint:
            raise mismatch
        token_info = confirmations.issue(
            "book_seminar_room",
            fingerprint,
            precheck_payload=fingerprint,
        )
        return {**preview, **token_info}

    return (
        get_discussion_topic,
        get_graduation_document_download_link,
        book_seminar_room,
        get_teaching_evaluations,
        search_thesis_base,
        preview_seminar_room_booking,
    )
