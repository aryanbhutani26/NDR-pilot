"""Batch coordinator for ingesting N items and pacing Gemini processing in chunks (e.g. 20)."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

from app.core.logging import get_logger
from app.core.pii import sanitize_exception_message
from app.integrations.llm.gemini_provider import extract_retry_delay_seconds, is_rate_limit_error

logger = get_logger(__name__)

T = TypeVar("T")
R = TypeVar("R")


@dataclass
class BatchExecutionSummary[R]:
    total_items: int
    batch_size: int
    batches_processed: int
    succeeded: int
    failed: int
    rate_limit_waits: int
    results: list[R] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def run_chunked_with_rate_limit_reset(
    items: Sequence[T],
    process_fn: Callable[[T], R],
    *,
    batch_size: int = 20,
    rate_limit_reset_seconds: float = 62.0,
    max_rate_limit_waits_per_batch: int = 3,
    inter_batch_cooldown_on_limit: bool = True,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> BatchExecutionSummary[R]:
    """Process all ingested items sequentially in batches (e.g. 20 at a time).

    If repeated Gemini rate-limit errors occur within a batch, waits for the
    quota window to reset, retries the throttled items in that batch until the
    batch completes, and only then advances to the next batch of 20.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")

    total = len(items)
    results: list[R] = []
    errors: list[str] = []
    batches_processed = 0
    rate_limit_waits = 0

    for start in range(0, total, batch_size):
        chunk = list(items[start : start + batch_size])
        batches_processed += 1
        pending = list(chunk)
        waits_in_batch = 0
        hit_rate_limit_in_batch = False

        while pending:
            next_pending: list[T] = []
            suggested_delay: float | None = None

            for item in pending:
                try:
                    results.append(process_fn(item))
                except Exception as exc:
                    safe_err = sanitize_exception_message(exc)
                    if is_rate_limit_error(safe_err):
                        hit_rate_limit_in_batch = True
                        next_pending.append(item)
                        parsed = extract_retry_delay_seconds(safe_err)
                        if parsed is not None:
                            suggested_delay = (
                                max(suggested_delay, parsed)
                                if suggested_delay is not None
                                else parsed
                            )
                    else:
                        errors.append(safe_err)

            if not next_pending:
                break

            if waits_in_batch >= max_rate_limit_waits_per_batch:
                for _ in next_pending:
                    errors.append("RATE_LIMIT_RESET_EXHAUSTED")
                break

            wait_s = (
                min(suggested_delay, rate_limit_reset_seconds + 10.0)
                if suggested_delay is not None
                else rate_limit_reset_seconds
            )
            waits_in_batch += 1
            rate_limit_waits += 1
            logger.warning(
                "Batch %d/%d hit rate limit on %d item(s); waiting %.2fs for reset",
                batches_processed,
                (total + batch_size - 1) // batch_size,
                len(next_pending),
                wait_s,
            )
            sleep_fn(wait_s)
            pending = next_pending

        if (
            inter_batch_cooldown_on_limit
            and hit_rate_limit_in_batch
            and start + batch_size < total
        ):
            rate_limit_waits += 1
            logger.info(
                "Batch %d completed after rate-limit pressure; waiting %.2fs before next batch",
                batches_processed,
                rate_limit_reset_seconds,
            )
            sleep_fn(rate_limit_reset_seconds)

    return BatchExecutionSummary(
        total_items=total,
        batch_size=batch_size,
        batches_processed=batches_processed,
        succeeded=len(results),
        failed=len(errors),
        rate_limit_waits=rate_limit_waits,
        results=results,
        errors=errors,
    )
