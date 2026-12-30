"""Request timings scoped to one source of a course comparison.

No logging or persistent state. Only bounded numeric summaries and fixed labels
leave this module. Never record URLs, parameters, bodies or exception messages.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import isfinite
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

import httpx

from .config import IDENTITY_HOST, TRONCLASS_HOST, URP_HOST


def requested_delay(header: str) -> float | None:
    """Respect a server's requested wait. An unusable delay means no automatic retry."""
    if not header.strip():
        return None
    try:
        seconds = float(header)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(header)
            if retry_at.tzinfo is None:
                return float("inf")
            return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())
        except (ValueError, TypeError, OverflowError, IndexError):
            return float("inf")
    return seconds if isfinite(seconds) and seconds >= 0 else float("inf")


def request_stage(url: str) -> str:
    """Map private requests to a fixed vocabulary, never to the actual path."""
    try:
        target = urlsplit(str(url))
        host, path = target.hostname, target.path.casefold()
    except ValueError:
        return "other"
    if host == TRONCLASS_HOST:
        if path.endswith("/permissions"):
            return "app_permissions"
        if path == "/user/index":
            return "app_index"
        if path == "/api/my-courses":
            return "courses"
        return "tronclass"
    if host == IDENTITY_HOST:
        return "identity"
    if host == URP_HOST:
        if path.endswith("/outerstudweeklyschedule.aspx"):
            return "timetable"
        if path.endswith("/studentclasslist"):
            return "selection"
        return "urp"
    return "other"


@dataclass(slots=True)
class ReadTiming:
    requests: int = 0
    attempts: int = 0
    retries: int = 0
    timeouts: int = 0
    rate_wait: float = 0.0
    backoff: float = 0.0
    transport: float = 0.0
    retry_exhausted: bool = False
    last_problem: str = ""
    problem_request: int = 0
    problem_stage: str = ""
    slowest: float = 0.0
    slowest_request: int = 0
    slowest_stage: str = ""

    def record_attempt(self, duration: float, stage: str, problem: str = "") -> None:
        self.transport += duration
        if problem:
            self.last_problem = problem
            self.problem_request = self.requests
            self.problem_stage = stage
        if duration > self.slowest or not self.slowest_request:
            self.slowest = duration
            self.slowest_request = self.requests
            self.slowest_stage = stage

    def summary(self, elapsed: float) -> dict[str, Any]:
        result: dict[str, Any] = {
            "elapsed_ms": round(elapsed * 1000),
            "requests": self.requests,
            "attempts": self.attempts,
            "retries": self.retries,
            "timeouts": self.timeouts,
            "rate_wait_ms": round(self.rate_wait * 1000),
            "backoff_ms": round(self.backoff * 1000),
            "transport_ms": round(self.transport * 1000),
            "retry_window_exhausted": self.retry_exhausted,
        }
        if self.last_problem:
            result.update(
                last_problem=self.last_problem,
                problem_request=self.problem_request,
                problem_stage=self.problem_stage,
            )
        if self.slowest_request:
            result.update(
                slowest_attempt_ms=round(self.slowest * 1000),
                slowest_request=self.slowest_request,
                slowest_stage=self.slowest_stage,
            )
        return result


current_read: ContextVar[ReadTiming | None] = ContextVar("course_comparison_read", default=None)


@contextmanager
def observe_read(info: dict[str, Any]) -> Iterator[None]:
    timing = ReadTiming()
    token = current_read.set(timing)
    start = monotonic()
    try:
        yield
    finally:
        current_read.reset(token)
        info["timing"] = timing.summary(monotonic() - start)


def retry_timeout(original: httpx.Timeout, remaining: float) -> httpx.Timeout:
    """Never lengthen a client's existing per-phase timeout."""
    return httpx.Timeout(
        **{
            phase: min(value, remaining) if value is not None else remaining
            for phase, value in original.as_dict().items()
        }
    )


def failure_kind(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(exc, httpx.ReadTimeout):
        return "read_timeout"
    if isinstance(exc, httpx.WriteTimeout):
        return "write_timeout"
    if isinstance(exc, httpx.PoolTimeout):
        return "pool_timeout"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connect_error"
    return "transport_error"
