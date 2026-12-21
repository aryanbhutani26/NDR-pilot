from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
VALID_SLOTS: tuple[str, ...] = ("morning", "afternoon", "evening")


class Clock(Protocol):
    """Injectable clock interface for deterministic date and SLA calculations."""

    def now(self) -> datetime: ...

    def today(self) -> date: ...


class SystemClock:
    """Production clock anchored to Asia/Kolkata (or configured ZoneInfo)."""

    def __init__(self, tz_name: str = "Asia/Kolkata") -> None:
        self._tz = ZoneInfo(tz_name)

    def now(self) -> datetime:
        return datetime.now(self._tz)

    def today(self) -> date:
        return self.now().date()


class FrozenClock:
    """Deterministic clock for testing date windows, Sunday rules, and SLAs."""

    def __init__(self, fixed_now: datetime) -> None:
        if fixed_now.tzinfo is None:
            fixed_now = fixed_now.replace(tzinfo=IST)
        self._now = fixed_now.astimezone(IST)

    def now(self) -> datetime:
        return self._now

    def today(self) -> date:
        return self._now.date()

    def advance(self, **kwargs: int) -> None:
        self._now = self._now + timedelta(**kwargs)


@dataclass(frozen=True)
class DateValidationResult:
    valid: bool
    normalized_date: date | None
    reason: str | None
    valid_alternatives: tuple[date, ...]
    escalate_to_ops: bool = False


def available_reattempt_dates(
    clock: Clock | None = None,
    excluded_dates: set[date] | None = None,
) -> tuple[date, ...]:
    """Return valid delivery dates from today through +3 days, excluding Sundays."""
    active_clock = clock or SystemClock()
    base = active_clock.today()
    blocked = excluded_dates or set()
    dates: list[date] = []
    for offset in range(0, 4):
        candidate = base + timedelta(days=offset)
        if candidate.weekday() == 6:  # Sunday
            continue
        if candidate in blocked:
            continue
        dates.append(candidate)
    return tuple(dates)


def validate_reattempt_date(
    target_date: date | None = None,
    day_offset: int | None = None,
    clock: Clock | None = None,
    excluded_dates: set[date] | None = None,
) -> DateValidationResult:
    """Validate a reattempt date against the [today, today+3] non-Sunday rule."""
    active_clock = clock or SystemClock()
    base = active_clock.today()
    alternatives = available_reattempt_dates(active_clock, excluded_dates=excluded_dates)

    if not alternatives:
        return DateValidationResult(
            valid=False,
            normalized_date=None,
            reason="NO_VALID_DELIVERY_DATES_IN_WINDOW",
            valid_alternatives=(),
            escalate_to_ops=True,
        )

    if target_date is None and day_offset is not None:
        target_date = base + timedelta(days=day_offset)

    if target_date is None:
        return DateValidationResult(
            valid=False,
            normalized_date=None,
            reason="MISSING_DATE",
            valid_alternatives=alternatives,
            escalate_to_ops=False,
        )

    if target_date < base or target_date > base + timedelta(days=3):
        return DateValidationResult(
            valid=False,
            normalized_date=None,
            reason="OUTSIDE_ALLOWED_WINDOW",
            valid_alternatives=alternatives,
            escalate_to_ops=False,
        )

    if target_date.weekday() == 6:
        return DateValidationResult(
            valid=False,
            normalized_date=None,
            reason="SUNDAY_NOT_ALLOWED",
            valid_alternatives=alternatives,
            escalate_to_ops=False,
        )

    if excluded_dates and target_date in excluded_dates:
        return DateValidationResult(
            valid=False,
            normalized_date=None,
            reason="DATE_UNAVAILABLE",
            valid_alternatives=alternatives,
            escalate_to_ops=False,
        )

    return DateValidationResult(
        valid=True,
        normalized_date=target_date,
        reason=None,
        valid_alternatives=alternatives,
        escalate_to_ops=False,
    )
