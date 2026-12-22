"""Single-use, parameter-bound confirmation tokens for write tools."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from typing import Any

from .errors import AppError

DEFAULT_CONFIRMATION_TTL_SECONDS = 300.0
MAX_PENDING_CONFIRMATIONS = 64


def _fingerprint(action: str, payload: str) -> str:
    return hashlib.sha256(
        f"{action}\0{payload}".encode("utf-8", errors="surrogatepass")
    ).hexdigest()


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", errors="surrogatepass")).hexdigest()


class ConfirmationStore:
    """Issue one-time review tokens bound to an action and exact parameter fingerprint."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_CONFIRMATION_TTL_SECONDS,
        max_pending: int = MAX_PENDING_CONFIRMATIONS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self.max_pending = max(1, int(max_pending))
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens: dict[str, tuple[str, str, str, float]] = {}

    def _prune_locked(self, now: float) -> None:
        expired = [
            digest
            for digest, (_action, _precheck, _fp, expires) in self._tokens.items()
            if expires <= now
        ]
        for digest in expired:
            self._tokens.pop(digest, None)

    def issue(
        self,
        action: str,
        payload: str,
        *,
        precheck_payload: str | None = None,
    ) -> dict[str, Any]:
        now = self._clock()
        token = secrets.token_urlsafe(32)
        digest = _token_digest(token)
        expires = now + self.ttl_seconds
        fp = _fingerprint(action, payload)
        precheck_fp = (
            _fingerprint(action, precheck_payload)
            if precheck_payload is not None
            else ""
        )
        with self._lock:
            self._prune_locked(now)
            # Repeating the exact same preview refreshes its slot instead of
            # exhausting the per-action quota with duplicate tokens.
            for existing_digest, stored in list(self._tokens.items()):
                stored_action, _stored_precheck, stored_fp, _expires = stored
                if stored_action == action and secrets.compare_digest(stored_fp, fp):
                    self._tokens.pop(existing_digest, None)
            action_pending = sum(
                1 for stored in self._tokens.values() if stored[0] == action
            )
            if action_pending >= self.max_pending:
                raise AppError(
                    "confirmation_limit_exceeded",
                    "此類操作待確認的預覽過多，請完成確認或稍候過期後再試。",
                    hint="請先完成目前同類型的待確認操作，或等待既有預覽令牌過期後再重試。",
                )
            self._tokens[digest] = (
                action,
                precheck_fp,
                fp,
                expires,
            )
        return {
            "confirmation_token": token,
            "expires_at": int(expires),
            "expires_in_seconds": int(self.ttl_seconds),
        }

    def ensure_present(
        self,
        token: str,
        action: str,
        *,
        precheck_payload: str | None = None,
    ) -> None:
        """Validate a token without consuming it or mutating store state."""
        cleaned = str(token or "").strip()
        if not cleaned:
            raise AppError(
                "confirmation_required",
                "此操作需要先完成預覽並提供 confirmation_token。",
                hint="請先呼叫對應的 preview 工具，向使用者確認內容後，再以回傳的 confirmation_token 提交。",
            )
        digest = _token_digest(cleaned)
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            stored = self._tokens.get(digest)
        if stored is None:
            raise AppError(
                "confirmation_invalid",
                "確認令牌無效、已使用或已過期。",
                hint="請重新呼叫對應的 preview 工具並取得新的 confirmation_token。",
            )
        stored_action, stored_precheck, _stored_fp, _expires = stored
        if not secrets.compare_digest(stored_action, action):
            raise AppError(
                "confirmation_mismatch",
                "確認令牌與本次操作不一致。",
                hint="請重新呼叫對應的 preview 工具並取得新的 confirmation_token。",
            )
        if precheck_payload is not None:
            expected_precheck = _fingerprint(action, precheck_payload)
            if not stored_precheck or not secrets.compare_digest(stored_precheck, expected_precheck):
                raise AppError(
                    "confirmation_mismatch",
                    "確認令牌與本次提交的參數或登入狀態不一致。",
                    hint="請使用與預覽對應的參數，或重新預覽後再確認。",
                )

    def consume(self, token: str, action: str, payload: str) -> None:
        cleaned = str(token or "").strip()
        if not cleaned:
            raise AppError(
                "confirmation_required",
                "此操作需要先完成預覽並提供 confirmation_token。",
                hint="請先呼叫對應的 preview 工具，向使用者確認內容後，再以回傳的 confirmation_token 提交。",
            )
        digest = _token_digest(cleaned)
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            stored = self._tokens.get(digest)
            if stored is None:
                raise AppError(
                    "confirmation_invalid",
                    "確認令牌無效、已使用或已過期。",
                    hint="請重新呼叫對應的 preview 工具並取得新的 confirmation_token。",
                )
            stored_action, _stored_precheck, stored_fp, _expires = stored
            if not secrets.compare_digest(stored_action, action) or not secrets.compare_digest(
                stored_fp, _fingerprint(action, payload)
            ):
                raise AppError(
                    "confirmation_mismatch",
                    "確認令牌與本次提交的參數或登入狀態不一致。",
                    hint="請使用與預覽對應的參數，或重新預覽後再確認。",
                )
            # Only consume the token after every binding check succeeds; a
            # mismatched attempt must not destroy a still-valid confirmation.
            self._tokens.pop(digest, None)
