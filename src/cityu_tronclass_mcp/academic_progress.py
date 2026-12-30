"""Local interpretations of URP records. Never alter a source record or award a degree."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from .errors import AppError

UNDERGRADUATE_HANDBOOK = (
    "https://registry.cityu.edu.mo/wp-content/uploads/sites/5/2026/07/本科生手冊2026年.pdf"
)
GRADUATE_HANDBOOK = "https://gs.cityu.edu.mo/uploads/userfiles/研究生手冊2026年.pdf"
REGISTRY_FAQ = "https://registry.cityu.edu.mo/常見問題-2/"

# Status is about the grade in a single row. It does not resolve repeated
# attempts, programme equivalence, or whether a requirement has been satisfied.
_GRADE_STATUSES = {
    "passed": {
        "a+",
        "a",
        "a-",
        "b+",
        "b",
        "b-",
        "c+",
        "c",
        "c-",
        "d",
        "p",
        "pass",
        "合格",
        "及格",
        "通過",
        "通过",
    },
    "failed": {"f", "o", "t", "af", "np", "fail", "不合格", "不及格", "不通過", "不通过"},
    "transferred": {"ct", "tr", "transfer", "學分轉移", "学分转移", "轉學分", "转学分"},
    "exempt": {"x", "ex", "exempt", "免修", "學科豁免", "学科豁免"},
    "deferred": {"dx", "成績延遲", "成绩延迟"},
    "in_progress": {"ip", "in progress", "在修", "修讀中", "修读中"},
    "inactive": {"w", "wd", "withdrawn", "s", "退學", "退学", "休學", "休学", "退選", "退选"},
}
_STATUS_BY_GRADE = {grade: status for status, grades in _GRADE_STATUSES.items() for grade in grades}
_THESIS = re.compile(r"論文|论文|項目報告|项目报告|thesis|dissertation|project report", re.I)


def grade_status(grade: str, name: str, course_type: str) -> str:
    value = grade.strip().casefold()
    if value in {"", "--", "pending", "待公布", "待公佈"} or any(
        label in value for label in ("尚無成績", "尚无成绩", "暫無成績", "暂无成绩")
    ):
        return "pending"
    # A graduate thesis needs 60%. 'C' alone spans 58-62. The row does
    # not establish the student's degree, exact mark or individual rules.
    if value in {"c", "c-", "d"} and _THESIS.search(f"{name} {course_type}"):
        return "unknown"
    return _STATUS_BY_GRADE.get(value, "unknown")


def _repeated_keys(rows: list[dict[str, Any]]) -> set[str]:
    keys = Counter(row["course_code"].strip().casefold() for row in rows)
    return {
        key
        for key, count in keys.items()
        if count > 1 and key not in {"", "-", "--", "n/a"} and "<redacted>" not in key
    }


def credit_summary(semesters: list[dict[str, Any]]) -> dict[str, Any]:
    """Count disclosed numeric credits once per row, retaining the URP categories."""
    courses = [course for term in semesters for course in term["courses"]]
    repeated = _repeated_keys(courses)
    by_type: dict[str, Counter[str]] = {}
    totals: Counter[str] = Counter()
    for course in courses:
        credits = course["credits"]
        category = by_type.setdefault(course["course_type"], Counter())
        if not isinstance(credits, (int, float)):
            totals["missing_credit_count"] += 1
            category["missing_credit_count"] += 1
            continue
        for bucket in (totals, category):
            bucket["listed_credits"] += credits
            bucket[f"{course['grade_status']}_credits"] += credits
            if course["gpa_included"]:
                bucket["gpa_credits"] += credits
            if course["course_code"].strip().casefold() in repeated:
                bucket["repeated_code_credits"] += credits
    keys = ("listed", "gpa", *_GRADE_STATUSES, "pending", "unknown", "repeated_code")

    def rounded(group: Counter[str]) -> dict[str, float]:
        return {
            "missing_credit_count": group["missing_credit_count"],
            **{key + "_credits": round(group[key + "_credits"], 2) for key in keys},
        }

    return {
        **rounded(totals),
        "repeated_codes": sorted(
            {c["course_code"].strip() for c in courses if c["course_code"].strip().casefold() in repeated}
        ),
        "by_course_type": [{"course_type": kind, **rounded(group)} for kind, group in by_type.items()],
        "graduation_credits": None,
        "basis": (
            "listed_credits 與 total_credits 逐列加總，含未通過、待公布、豁免及同代碼記錄。"
            "passed_credits 僅合計已判定通過的列。CT 轉移及 X 豁免另列，X 不取得學分。"
            "gpa_credits 與 graded_credits 為本地 GPA 分母。repeated_code_credits 包含同代碼的所有列，"
            "不能直接扣除或推定重修替代。研究生論文須另核及格線。分類沿用校方原文，未核定畢業學分。"
        ),
        "rule_sources": [UNDERGRADUATE_HANDBOOK + "#page=16", GRADUATE_HANDBOOK + "#page=19"],
    }


def with_gpa_scenario(
    records: dict[str, Any],
    gpa_scenarios: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Add one local, additive simulation without replacing any historical attempt."""
    if not gpa_scenarios or not records.get("ok", True):
        return records
    if not isinstance(gpa_scenarios, list) or len(gpa_scenarios) > 50:
        raise AppError("invalid_gpa_scenario", "請提供至多 50 項假設成績。")
    additions = []
    for index, row in enumerate(gpa_scenarios):
        error = AppError(
            "invalid_gpa_scenario",
            f"第 {index + 1} 項需提供正數 credits 及 0 至 4 的 grade_points，可選 course_code。",
        )
        if not isinstance(row, dict) or set(row) - {"course_code", "credits", "grade_points"}:
            raise error
        code, credits, points = row.get("course_code", ""), row.get("credits"), row.get("grade_points")
        if (
            not isinstance(code, str)
            or len(code) > 80
            or (code and not code.isprintable())
            or type(credits) not in (int, float)
            or not 0 < credits <= 10000
            or type(points) not in (int, float)
            or not 0 <= points <= 4
        ):
            raise error
        additions.append({"course_code": code.strip(), "credits": credits, "grade_points": points})

    base = [
        {
            "semester": term["semester"],
            "course_code": row["course_code"],
            "credits": row["credits"],
            "grade_points": row["gpa"],
        }
        for term in records["semesters"]
        for row in term["courses"]
        if row["gpa_included"]
    ]
    included = base + additions
    repeated = _repeated_keys(included)
    denominator = math.fsum(row["credits"] for row in included)
    numerator = math.fsum(row["credits"] * row["grade_points"] for row in included)
    return {
        **records,
        "gpa_scenario": {
            "official": False,
            "base_coverage": records.get("coverage"),
            "base_rows": base,
            "assumed_rows": additions,
            "repeated_codes": sorted(
                {r["course_code"] for r in included if r["course_code"].strip().casefold() in repeated}
            ),
            "graded_credits": round(denominator, 2),
            "projected_gpa": round(numerator / denominator, 3),
            "basis": (
                "以已計入的歷史列及所有假設列按學分加權。重複代碼仍逐列計算，不推定重修替代、"
                "科目互認或學分認可。實際結果以校方為準。"
            ),
        },
    }


def payment_evidence(bills: list[dict[str, str]], receipt_count: int) -> dict[str, Any]:
    """Keep receipt presence separate from each bill's own upstream status."""
    labels = {
        "outstanding": {"未繳", "未繳費", "待繳", "待繳費", "未缴", "未缴费", "待缴", "待缴费", "unpaid"},
        "receipt_uploaded": {"已上傳憑證", "已上传凭证", "已上傳繳費憑證", "receipt uploaded"},
        "awaiting_confirmation": {"待確認", "待審核", "待确认", "待审核", "pending confirmation"},
        "paid": {"繳清", "已繳", "已繳費", "已繳清", "缴清", "已缴", "已缴费", "已缴清", "paid"},
        "credited": {"已入帳", "已入账", "已到帳", "已到账", "credited"},
    }
    states = {label: state for state, values in labels.items() for label in values}
    rows = []
    for index, bill in enumerate(bills):
        label = " ".join(bill["status"].split()).casefold()
        state = states.get(label, "unknown")
        if re.fullmatch(
            r"(?:繳費|缴费)(?:截止日|最後日|最后日|到期日|期限|限期)[：:]\s*[0-9./年月日-]+", label
        ):
            state = "deadline_only"
        rows.append({"bill_index": index, "state": state})
    return {
        "rows": rows,
        "receipt_records_present": receipt_count > 0,
        "basis": (
            "bill_index 由 0 起對應 bills。憑證是本次查詢範圍的上傳記錄，不能對應個別項目或證明入帳。"
            "paid 只表示校方標示已繳，credited 需明示入帳。限期、未識別狀態或空清單均不能證明已繳清。"
        ),
    }


def document_guide() -> dict[str, Any]:
    """Separate the Registry's document channels from URP download eligibility."""
    return {
        "source_url": REGISTRY_FAQ,
        "source_sections": [1, 15],
        "application_url": "https://reg.cityu.edu.mo/Integrated_platform/login",
        "paper_transcript": "向教務處申請歷年成績單。先確認校曆正式公布日及所需科目，提前申請可能缺成績。",
        "electronic_transcript": "PDF 經學歷文件申請系統另行申請，先確認收件方接受電子件。",
        "graduation_transcript": "總成績單隨畢業證書發出，請妥善保存原件。",
        "enrollment_certificate": "用於證明學籍，依用途選自助服務機或學歷文件申請系統。",
        "scope": (
            "網上成績單按學期檢查。畢業文件的 downloadable 沿用 URP 的整體下載資格，"
            "未逐份試下載，亦不能據此核定畢業學分。"
        ),
    }


def thesis_milestones(plan: dict[str, Any]) -> dict[str, Any]:
    """Reference verified programme rules without guessing a student's degree or dates."""
    rows = sum(len(table["rows"]) for table in plan["tables"])
    evidence = "rows_present" if rows else ("unverified" if plan["has_plan"] else "no_plan_listed")
    return {
        "source_url": GRADUATE_HANDBOOK + "#page=27",
        "source_pages": [27, 28],
        "scope": "2026 年研究生手冊第五章，全日制。須另核入學版本、學院細則、學位及培養方式。",
        "personal_evidence": evidence,
        "personal_stage": None,
        "defense_eligibility": None,
        "tracks": [
            {
                "track": "masters_thesis",
                "proposal": "入學 14 個月內提交至少 3000 字開題報告，並公開開題答辯。",
                "defense_interval": "開題後 6 個月",
                "pre_review_days_before_defense": 30,
                "sections": ["1.3", "1.5", "1.7"],
            },
            {
                "track": "masters_project",
                "proposal": "入學 14 個月內提交至少 3000 字項目計劃書。",
                "defense_interval": "提交項目計劃書後 3 個月",
                "pre_review_days_before_defense": 30,
                "sections": ["1.3", "1.5", "1.7"],
            },
            {
                "track": "doctoral_thesis",
                "proposal": "入學 17 個月內提交至少 5000 字開題報告，並公開開題答辯。",
                "defense_interval": "開題後 12 個月",
                "pre_review_days_before_defense": 60,
                "sections": ["2.3", "2.5", "2.7"],
            },
        ],
        "verify": [
            "核對導師、研究題目、入學及開題或計劃書提交日期。",
            "確認學院審核小組批准，重大改題須另核。",
            "核實課程全數及格、導師及學院審查、查重和格式審核。",
            "確認正式版本送審、答辯委員會同意及實際答辯安排。",
            "答辯後按結果修訂或重審，核對紙本及電子存檔、學位審議及畢業文件。",
        ],
        "note": "個人計劃行及連結僅供核對。上述間隔不表示個人期限或審批已通過。",
    }


def _academic_year_start(value: str) -> str:
    match = re.fullmatch(r"(20\d{2})(?:\s*[-–—－/／]\s*((?:20)?\d{2}))?", value.strip())
    if not match:
        return ""
    start, end = match.groups()
    if end and end not in (str(int(start) + 1), str(int(start) + 1)[-2:]):
        return ""
    return start


def with_term_checklist(
    evaluations: dict[str, Any],
    urp_svc: Any,
    disabled: frozenset[str],
    *,
    academic_year: str,
    track: str,
    calendar_loader: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Attach a source-scoped checklist, never copying a full academic record."""
    if not evaluations.get("ok", True):
        return evaluations
    if academic_year.strip() and not _academic_year_start(academic_year):
        raise AppError("invalid_academic_year", "請使用學年起始年或相鄰年份，如 2026 或 2026-2027。")
    coverage: dict[str, dict[str, Any]] = {}

    def read(name: str, load: Callable[[], dict[str, Any]]) -> dict[str, Any] | None:
        if name in disabled or name == "read_academic_calendar" and "list_academic_calendars" in disabled:
            coverage[name] = {"status": "disabled"}
            return None
        try:
            value = load()
            if not value.get("ok", True):
                coverage[name] = {"status": "failed", "code": "source_error"}
                return None
        except AppError as exc:
            if exc.code == "session_changed":
                raise
            coverage[name] = {"status": "failed", "code": exc.code}
            return None
        except OSError:
            coverage[name] = {"status": "failed", "code": "io_error"}
            return None
        coverage[name] = {"status": "read", "fetched_at": value.get("fetched_at")}
        if value.get("truncated") or value.get("coverage", {}).get("complete") is False:
            coverage[name]["status"] = "partial"
            coverage[name]["coverage"] = value.get("coverage")
        return value

    timeline = read(
        "read_academic_calendar", lambda: calendar_loader(academic_year=academic_year, track=track)
    )
    selected_year = timeline["calendar"]["academic_year"] if timeline else academic_year
    year = _academic_year_start(selected_year)
    checklist: dict[str, Any] = {
        "academic_year": selected_year,
        "track": track,
        "coverage": coverage,
        "evaluation_history_available": evaluations["history_available"],
        "expired_evaluations_available": evaluations.get("expired_available"),
        "actions": [
            "先查可填清單的 end_at，缺日期時回到 URP「我的問卷」核實。提交情況需另核本人回執。",
            "依所屬課程核對校曆公布日、緩考、成績待定記錄及學籍限制。",
            "正式成績齊備後，依接收單位要求選擇學歷文件。",
        ],
        "documents": document_guide(),
        "scope": (
            "問卷只涵蓋當前可填及校方啟用的逾期清單，不能從空清單或計劃狀態推斷個人完成情況。"
            "成績與學籍按學年聯看，未將個人科目、問卷、特定日曆段次或緩考自動配對。"
            "請核實適用校曆及課程，正式出分以校方為準。"
        ),
    }
    if timeline:
        checklist["calendar"] = {
            "source": timeline["calendar"],
            "revision": timeline.get("printed_revision"),
            "pdf_cached_at": timeline.get("pdf_cached_at"),
            "events": [
                {**event, "deferred_exam": "緩考" in event["title"]}
                for event in timeline["events"]
                if event["event_type"] in {"grades", "evaluation"}
            ],
            "coverage": timeline["coverage"],
            "needs_visual_review": timeline.get("needs_visual_review", False),
        }
    if not year:
        # A failed calendar with no requested year must not broaden the
        # query to all historical marks or registration records.
        for name in ("get_academic_records", "get_student_status"):
            coverage[name] = {"status": "disabled" if name in disabled else "year_unknown"}
    else:
        records = read("get_academic_records", lambda: urp_svc.get_academic_records())
        if records:
            terms = [
                term
                for term in records["semesters"]
                if (match := re.search(r"(?<!\d)20\d{2}(?!\d)", term["semester"])) and match[0] == year
            ]
            review_rows = [
                {
                    "semester": term["semester"],
                    "course_code": row["course_code"],
                    "course_name": row["course_name"],
                    "grade_status": row["grade_status"],
                }
                for term in terms
                for row in term["courses"]
                if row["grade_status"] in ("pending", "deferred", "in_progress", "unknown")
            ]
            checklist["grades"] = {
                "matched_semesters": [term["semester"] for term in terms],
                "awaiting_results": [r for r in review_rows if r["grade_status"] != "unknown"],
                "needs_review": [r for r in review_rows if r["grade_status"] == "unknown"],
            }
        status = read("get_student_status", lambda: urp_svc.get_student_status())
        if status:
            transcript = status["transcript"]
            checklist["registration"] = [
                {"semester": row["semester"], "registration_status": row.get("registration_status")}
                for row in status["registration"]["records"]
                if str(row["academic_year"]) == year
            ]
            checklist["transcripts"] = [
                {
                    key: row.get(key)
                    for key in ("semester", "can_download_transcript", "download_status", "open_date")
                }
                for row in transcript["transcripts"]
                if str(row["academic_year"]) == year
            ]
            checklist["survey_warning_any_year"] = transcript["pending_survey_warning"]
            checklist["view_limited_semesters"] = [
                row["semester"]
                for row in transcript["score_view_limited_semesters"]
                if str(row["academic_year"]) == year
            ]
    return {**evaluations, "term_checklist": checklist}


def with_course_candidates(records: dict[str, Any], tc: Any, disabled: frozenset[str]) -> dict[str, Any]:
    """Find candidate teaching sections without moving grades to a TronClass course."""
    from .course_matching import course_title_key, normalize_course

    if not records.get("ok", True):
        return records
    source: dict[str, Any] = {"source": "list_courses"}
    result = {**records, "course_reconciliation": source}
    if "list_courses" in disabled:
        source["status"] = "disabled"
        return result
    try:
        data = tc.list_courses(status="all")
    except AppError as exc:
        if exc.code == "session_changed":
            raise
        source.update(status="failed", code=exc.code)
        return result
    if not isinstance(data, dict) or not data.get("ok", True) or not isinstance(data.get("courses"), list):
        source.update(status="failed", code="course_list_unavailable")
        return result

    # Limit candidates by the term and title first. A substring match across
    # years is ambiguous even when all codes in a single year are unique.
    index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    skipped = 0
    for raw in data["courses"]:
        course = normalize_course(raw) if isinstance(raw, dict) else None
        if (
            not course
            or not course["urp_semester_code"]
            or not course["course_code"]
            or not course["name"]
            or (course["role"] and course["role"].casefold() not in {"student", "learner", "學生", "学生"})
        ):
            skipped += 1
            continue
        key = (course["semester_code"], course_title_key(course["name"]))
        index.setdefault(key, []).append(course)

    totals: Counter[str] = Counter()
    semesters = []
    for term in records["semesters"]:
        label = "".join(term["semester"].split())
        match = re.fullmatch(r"(20\d\d)[/／-](20\d\d)(?:[學学]年度?)?第([一二12])[學学]期", label)
        semester_code = ""
        if match and int(match[2]) == int(match[1]) + 1:
            number = {"一": "1", "二": "2"}.get(match[3], match[3])
            semester_code = f"{match[1]}-{number}"
        rows = []
        for row in term["courses"]:
            code = row["course_code"].strip().upper()
            key = (semester_code, course_title_key(row["course_name"]))
            usable = bool(key[1] and re.fullmatch(r"[A-Z0-9]{6}", code))
            candidates = [
                {
                    "course_id": item["course_id"],
                    "course_code": item["course_code"],
                    "semester_code": item["semester_code"],
                    "name": item["name"],
                }
                for item in index.get(key, [])
                if usable and code in item["course_code"].upper()
            ]
            if not semester_code:
                state = "term_unverified"
            elif not usable:
                state = "insufficient_evidence"
            elif not candidates:
                state = "unmatched"
            else:
                state = "candidate" if len(candidates) == 1 else "ambiguous"
            totals[state] += 1
            rows.append({**row, "course_match": state, "course_candidates": candidates})
        semesters.append({**term, "courses": rows})
    source.update(
        status=(
            "read"
            if data.get("complete") is True and not skipped and not records.get("truncated")
            else "partial"
        ),
        fetched_at=data.get("fetched_at"),
        course_count=len(data["courses"]),
        skipped_course_count=skipped,
        row_counts=dict(totals),
        basis=(
            "僅列同學期、課名主部吻合且班次碼包含六位科目碼的候選。"
            "未驗證編碼規則、任課教師及重修替代。單一候選也不確認班次，不改動原始成績。"
        ),
    )
    return {**result, "semesters": semesters}
