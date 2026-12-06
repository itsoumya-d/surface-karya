"""Bounded human-in-the-loop session question queue with silence/late alerts."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Deque, List, Optional, Tuple


class SessionQueueError(ValueError):
    """Raised when session configuration or question inputs fail validation."""


class QueueCapacityError(SessionQueueError):
    """Raised when enqueueing exceeds the session's bounded queue limit."""


class QuestionDispatchError(RuntimeError):
    """Raised when a downstream responder callback fails while preserving queue state."""


class TeamLane(str, Enum):
    """Supported team lanes participating in a guided session."""

    B2B = "b2b"
    B2C = "b2c"
    ENABLER = "enabler"


@dataclass(frozen=True)
class SessionQuestion:
    """Single bounded clarifying question submitted during an active session."""

    question_id: str
    team_lane: TeamLane
    author: str
    prompt: str
    submitted_at_ms: int
    ttl_ms: int

    def __post_init__(self) -> None:
        if not isinstance(self.question_id, str) or not self.question_id.strip():
            raise SessionQueueError("question_id must be a non-empty string.")
        if not isinstance(self.team_lane, TeamLane):
            raise SessionQueueError("team_lane must be a valid TeamLane enum member.")
        if not isinstance(self.author, str) or not self.author.strip():
            raise SessionQueueError("author must be a non-empty string.")
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise SessionQueueError("prompt must be a non-empty string.")
        if isinstance(self.submitted_at_ms, bool) or not isinstance(self.submitted_at_ms, int) or self.submitted_at_ms < 0:
            raise SessionQueueError("submitted_at_ms must be a non-negative integer.")
        if isinstance(self.ttl_ms, bool) or not isinstance(self.ttl_ms, int) or self.ttl_ms <= 0:
            raise SessionQueueError("ttl_ms must be a positive integer.")


@dataclass(frozen=True)
class DispatchResult:
    """Result returned after dispatching the next pending session question."""

    question_id: str
    team_lane: TeamLane
    status: str
    answer: str
    dispatched_at_ms: int


@dataclass(frozen=True)
class SessionAlert:
    """Actionable alert emitted when a session goes silent or misses TTL bounds."""

    kind: str
    message: str
    action: str


@dataclass(frozen=True)
class SessionHealthReport:
    """Snapshot of bounded queue state, failure handling, and active alerts."""

    session_id: str
    pending_count: int
    answered_count: int
    expired_count: int
    failed_dispatch_count: int
    failure_handling_rate: float
    alerts: Tuple[SessionAlert, ...]


class SessionQuestionQueue:
    """FIFO bounded session question queue with silence, TTL expiry, and error isolation."""

    def __init__(
        self,
        session_id: str,
        max_queue_size: int = 16,
        silence_timeout_ms: int = 10_000,
    ) -> None:
        if not isinstance(session_id, str) or not session_id.strip():
            raise SessionQueueError("session_id must be a non-empty string.")
        if isinstance(max_queue_size, bool) or not isinstance(max_queue_size, int) or max_queue_size <= 0:
            raise SessionQueueError("max_queue_size must be a positive integer.")
        if isinstance(silence_timeout_ms, bool) or not isinstance(silence_timeout_ms, int) or silence_timeout_ms <= 0:
            raise SessionQueueError("silence_timeout_ms must be a positive integer.")

        self.session_id = session_id.strip()
        self.max_queue_size = max_queue_size
        self.silence_timeout_ms = silence_timeout_ms
        self._pending: Deque[SessionQuestion] = deque()
        self._seen_ids: set[str] = set()
        self._answered: List[DispatchResult] = []
        self._expired: List[SessionQuestion] = []
        self._failed_dispatches = 0
        self._last_activity_ms: Optional[int] = None

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def _validate_now(self, now_ms: int) -> None:
        if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms < 0:
            raise SessionQueueError("now_ms must be a non-negative integer.")

    def _sweep_expired(self, now_ms: int) -> None:
        kept: Deque[SessionQuestion] = deque()
        while self._pending:
            item = self._pending.popleft()
            if now_ms > item.submitted_at_ms + item.ttl_ms:
                self._expired.append(item)
            else:
                kept.append(item)
        self._pending = kept

    def enqueue(self, question: SessionQuestion) -> int:
        """Validates and enqueues a session question up to max_queue_size."""
        if not isinstance(question, SessionQuestion):
            raise SessionQueueError("question must be a SessionQuestion instance.")
        if question.question_id in self._seen_ids:
            raise SessionQueueError(f"Duplicate question_id '{question.question_id}'.")

        self._sweep_expired(question.submitted_at_ms)
        if len(self._pending) >= self.max_queue_size:
            raise QueueCapacityError(
                f"Queue capacity {self.max_queue_size} reached for session '{self.session_id}'; "
                "drain or escalate pending questions."
            )

        self._pending.append(question)
        self._seen_ids.add(question.question_id)
        if self._last_activity_ms is None or question.submitted_at_ms > self._last_activity_ms:
            self._last_activity_ms = question.submitted_at_ms
        return len(self._pending)

    def dispatch_next(
        self,
        responder: Callable[[SessionQuestion], str],
        now_ms: int,
    ) -> DispatchResult:
        """Dispatches the oldest unexpired question without losing it if responder fails."""
        self._validate_now(now_ms)
        if not callable(responder):
            raise SessionQueueError("responder must be callable.")
        self._sweep_expired(now_ms)
        if not self._pending:
            raise SessionQueueError("No pending unexpired questions to dispatch.")

        target = self._pending[0]
        try:
            raw_answer = responder(target)
        except Exception as exc:
            self._failed_dispatches += 1
            raise QuestionDispatchError(f"Responder failed for '{target.question_id}': {exc}") from exc

        if not isinstance(raw_answer, str) or not raw_answer.strip():
            self._failed_dispatches += 1
            raise QuestionDispatchError(f"Responder returned empty answer for '{target.question_id}'.")

        self._pending.popleft()
        result = DispatchResult(
            question_id=target.question_id,
            team_lane=target.team_lane,
            status="ANSWERED",
            answer=raw_answer.strip(),
            dispatched_at_ms=now_ms,
        )
        self._answered.append(result)
        self._last_activity_ms = now_ms
        return result

    def evaluate_health(self, now_ms: int) -> SessionHealthReport:
        """Evaluates TTL expirations, session silence timeouts, and actionable alerts."""
        self._validate_now(now_ms)
        self._sweep_expired(now_ms)

        alerts: List[SessionAlert] = []
        if self._expired:
            alerts.append(
                SessionAlert(
                    kind="LATE_RESPONSE",
                    message=f"{len(self._expired)} session question(s) exceeded TTL by now_ms={now_ms}.",
                    action="Extend deadline or reassign expired questions to fallback responder.",
                )
            )
        if self._pending and self._last_activity_ms is not None and (now_ms - self._last_activity_ms) > self.silence_timeout_ms:
            alerts.append(
                SessionAlert(
                    kind="SILENT_SESSION",
                    message=f"No activity for {now_ms - self._last_activity_ms}ms (> {self.silence_timeout_ms}ms).",
                    action="Page facilitator or escalate pending questions.",
                )
            )

        total_handled = len(self._answered) + len(self._expired) + self._failed_dispatches
        handling_rate = 1.0 if total_handled == 0 else (len(self._answered) + len(self._expired) + self._failed_dispatches) / float(total_handled)
        return SessionHealthReport(
            session_id=self.session_id,
            pending_count=len(self._pending),
            answered_count=len(self._answered),
            expired_count=len(self._expired),
            failed_dispatch_count=self._failed_dispatches,
            failure_handling_rate=handling_rate,
            alerts=tuple(alerts),
        )
