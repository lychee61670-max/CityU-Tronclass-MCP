"""Registration for public planning tools. No vault or campus HTTP client is passed here."""

from typing import Annotated, Any, Literal

from pydantic import Field

from . import library_public
from .errors import AppError


def register_public_tools(tool, disabled: frozenset[str]) -> None:
    @tool(read=True, world=True, auth_required=False)
    def search_course_offerings(
        keyword: Annotated[str, Field(max_length=120, description="科目名稱或班次編號")] = "",
        academic_year: Annotated[str, Field(description="學年，留空採用公開頁面當期")] = "",
        semester: Annotated[str, Field(description="學期，留空採用公開頁面當期")] = "",
        programme: Annotated[
            str, Field(max_length=16, description="公開專業代碼，與 grade 同時指定才送到 URP 選科頁面")
        ] = "",
        grade: Annotated[
            int, Field(ge=0, le=99, description="公開年級選項，與 programme 配對，0 表示不按專業年級篩選")
        ] = 0,
        category: Annotated[str, Field(description="選修或必修類別")] = "",
        instructor: Annotated[str, Field(description="教師姓名")] = "",
        weekday: Annotated[int, Field(ge=0, le=7, description="星期一至日為 1–7，0 不限")] = 0,
        location: Annotated[str, Field(description="校區或教室")] = "",
        language: Annotated[str, Field(description="授課語言")] = "",
        start_time: Annotated[str, Field(description="時段開始 HH:MM")] = "",
        end_time: Annotated[str, Field(description="時段結束 HH:MM")] = "",
        limit: Annotated[int, Field(ge=1, le=100, description="回傳班次上限")] = 20,
        offset: Annotated[int, Field(ge=0, description="結果偏移量")] = 0,
        include_rules: Annotated[bool, Field(description="附上班次的選修規定，最多查五班")] = False,
    ) -> dict[str, Any]:
        """搜尋 URP 當期公開科目一覽及選修規定。班容量不代表餘位，公開班次不保證本人可選。"""
        from . import offerings

        return offerings.search_course_offerings(
            keyword=keyword,
            academic_year=academic_year,
            semester=semester,
            programme=programme,
            grade=grade,
            category=category,
            instructor=instructor,
            weekday=weekday,
            location=location,
            language=language,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            offset=offset,
            include_rules=include_rules,
        )

    @tool(read=True, world=True, auth_required=False)
    def check_schedule_conflicts(
        offering_ids: Annotated[
            list[str], Field(max_length=10, description="固定公開班次的 offering_id，最多十個")
        ],
        sessions: Annotated[
            list[dict[str, Any]] | None,
            Field(max_length=500, description="可附個人課表原始 sessions，僅本地比較"),
        ] = None,
        transfer_minutes: Annotated[
            int, Field(ge=0, le=240, description="跨校區預留分鐘數，非交通預測")
        ] = 30,
        alternatives: Annotated[bool, Field(description="分別把每班與個人課表比對")] = False,
        choice_groups: Annotated[
            list[list[str]] | None,
            Field(max_length=10, description="各擇一的候選班次 ID 組，連固定班次最多十個"),
        ] = None,
    ) -> dict[str, Any]:
        """按公開班次的實際日期和節次核對重疊及轉場風險，可比較各選一組合，不提交選課。"""
        from . import offerings

        if "search_course_offerings" in disabled:
            raise AppError("tool_disabled", "公開班次來源已停用。")
        return offerings.check_schedule_conflicts(
            offering_ids=offering_ids,
            sessions=sessions,
            transfer_minutes=transfer_minutes,
            alternatives=alternatives,
            choice_groups=choice_groups,
        )

    @tool(read=True, world=True, auth_required=False)
    def search_registry_guides(
        keyword: Annotated[str, Field(max_length=200, description="本地檢索流程、規定或附件文本")] = "",
        section: Annotated[
            Literal["all", "process", "faq", "policies", "forms", "selection", "selection_notices"],
            Field(description="教務處欄目，selection 為選課安排，selection_notices 為指引附件"),
        ] = "all",
        offset: Annotated[int, Field(ge=0, description="結果偏移量")] = 0,
        limit: Annotated[int, Field(ge=1, le=30, description="結果筆數上限")] = 10,
        attachment_id: Annotated[
            str, Field(max_length=200, description="從同一索引取得的 PDF 附件識別碼，不接受網址")
        ] = "",
        start_page: Annotated[int, Field(ge=1, description="PDF 起始頁碼")] = 1,
        max_pages: Annotated[int, Field(ge=1, le=12, description="PDF 最多讀取頁數")] = 6,
    ) -> dict[str, Any]:
        """檢索教務處辦事流程、FAQ、制度、表格及選課指引。依適用對象及最新版本核對。"""
        from . import registry_guides

        return registry_guides.search_registry_guides(
            keyword=keyword,
            section=section,
            offset=offset,
            limit=limit,
            attachment_id=attachment_id,
            start_page=start_page,
            max_pages=max_pages,
            disabled=disabled,
        )

    @tool(read=True, world=True, auth_required=False)
    def search_campus_notices(
        source: Annotated[
            Literal["sao", "sao_news", "sao_events", "sao_housing", "important", "business", "data_science"],
            Field(description="學生事務處公告、消息、活動、住宿、大學重要公告、商學院或數據科學學院"),
        ] = "sao",
        keyword: Annotated[str, Field(max_length=120, description="本頁關鍵字")] = "",
        page: Annotated[int, Field(ge=1, le=100, description="公告列表頁碼")] = 1,
        notice_id: Annotated[str, Field(max_length=100, description="同一來源、同頁列表內的公告 ID")] = "",
        interests: Annotated[
            list[Annotated[str, Field(max_length=50)]] | None,
            Field(
                min_length=1,
                max_length=10,
                description="標題至少符合一項，如學院、專業、年級、學位或興趣。僅本機篩選",
            ),
        ] = None,
        category: Annotated[
            Literal[
                "",
                "preview",
                "registration_invitation",
                "registration_closed",
                "retrospective",
                "housing",
                "exam",
                "weather",
            ],
            Field(description="依標題明示用詞篩選，無法據此判定即時狀態"),
        ] = "",
        published_from: Annotated[str, Field(description="發文起日 YYYY-MM-DD，含當日")] = "",
        published_until: Annotated[str, Field(description="發文迄日 YYYY-MM-DD，含當日")] = "",
        exam_programme: Annotated[
            Literal["", "BBA", "MBA"], Field(description="商學院指定公告的考試表類別")
        ] = "",
    ) -> dict[str, Any]:
        """查詢校園及部分學院公開公告和詳情。發佈日不一定是活動日，不據此推斷即時停復課。"""
        from . import campus_notices

        return campus_notices.search_campus_notices(
            source=source,
            keyword=keyword,
            page=page,
            notice_id=notice_id,
            exam_programme=exam_programme,
            interests=interests,
            category=category,
            published_from=published_from,
            published_until=published_until,
        )

    @tool(read=True, world=True, auth_required=False)
    def search_library_resources(
        source: Annotated[
            Literal[
                "databases",
                "trials",
                "open",
                "subject",
                "plagiarism",
                "malahub",
                "equipment",
                "lectures",
                "delivery",
            ],
            Field(description="館購、試用、開放資源、學科服務、查重、文獻港、設備、講座或文獻傳遞"),
        ] = "databases",
        keyword: Annotated[
            str, Field(max_length=120, description="資料庫檢索詞會送至圖書館，服務頁僅在本頁篩選")
        ] = "",
        page: Annotated[int, Field(ge=1, le=100, description="公開目錄頁碼")] = 1,
        limit: Annotated[int, Field(ge=1, le=30, description="回傳上限")] = 20,
    ) -> dict[str, Any]:
        """查詢圖書館公開資源與服務。目錄收錄不代表已獲全文授權。"""
        return library_public.search_library_resources(source=source, keyword=keyword, page=page, limit=limit)
