"""Circuit-breaker and multi-provider fallback chain for resilient LLM inference."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from enum import StrEnum
from typing import Any

from app.core.logging import get_logger
from app.core.pii import sanitize_exception_message
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.schemas import ExtractedTurn, ReplyGenerationRequest

logger = get_logger(__name__)


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Thread-safe per-provider circuit breaker preventing cascading LLM outages."""

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 60.0,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self._failure_threshold = max(1, failure_threshold)
        self._recovery_timeout = max(0.0, recovery_timeout_seconds)
        self._monotonic = monotonic_fn
        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._half_open_probe_in_flight = False
        self._last_error: str | None = None
        self._trip_count = 0

    def state(self) -> CircuitState:
        with self._lock:
            self._maybe_transition_to_half_open_locked()
            return self._state

    def _maybe_transition_to_half_open_locked(self) -> None:
        if (
            self._state == CircuitState.OPEN
            and self._opened_at is not None
            and (self._monotonic() - self._opened_at) >= self._recovery_timeout
        ):
            self._state = CircuitState.HALF_OPEN
            self._half_open_probe_in_flight = False

    def allow_request(self) -> bool:
        with self._lock:
            self._maybe_transition_to_half_open_locked()
            if self._state == CircuitState.CLOSED:
                return True
            if self._state == CircuitState.OPEN:
                return False
            # HALF_OPEN: permit exactly one probe request at a time
            if self._half_open_probe_in_flight:
                return False
            self._half_open_probe_in_flight = True
            return True

    def record_success(self) -> None:
        with self._lock:
            was_degraded = self._state != CircuitState.CLOSED
            self._state = CircuitState.CLOSED
            self._consecutive_failures = 0
            self._opened_at = None
            self._half_open_probe_in_flight = False
            self._last_error = None
            if was_degraded:
                logger.info("LLM circuit breaker CLOSED (recovered) for provider '%s'", self.name)

    def record_failure(self, error_summary: str) -> None:
        with self._lock:
            self._last_error = error_summary
            self._half_open_probe_in_flight = False
            if self._state == CircuitState.HALF_OPEN:
                self._state = CircuitState.OPEN
                self._opened_at = self._monotonic()
                self._trip_count += 1
                logger.warning(
                    "LLM circuit breaker re-OPENED for provider '%s': %s",
                    self.name,
                    error_summary,
                )
                return

            self._consecutive_failures += 1
            if self._consecutive_failures >= self._failure_threshold:
                if self._state != CircuitState.OPEN:
                    self._trip_count += 1
                    logger.warning(
                        "LLM circuit breaker OPEN for provider '%s' after %d failures: %s",
                        self.name,
                        self._consecutive_failures,
                        error_summary,
                    )
                self._state = CircuitState.OPEN
                self._opened_at = self._monotonic()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._maybe_transition_to_half_open_locked()
            return {
                "provider": self.name,
                "state": self._state.value,
                "consecutive_failures": self._consecutive_failures,
                "trip_count": self._trip_count,
                "last_error": self._last_error,
            }


class FallbackChainLLMProvider(LLMProvider):
    """Resilient LLM chain with per-provider circuit breakers and ordered fallback."""

    provider_name = "fallback_chain"

    def __init__(
        self,
        providers: Sequence[tuple[str, LLMProvider]],
        *,
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 60.0,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        if not providers:
            raise ValueError("FallbackChainLLMProvider requires at least one provider")
        self._chain: list[tuple[str, LLMProvider, CircuitBreaker]] = [
            (
                name,
                provider,
                CircuitBreaker(
                    name,
                    failure_threshold=failure_threshold,
                    recovery_timeout_seconds=recovery_timeout_seconds,
                    monotonic_fn=monotonic_fn,
                ),
            )
            for name, provider in providers
        ]
        self._last_used_provider: str = providers[0][0]

    @property
    def active_provider_name(self) -> str:
        return self._last_used_provider

    def status_snapshot(self) -> list[dict[str, Any]]:
        """Return PII-safe circuit breaker states across all providers in the chain."""
        return [breaker.snapshot() for _, _, breaker in self._chain]

    def _execute(self, op_label: str, fn: Callable[[LLMProvider], Any]) -> Any:
        errors: list[str] = []
        for idx, (name, provider, breaker) in enumerate(self._chain):
            if not breaker.allow_request():
                errors.append(f"{name}=circuit_open")
                continue
            try:
                result = fn(provider)
            except Exception as exc:
                safe_err = sanitize_exception_message(exc)
                breaker.record_failure(safe_err)
                errors.append(f"{name}={type(exc).__name__}")
                if idx + 1 < len(self._chain):
                    next_name = self._chain[idx + 1][0]
                    logger.warning(
                        "LLM %s failed on '%s' (%s); falling back to '%s'",
                        op_label,
                        name,
                        safe_err,
                        next_name,
                    )
                continue

            breaker.record_success()
            self._last_used_provider = getattr(provider, "active_provider_name", name)
            return result

        raise RuntimeError(
            f"All LLM providers in fallback chain failed ({', '.join(errors)})"
        )

    def extract_turn(
        self,
        sanitized_message: str,
        reason_code: str,
        current_state: str,
        preferred_language: str | None = None,
    ) -> ExtractedTurn:
        return self._execute(
            "extract_turn",
            lambda p: p.extract_turn(
                sanitized_message,
                reason_code,
                current_state,
                preferred_language,
            ),
        )

    def generate_reply(self, request: ReplyGenerationRequest) -> tuple[str, int, int]:
        return self._execute("generate_reply", lambda p: p.generate_reply(request))
