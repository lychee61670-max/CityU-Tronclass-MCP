"""Native TronClass attendance calculation and safe record formatting."""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

from .privacy import html_to_plain_text, scrub_sensitive_fields

ATTENDANCE_STATUS_LABELS = {
    "on_call_fine": "出勤",
    "on_call_arrive_late": "遲到",
    "on_call_leave_early": "早退",
    "on_call_arrive_late_leave_early": "遲到並早退",
    "on_personal_leave": "事假",
    "on_public_leave": "公假",
    "on_sick_leave": "病假",
    "on_physiological_leave": "生理假",
    "on_funeral_leave": "喪假",
    "on_mental_health_leave": "心理健康假",
    "absent": "缺勤",
}

STUDENT_ATTENDANCE_STATUS_LABELS = {
    "on_call": "出勤",
    "on_leave": "請假",
    "absent": "缺勤",
}

ATTENDANCE_SAFE_RECORD_FIELDS = (
    "rollcall_id",
    "student_rollcall_id",
    "title",
    "rollcall_time",
    "rollcall_status",
    "status",
    "student_status",
    "student_status_detail",
    "scored",
    "type",
    "source",
    "is_expired",
)

ATTENDANCE_RULE_FIELDS = (
    "on_personal_leave_as_absence",
    "on_sick_leave_as_absence",
    "arrive_late_as_absence",
    "leave_early_as_absence",
    "late_combine_early_as_absence",
    "score_method",
    "score_percentage",
    "auto_scoring",
    "auto_scoring_basis",
    "max_absence_times",
    "punish_score_on_absence",
    "announce_score_time",
)


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y"}
    return bool(value)


def _as_nonnegative_int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and math.isfinite(value):
        return max(0, int(value))
    if isinstance(value, str):
        try:
            parsed = float(value.strip())
        except (ValueError, OverflowError):
            return 0
        if not math.isfinite(parsed):
            return 0
        return max(0, int(parsed))
    return 0


def _optional_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _positive_threshold(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and parsed > 0 else None


def sanitize_attendance_record(item: Any) -> dict[str, Any]:
    """Return only whitelisted attendance fields, with labels and a `counted` alias."""
    if not isinstance(item, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for key in ATTENDANCE_SAFE_RECORD_FIELDS:
        if key not in item:
            continue
        value = scrub_sensitive_fields(item[key])
        if isinstance(value, str):
            value = html_to_plain_text(value, max_chars=500)
        cleaned[key] = value

    scored = _as_bool(cleaned.get("scored", False))
    cleaned["scored"] = scored
    cleaned["counted"] = scored

    status = cleaned.get("status")
    if isinstance(status, str):
        cleaned["status_label"] = ATTENDANCE_STATUS_LABELS.get(status.strip().lower(), status)

    student_status = cleaned.get("student_status")
    if isinstance(student_status, str):
        cleaned["student_status_label"] = STUDENT_ATTENDANCE_STATUS_LABELS.get(
            student_status.strip().lower(), student_status
        )
    return cleaned


def _absent_bonus(counts_by_status: Counter[str], setting: dict[str, Any]) -> int:
    """Replicate CityU TronClass's native `absent_bonus` threshold calculation."""
    bonus = 0
    personal_threshold = _positive_threshold(setting.get("on_personal_leave_as_absence"))
    if personal_threshold is not None:
        bonus += math.floor(counts_by_status.get("on_personal_leave", 0) / personal_threshold)

    sick_threshold = _positive_threshold(setting.get("on_sick_leave_as_absence"))
    if sick_threshold is not None:
        bonus += math.floor(counts_by_status.get("on_sick_leave", 0) / sick_threshold)

    arrive_late_threshold = _positive_threshold(setting.get("arrive_late_as_absence"))
    if arrive_late_threshold is not None:
        bonus += math.floor(counts_by_status.get("on_call_arrive_late", 0) / arrive_late_threshold)

    leave_early_threshold = _positive_threshold(setting.get("leave_early_as_absence"))
    if leave_early_threshold is not None:
        bonus += math.floor(counts_by_status.get("on_call_leave_early", 0) / leave_early_threshold)

    both_count = counts_by_status.get("on_call_arrive_late_leave_early", 0)
    if both_count and (arrive_late_threshold is not None or leave_early_threshold is not None):
        both_threshold = min(
            arrive_late_threshold if arrive_late_threshold is not None else 9999,
            leave_early_threshold if leave_early_threshold is not None else 9999,
        )
        bonus += math.floor(both_count / both_threshold)

    combined_threshold = _positive_threshold(setting.get("late_combine_early_as_absence"))
    if combined_threshold is not None:
        combined_count = (
            counts_by_status.get("on_call_arrive_late", 0)
            + counts_by_status.get("on_call_leave_early", 0)
            + both_count
        )
        bonus += math.floor(combined_count / combined_threshold)
    return bonus


def _effective_student_status(record: dict[str, Any]) -> str | None:
    """Derive one scored record's student-status group without aggregate fallback."""
    raw_student_status = record.get("student_status")
    if isinstance(raw_student_status, str):
        student_status = raw_student_status.strip()
        if student_status:
            canonical = student_status.lower()
            if canonical in STUDENT_ATTENDANCE_STATUS_LABELS:
                return canonical
            return student_status

    raw_status = record.get("status")
    if not isinstance(raw_status, str):
        return None
    status = raw_status.strip().lower()
    if not status:
        return None
    if status == "absent":
        return "absent"
    if status.startswith("on_call"):
        return "on_call"
    if status.startswith("on_"):
        return "on_leave"
    return None


def build_course_attendance(
    score: Any,
    setting: Any,
    records: Any,
    *,
    include_records: bool = True,
) -> dict[str, Any]:
    """Build attendance output using TronClass's exact CityU native calculation."""
    score_dict = score if isinstance(score, dict) else {}
    setting_dict = setting if isinstance(setting, dict) else {}
    raw_records = records if isinstance(records, list) else []

    cleaned_records = [
        record
        for record in (sanitize_attendance_record(item) for item in raw_records)
        if record
    ]
    cleaned_records.sort(
        key=lambda record: (
            str(record.get("rollcall_time") or ""),
            _as_nonnegative_int(record.get("rollcall_id")),
        )
    )

    scored_records = [record for record in cleaned_records if record.get("counted")]
    status_counts: Counter[str] = Counter()
    for record in scored_records:
        raw_status = record.get("status")
        if not raw_status:
            continue
        status = str(raw_status).strip()
        if not status:
            continue
        canonical = status.lower()
        status_counts[canonical if canonical in ATTENDANCE_STATUS_LABELS else status] += 1
    group_counts: Counter[str] = Counter()
    for record in scored_records:
        group = _effective_student_status(record)
        if group:
            group_counts[group] += 1

    by_status = {
        key: int(status_counts.get(key, 0))
        for key in ATTENDANCE_STATUS_LABELS
    }
    for key, value in status_counts.items():
        if key not in by_status:
            by_status[key] = int(value)

    by_student_status = {
        key: int(group_counts.get(key, 0))
        for key in STUDENT_ATTENDANCE_STATUS_LABELS
    }
    for key, value in group_counts.items():
        if key not in by_student_status:
            by_student_status[key] = int(value)

    absent_count = int(group_counts.get("absent", 0))
    on_call_count = int(group_counts.get("on_call", 0))
    on_leave_count = int(group_counts.get("on_leave", 0))
    by_student_status["on_call"] = on_call_count
    by_student_status["on_leave"] = on_leave_count
    by_student_status["absent"] = absent_count
    absent_bonus = _absent_bonus(status_counts, setting_dict)

    rollcall_count = _as_nonnegative_int(score_dict.get("rollcall_count"))
    if rollcall_count > 0:
        denominator = rollcall_count
        denominator_source = "rollcall_score.rollcall_count"
    else:
        denominator = len(scored_records)
        denominator_source = "scored_records"

    effective_absent_count = absent_count + absent_bonus
    raw_rate = (
        0.0
        if denominator == 0
        else max(0, denominator - effective_absent_count) / denominator * 100
    )
    attendance_rate = float(f"{raw_rate:.1f}")
    scored_record_count = len(scored_records)
    total_record_count = len(cleaned_records)

    rules = {
        field: scrub_sensitive_fields(setting_dict.get(field))
        for field in ATTENDANCE_RULE_FIELDS
        if field in setting_dict
    }
    personal_leave_threshold = _positive_threshold(
        setting_dict.get("on_personal_leave_as_absence")
    )
    sick_leave_threshold = _positive_threshold(
        setting_dict.get("on_sick_leave_as_absence")
    )
    rules["leave_considered_as_absence"] = (
        personal_leave_threshold is not None or sick_leave_threshold is not None
    )
    rules["denominator_source"] = denominator_source

    score_summary = {
        "scored": _as_bool(score_dict.get("scored")),
        "rollcall_count": rollcall_count,
        "rollcall_times": _as_nonnegative_int(score_dict.get("rollcall_times")),
        "last_rollcall_time": scrub_sensitive_fields(score_dict.get("last_rollcall_time")),
        "raw_score": scrub_sensitive_fields(score_dict.get("score")),
        "grade_weight_percentage": _optional_float(score_dict.get("score_percentage")),
        "score_method": scrub_sensitive_fields(setting_dict.get("score_method")),
    }

    if denominator == 0:
        calculation_note = "目前沒有可計算的出席分母，依 TronClass 原生公式出席率為 0.0%。"
    elif scored_record_count == 0:
        calculation_note = (
            "TronClass 尚無計入出席率的點名紀錄；依原生公式以 rollcall-score.rollcall_count "
            f"（{denominator}）作分母，因此顯示 100.0%。"
        )
    elif scored_record_count != denominator:
        calculation_note = (
            f"依 TronClass 原生公式以 rollcall-score.rollcall_count（{denominator}）作分母；"
            f"目前計入出席率的點名紀錄共 {scored_record_count} 筆。"
        )
    else:
        calculation_note = "依 TronClass 原生出席率公式計算（僅計入 scored=true 的紀錄）。"

    result: dict[str, Any] = {
        "attendance_rate": attendance_rate,
        "attendance_rate_display": f"{attendance_rate:.1f}%",
        "denominator": denominator,
        "denominator_source": denominator_source,
        "scored_record_count": scored_record_count,
        "unscored_record_count": total_record_count - scored_record_count,
        "total_record_count": total_record_count,
        "absent_count": absent_count,
        "absent_bonus": absent_bonus,
        "effective_absent_count": effective_absent_count,
        "counts": {
            "by_student_status": by_student_status,
            "by_status": by_status,
        },
        "rules": rules,
        "score_summary": score_summary,
        "calculation_note": calculation_note,
    }
    if include_records:
        result["records"] = cleaned_records
    else:
        result["records_omitted"] = True
    return result
