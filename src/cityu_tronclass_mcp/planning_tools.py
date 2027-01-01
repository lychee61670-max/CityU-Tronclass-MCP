"""MCP workflows over existing, permission-scoped campus readers."""

from __future__ import annotations

import hmac
import secrets
from functools import partial
from typing import Annotated, Any, Literal

from pydantic import Field

from .changes import ChangeStore, PreviewStore
from .config import TRONCLASS_HOST, URP_HOST
from .errors import AppError
from .tronclass import TronClassClient
from .urp_services import UrpServicesClient
from .urp_timetable import UrpTimetableClient
from .vault import SessionVault, session_identity_digest

Year = Annotated[str, Field(description="URP 學年起始年份，如 2026")]
Semester = Annotated[str, Field(description="URP 學期，如 1 或 2")]
Start = Annotated[str, Field(description="起始日期 YYYY-MM-DD（澳門，含當日）")]
End = Annotated[str, Field(description="結束日期 YYYY-MM-DD（澳門，含當日）")]
Week = Annotated[int, Field(ge=0, le=30, description="URP 教學週，0 自動選擇")]
Keyword = Annotated[str, Field(max_length=100, description="關鍵字，支援繁簡中英文")]
Mode = Annotated[
    Literal["todos", "courses", "details"], Field(description="僅待辦、另查課程作業與測驗、再按需補查詳情")
]
Kind = Annotated[
    Literal["all", "assignment", "exam", "other"], Field(description="全部、作業、線上測驗或其他待辦")
]
Status = Annotated[
    Literal["all", "pending", "submitted", "completed", "unknown", "actionable"],
    Field(description="狀態篩選，pending 包含明確後續動作，actionable 排除已關閉且無補交依據者"),
]
CourseIds = Annotated[
    list[int] | None, Field(min_length=1, max_length=100, description="限定 TronClass 課程 ID 清單")
]
Overdue = Annotated[bool, Field(description="未指定起日時納入所查課程的過期項")]
Undated = Annotated[bool, Field(description="保留無截止日期的任務，這些項目不會生成事件")]
MaxCourses = Annotated[int, Field(ge=1, le=20, description="最多檢查的課程數")]
MaxPages = Annotated[int, Field(ge=1, le=5, description="每門作業的最大頁數")]
MaxDetails = Annotated[int, Field(ge=0, le=10, description="最多補查幾項作業詳情")]


def register_planning_tools(
    tool,
    tc: TronClassClient,
    urp: UrpTimetableClient,
    urp_svc: UrpServicesClient,
    vault: SessionVault,
    disabled: frozenset[str],
) -> None:
    review_secret = secrets.token_bytes(32)
    previews = PreviewStore(vault, disabled=disabled)
    changes = ChangeStore(vault, disabled=disabled)

    def require(source: str) -> None:
        if source in disabled:
            raise AppError("tool_disabled", "所需的資料來源已停用。")

    def query_tasks(**params):
        from .learning_tasks import get_learning_tasks

        return get_learning_tasks(tc, disabled=disabled, **params)

    @tool(read=True, world=True, aggregate=True, idempotent=False)
    def get_learning_tasks(
        course_ids: CourseIds = None,
        mode: Mode = "courses",
        task_type: Kind = "all",
        status: Status = "all",
        start_date: Start = "",
        end_date: End = "",
        include_overdue: Overdue = False,
        include_undated: Undated = True,
        max_courses: MaxCourses = 8,
        max_pages: MaxPages = 3,
        max_details: MaxDetails = 5,
    ) -> dict[str, Any]:
        """查詢學習任務和日曆預覽。預設澳門未來 14 天，todos 模式預設不限日期。檢查 coverage；測驗不涵蓋所有正式考試。"""
        params = dict(
            course_ids=course_ids,
            mode=mode,
            task_type=task_type,
            status=status,
            start_date=start_date,
            end_date=end_date,
            include_overdue=include_overdue,
            include_undated=include_undated,
            max_courses=max_courses,
            max_pages=max_pages,
            max_details=max_details,
        )
        owner = previews.owner() if "export_todos_to_ics" not in disabled else None
        result = query_tasks(**params)
        if owner:
            result.update(previews.issue(owner, {"result": result, "params": params}))
        return result

    @tool(read=False, world=True, destructive=True)
    def export_todos_to_ics(
        output_path: Annotated[
            str, Field(description="輸出 .ics 路徑，限下載或已設定的匯出目錄，留空回傳文字")
        ] = "",
        reminder_minutes: Annotated[
            int, Field(ge=0, le=10080, description="截止前提醒分鐘數，0 不加提醒")
        ] = 60,
        calendar_name: Annotated[str, Field(description="行事曆名稱")] = "CityU Macau 作業 DDL",
        overwrite: Annotated[bool, Field(description="是否允許覆寫既有檔案")] = False,
        include_content: Annotated[bool, Field(description="寫入檔案後是否附上完整 .ics 文字")] = False,
        preview_id: Annotated[
            str, Field(max_length=100, description="沿用 get_learning_tasks 的五分鐘預覽，勿再傳篩選條件")
        ] = "",
        preview: Annotated[bool, Field(description="只預覽納入及排除原因，不寫檔")] = False,
        expected_selection_id: Annotated[
            str, Field(description="預期的 selection_id，有差異時停止匯出")
        ] = "",
        extra_reminders: Annotated[
            list[Annotated[int, Field(ge=1, le=10080)]] | None,
            Field(max_length=4, description="額外提前提醒分鐘數"),
        ] = None,
        course_ids: CourseIds = None,
        mode: Mode = "todos",
        task_type: Kind = "all",
        status: Status = "all",
        start_date: Start = "",
        end_date: End = "",
        include_overdue: Overdue = False,
        include_undated: Undated = True,
        max_courses: MaxCourses = 8,
        max_pages: MaxPages = 3,
        max_details: MaxDetails = 5,
    ) -> dict[str, Any]:
        """沿用指定預覽批次並重查差異，或直接篩選生成截止日曆。預設只讀全部待辦。無有效事件不建立檔案。"""
        from .learning_tasks import prepare_task_calendar

        owner = session_identity_digest(vault.load(), TRONCLASS_HOST, URP_HOST)
        previous = None
        if preview_id:
            require("get_learning_tasks")
            if (
                mode != "todos"
                or course_ids
                or task_type != "all"
                or status != "all"
                or start_date
                or end_date
                or include_overdue
                or not include_undated
                or (max_courses, max_pages, max_details) != (8, 3, 5)
            ):
                raise AppError("preview_filter_conflict", "已有預覽，請勿同時指定其他篩選條件。")
            snapshot = previews.get(preview_id)
            previous = snapshot["result"]
            params = snapshot["params"]
        else:
            require("list_todos" if mode == "todos" else "get_learning_tasks")
            params = dict(
                course_ids=course_ids,
                mode=mode,
                task_type=task_type,
                status=status,
                start_date=start_date,
                end_date=end_date,
                include_overdue=include_overdue,
                include_undated=include_undated,
                max_courses=max_courses,
                max_pages=max_pages,
                max_details=max_details,
            )
        if not preview and output_path.strip():
            from .ics_export import resolve_safe_ics_output_path

            # Avoid a source read for an unusable target. The writer checks again
            # after the refresh, since directory and file state may have changed.
            resolve_safe_ics_output_path(output_path, allow_overwrite=overwrite, include_cwd=False)
        result = query_tasks(**params)
        if owner != session_identity_digest(vault.load(), TRONCLASS_HOST, URP_HOST):
            raise AppError("session_changed", "查詢期間登入已變更，未匯出檔案。")
        if preview_id:
            previews.get(preview_id)  # Check expiry and login again before any local write.
        return prepare_task_calendar(
            result,
            previous_result=previous,
            output_path=output_path,
            reminder_minutes=reminder_minutes,
            calendar_name=calendar_name,
            overwrite=overwrite,
            include_content=include_content,
            preview=preview,
            expected_selection_id=expected_selection_id,
            extra_reminders=extra_reminders,
        )

    @tool(read=True, world=True, aggregate=True)
    def match_courses(
        academic_year: Year = "",
        semester: Semester = "",
        week_number: Week = 0,
        keyword: Keyword = "",
        attendance_course_id: Annotated[
            int, Field(ge=0, description="指定同學期課程 ID 才比對點名與本週課節")
        ] = 0,
        include_selection: Annotated[bool, Field(description="查詢選科小表")] = True,
        include_timetable: Annotated[bool, Field(description="查詢指定週個人課表")] = True,
        review_choices: Annotated[
            dict[str, Literal["accept", "reject"]] | None,
            Field(max_length=100, description="同次登入和資料下，使用者指定的 review_ref 到 accept 或 reject。僅本次生效"),
        ] = None,
    ) -> dict[str, Any]:
        """依學期、班次碼及教師核對兩系統。切換課表可能需 POST。檢查 partial 及各來源 timing。缺頁時不推斷缺課，差異不代表落選。"""
        from . import course_matching

        owner = session_identity_digest(vault.load(), TRONCLASS_HOST, URP_HOST)
        return course_matching.match_courses(
            tc,
            urp,
            urp_svc,
            disabled=disabled,
            academic_year=academic_year,
            semester=semester,
            week_number=week_number,
            keyword=keyword,
            attendance_course_id=attendance_course_id,
            include_selection=include_selection,
            include_timetable=include_timetable,
            review_key=hmac.digest(review_secret, owner.encode(), "sha256"),
            review_choices=review_choices,
        )

    @tool(read=True, world=True, aggregate=True)
    def search_course_content(
        course_ids: Annotated[
            list[int], Field(min_length=1, max_length=8, description="課程 ID；0 僅代表全校公告")
        ],
        kind: Annotated[Literal["files", "announcements"], Field(description="課件或公告")] = "files",
        keyword: Keyword = "",
        module: Annotated[str, Field(description="章節名稱")] = "",
        file_type: Annotated[str, Field(description="檔案類型")] = "",
        start_date: Start = "",
        end_date: End = "",
        date_field: Annotated[
            Literal["created_at", "updated_at"], Field(description="依建立或更新日期篩選")
        ] = "created_at",
        offset: Annotated[int, Field(ge=0, description="結果偏移量")] = 0,
        limit: Annotated[int, Field(ge=1, le=100, description="回傳筆數上限")] = 50,
    ) -> dict[str, Any]:
        """跨課程檢索課件目錄或公告並列出來源範圍。只提供下載計劃，不下載檔案。"""
        from . import course_search

        return course_search.search_course_content(
            tc,
            course_ids,
            kind=kind,
            keyword=keyword,
            module=module,
            file_type=file_type,
            start_date=start_date,
            end_date=end_date,
            date_field=date_field,
            offset=offset,
            limit=limit,
            disabled=disabled,
        )

    @tool(read=True, world=True, aggregate=True)
    def plan_study_slots(
        start_date: Start,
        end_date: End = "",
        academic_year: Year = "",
        semester: Semester = "",
        day_start: Annotated[str, Field(description="每日起點 HH:MM")] = "08:00",
        day_end: Annotated[str, Field(description="每日終點 HH:MM")] = "22:00",
        duration_minutes: Annotated[
            int, Field(ge=1, le=1440, description="所需分鐘數，研討室須符合預約規則")
        ] = 60,
        campus: Annotated[
            Literal["", "taipa", "golden_dragon"], Field(description="指定校區才查研討室")
        ] = "",
        people: Annotated[int, Field(ge=1, le=100, description="所需容納人數")] = 1,
        include_tutoring: Annotated[bool, Field(description="另查本人教師答疑時段")] = False,
        transfer_minutes: Annotated[int, Field(ge=0, le=180, description="自訂跨校區預留分鐘數")] = 30,
        shared_windows: Annotated[
            list[dict[str, str]] | None,
            Field(max_length=100, description="自願提供的共同空檔，每項含 date、start、end，勿傳個資"),
        ] = None,
        use_timetable: Annotated[bool, Field(description="核對個人課表")] = True,
    ) -> dict[str, Any]:
        """查最多七天的課節和空檔，可與答疑及研討室時段比對。僅供選擇，不預約。"""
        from . import schedule_planning

        return schedule_planning.plan_study_slots(
            urp,
            urp_svc,
            start_date=start_date,
            end_date=end_date,
            academic_year=academic_year,
            semester=semester,
            day_start=day_start,
            day_end=day_end,
            duration_minutes=duration_minutes,
            campus=campus,
            people=people,
            include_tutoring=include_tutoring,
            transfer_minutes=transfer_minutes,
            shared_windows=shared_windows,
            use_timetable=use_timetable,
            disabled=disabled,
        )

    @tool(read=False, world=True, destructive=True)
    def get_changes(
        source: Annotated[
            Literal[
                "tasks",
                "timetable",
                "materials",
                "announcements",
                "applications",
                "selection",
                "selection_list",
                "attendance",
                "grades",
            ],
            Field(
                description=(
                    "單一來源。selection 為選科階段，selection_list 為小表。申請、單課點名、"
                    "成績欄位僅限本人明確選擇。"
                )
            ),
        ],
        action: Annotated[
            Literal["check", "clear"], Field(description="check 查詢並更新本地基準，clear 清除此來源所有範圍")
        ],
        course_ids: CourseIds = None,
        task_type: Annotated[
            Literal["all", "assignment", "exam"],
            Field(description="僅 tasks 可選。若停用測驗或作業，預設只比較仍獲准的一類。"),
        ] = "all",
        start_date: Start = "",
        end_date: End = "",
        academic_year: Year = "",
        semester: Semester = "",
        week_number: Week = 0,
    ) -> dict[str, Any]:
        """僅在用戶同意後加密保存本地基準。只比較 30 天內的觀測，下次完整檢查時清理過期項。首次建基準，缺頁保留原值。不在背景監控。"""
        if action == "clear":
            if task_type != "all" or any(
                (course_ids, start_date, end_date, academic_year, semester, week_number)
            ):
                raise AppError("invalid_scope", "清除針對該來源所有範圍，不可同時指定其他條件。")
            return changes.clear(source)
        if source != "tasks" and task_type != "all":
            raise AppError("invalid_scope", "只有 tasks 支援 task_type。")
        if source != "timetable" and any((academic_year, semester, week_number)):
            raise AppError("invalid_scope", "只有課表支援學期和週次。")
        if source not in {"tasks", "timetable"} and (start_date or end_date):
            raise AppError("invalid_scope", "此來源不支援日期篩選。")
        if source not in {"tasks", "materials", "announcements", "attendance"} and course_ids:
            raise AppError("invalid_scope", "此來源不支援課程 ID。")
        readers = {
            "applications": lambda: urp_svc.list_my_service_applications(),
            "selection": lambda: urp_svc.get_course_selection_announcement(),
            "selection_list": lambda: urp_svc.get_course_selection_list(),
            "grades": lambda: urp_svc.get_academic_records(),
        }
        if source in readers:
            return changes.observe(source, scope={}, fetch=readers[source])
        if source == "timetable":
            if week_number and (start_date or end_date):
                raise AppError("invalid_scope", "請指定週次或日期範圍其中一項。")
            opts = dict(
                academic_year=academic_year,
                semester=semester,
                week_number=week_number,
                start_date=start_date,
                end_date=end_date,
                scope="semester" if start_date or end_date else "week",
                sessions_limit=0,
                merge_gap_minutes=0,
            )
            return changes.observe(source, scope=opts, fetch=partial(urp.fetch_semester_timetable, **opts))
        if not course_ids:
            raise AppError("invalid_scope", "請指定固定課程 ID 清單，以免學期切換時混淆基準。")
        if source == "attendance":
            if len(course_ids) != 1 or course_ids[0] < 1:
                raise AppError("invalid_scope", "出席變化只支援指定一門課程的正整數 ID。")
            return changes.observe(
                source,
                scope={"course_ids": course_ids},
                fetch=lambda: tc.get_course_attendance(course_ids[0], include_records=True),
            )
        if source == "tasks":
            if len(course_ids) > 8:
                raise AppError("invalid_scope", "一次最多對照八門課程。")
            required = {"assignment": "list_course_assignments", "exam": "list_course_exams"}
            permitted = [kind for kind, name in required.items() if name not in disabled]
            if not permitted or (task_type != "all" and task_type not in permitted):
                raise AppError("tool_disabled", "指定的任務來源已停用，未查詢或更新基準。")
            effective_type = permitted[0] if len(permitted) == 1 else task_type
            opts = dict(
                course_ids=course_ids,
                task_type=effective_type,
                start_date=start_date or "2000-01-01",
                end_date=end_date or "2099-12-31",
            )
            result = changes.observe(source, scope=opts, fetch=partial(query_tasks, **opts))
            if effective_type != task_type:
                result["scope_note"] = (
                    "測驗已停用，僅比較作業，排除其他待辦。"
                    if effective_type == "assignment"
                    else "作業已停用，僅比較測驗，排除其他待辦。"
                )
            return result
        require("search_course_content")
        from .course_search import collect_course_content

        return changes.observe(
            source,
            scope={"course_ids": course_ids},
            fetch=partial(
                collect_course_content,
                tc,
                course_ids,
                disabled=disabled,
                refresh=True,
                kind="files" if source == "materials" else "announcements",
            ),
        )
