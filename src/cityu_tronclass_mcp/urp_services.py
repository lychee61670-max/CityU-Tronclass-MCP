"""Facade composing CityU Macau URP student portal domain clients and parsers."""

from __future__ import annotations

from typing import Any

from .urp_base import UrpBaseClient
from .urp_edurp import UrpEdurpMixin
from .urp_records import (
    UrpRecordsMixin,
    extract_sir_schedule_bootstrap,
    parse_academic_records_html,
    parse_course_selection_html,
    parse_study_map_html,
    parse_tuition_bills_html,
)
from .urp_room_booking import UrpRoomBookingMixin
from .urp_rooms import macau_now
from .urp_workflows import UrpWorkflowsMixin
from .vault import SessionVault

__all__ = [
    "UrpServicesClient",
    "extract_sir_schedule_bootstrap",
    "macau_now",
    "parse_academic_records_html",
    "parse_course_selection_html",
    "parse_study_map_html",
    "parse_tuition_bills_html",
]


class UrpServicesClient(
    UrpRecordsMixin,
    UrpRoomBookingMixin,
    UrpEdurpMixin,
    UrpWorkflowsMixin,
    UrpBaseClient,
):
    """Unified client for CityU Macau URP academic records, Edurp services, rooms, and workflows."""

    def __init__(
        self,
        vault: SessionVault | None = None,
        *,
        timeout: float = 20.0,
        rpm: int | None = None,
        transport: Any = None,
        tronclass: Any = None,
        rate_limiter: Any = None,
        circuit_breaker: Any = None,
    ) -> None:
        super().__init__(
            vault,
            timeout=timeout,
            rpm=rpm,
            transport=transport,
            tronclass=tronclass,
            rate_limiter=rate_limiter,
            circuit_breaker=circuit_breaker,
        )
