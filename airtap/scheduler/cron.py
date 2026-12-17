"""Pure-Python 5-field cron parser and next-run calculator.

Supports standard 5-field cron expressions: ``minute hour dom month dow``
with ``*``, ``*/n``, ranges ``a-b``, stepped ranges ``a-b/n``, lists ``a,b,c``,
and case-insensitive weekday names (``MON``–``SUN``) and month names (``JAN``–``DEC``).
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta

_WEEKDAY_NAMES: dict[str, int] = {
    "SUN": 0,
    "MON": 1,
    "TUE": 2,
    "WED": 3,
    "THU": 4,
    "FRI": 5,
    "SAT": 6,
}

_MONTH_NAMES: dict[str, int] = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}

_MAX_LOOKAHEAD_YEARS = 8


class CronExpressionError(ValueError):
    """Raised when a 5-field cron expression is syntactically or semantically invalid."""


@dataclass(frozen=True, slots=True)
class ParsedCron:
    """Validated, expanded representation of a 5-field cron expression."""

    minutes: frozenset[int]
    hours: frozenset[int]
    days_of_month: frozenset[int]
    months: frozenset[int]
    days_of_week: frozenset[int]
    dom_wildcard: bool
    dow_wildcard: bool

    def matches_day(self, year: int, month: int, day: int) -> bool:
        """Return True if the calendar date satisfies dom/dow cron semantics."""
        if month not in self.months:
            return False
        dom_match = day in self.days_of_month
        # Python weekday(): Mon=0..Sun=6 -> cron dow: Sun=0, Mon=1..Sat=6
        cron_dow = (datetime(year, month, day).weekday() + 1) % 7
        dow_match = cron_dow in self.days_of_week
        if not self.dom_wildcard and not self.dow_wildcard:
            return dom_match or dow_match
        return dom_match and dow_match


def _parse_atom(
    token: str,
    *,
    min_value: int,
    max_value: int,
    names: dict[str, int] | None,
    is_dow: bool,
    is_range_end: bool = False,
) -> int:
    cleaned = token.strip().upper()
    if not cleaned:
        raise CronExpressionError("Empty cron field token")
    if names and cleaned in names:
        val = names[cleaned]
        if is_dow and is_range_end and val == 0:
            return 7
        return val
    if not cleaned.isdigit():
        raise CronExpressionError(f"Invalid cron value: {token!r}")
    val = int(cleaned)
    if is_dow and val == 7:
        return 7 if is_range_end else 0
    if val < min_value or val > max_value:
        raise CronExpressionError(f"Cron value {val} out of range [{min_value}, {max_value}]")
    return val


def _parse_field(
    field: str,
    *,
    min_value: int,
    max_value: int,
    names: dict[str, int] | None = None,
    is_dow: bool = False,
) -> tuple[frozenset[int], bool]:
    raw = field.strip()
    if not raw:
        raise CronExpressionError("Empty cron field")

    is_wildcard = raw == "*"
    values: set[int] = set()

    for part in raw.split(","):
        segment = part.strip()
        if not segment:
            raise CronExpressionError(f"Empty list item in cron field {field!r}")

        step = 1
        if "/" in segment:
            pieces = segment.split("/")
            if len(pieces) != 2 or not pieces[1].isdigit():
                raise CronExpressionError(f"Invalid step syntax in cron field {segment!r}")
            step = int(pieces[1])
            if step <= 0:
                raise CronExpressionError(f"Cron step must be positive in {segment!r}")
            base = pieces[0]
        else:
            base = segment

        if base == "*":
            start = min_value
            end = max_value
        elif "-" in base:
            bounds = base.split("-")
            if len(bounds) != 2:
                raise CronExpressionError(f"Invalid range syntax in cron field {segment!r}")
            start = _parse_atom(
                bounds[0],
                min_value=min_value,
                max_value=max_value,
                names=names,
                is_dow=is_dow,
                is_range_end=False,
            )
            end = _parse_atom(
                bounds[1],
                min_value=min_value,
                max_value=max_value,
                names=names,
                is_dow=is_dow,
                is_range_end=True,
            )
            if start > end:
                raise CronExpressionError(f"Reversed range in cron field {segment!r}")
        else:
            single = _parse_atom(
                base,
                min_value=min_value,
                max_value=max_value,
                names=names,
                is_dow=is_dow,
                is_range_end=False,
            )
            start = single
            end = max_value if "/" in segment else single

        for val in range(start, end + 1, step):
            values.add(0 if (is_dow and val == 7) else val)

    if not values:
        raise CronExpressionError(f"Cron field {field!r} matched no values")
    return frozenset(values), is_wildcard


def _has_possible_calendar_date(parsed: ParsedCron) -> bool:
    """Verify at least one valid calendar day exists for the parsed months/dom."""
    if parsed.dom_wildcard or not parsed.dow_wildcard:
        return True
    # Check against a leap year (2024) so Feb 29 is allowed.
    return any(
        any(day <= calendar.monthrange(2024, month)[1] for day in parsed.days_of_month)
        for month in parsed.months
    )


def parse_cron(expr: str) -> ParsedCron:
    """Parse and validate a 5-field cron expression."""
    if not isinstance(expr, str):
        raise CronExpressionError("Cron expression must be a string")
    fields = expr.strip().split()
    if len(fields) != 5:
        raise CronExpressionError(f"Expected 5 cron fields (minute hour dom month dow), got {len(fields)}: {expr!r}")

    minutes, _ = _parse_field(fields[0], min_value=0, max_value=59)
    hours, _ = _parse_field(fields[1], min_value=0, max_value=23)
    days_of_month, dom_wildcard = _parse_field(fields[2], min_value=1, max_value=31)
    months, _ = _parse_field(fields[3], min_value=1, max_value=12, names=_MONTH_NAMES)
    days_of_week, dow_wildcard = _parse_field(fields[4], min_value=0, max_value=6, names=_WEEKDAY_NAMES, is_dow=True)

    parsed = ParsedCron(
        minutes=minutes,
        hours=hours,
        days_of_month=days_of_month,
        months=months,
        days_of_week=days_of_week,
        dom_wildcard=dom_wildcard,
        dow_wildcard=dow_wildcard,
    )
    if not _has_possible_calendar_date(parsed):
        raise CronExpressionError(f"Cron expression {expr!r} matches no valid calendar date")
    return parsed


def validate_cron(expr: str) -> None:
    """Validate a 5-field cron expression, raising CronExpressionError (ValueError) if invalid."""
    parse_cron(expr)


def next_run_after(expr: str, after_dt: datetime) -> datetime:
    """Compute the next datetime strictly after ``after_dt`` that matches ``expr``.

    Preserves ``after_dt.tzinfo`` (naive stays naive; timezone-aware stays in that zone).
    """
    parsed = parse_cron(expr)
    sorted_minutes = sorted(parsed.minutes)
    sorted_hours = sorted(parsed.hours)
    sorted_months = sorted(parsed.months)
    tz = after_dt.tzinfo

    candidate = (after_dt + timedelta(minutes=1)).replace(second=0, microsecond=0)
    max_year = candidate.year + _MAX_LOOKAHEAD_YEARS

    year = candidate.year
    month = candidate.month
    day = candidate.day
    hour = candidate.hour
    minute = candidate.minute

    while year <= max_year:
        if month not in parsed.months:
            next_months = [m for m in sorted_months if m > month]
            if next_months:
                month = next_months[0]
            else:
                year += 1
                month = sorted_months[0]
            day = 1
            hour = sorted_hours[0]
            minute = sorted_minutes[0]
            continue

        max_day = calendar.monthrange(year, month)[1]
        if day > max_day:
            month += 1
            if month > 12:
                year += 1
                month = 1
            day = 1
            hour = sorted_hours[0]
            minute = sorted_minutes[0]
            continue

        if not parsed.matches_day(year, month, day):
            day += 1
            hour = sorted_hours[0]
            minute = sorted_minutes[0]
            continue

        if hour not in parsed.hours:
            next_hours = [h for h in sorted_hours if h > hour]
            if next_hours:
                hour = next_hours[0]
                minute = sorted_minutes[0]
            else:
                day += 1
                hour = sorted_hours[0]
                minute = sorted_minutes[0]
            continue

        if minute not in parsed.minutes:
            next_minutes = [m for m in sorted_minutes if m > minute]
            if next_minutes:
                minute = next_minutes[0]
            else:
                hour += 1
                minute = sorted_minutes[0]
                if hour > 23:
                    day += 1
                    hour = sorted_hours[0]
            continue

        return datetime(year, month, day, hour, minute, 0, 0, tzinfo=tz)

    raise CronExpressionError(f"No matching run time found within {_MAX_LOOKAHEAD_YEARS} years for {expr!r}")
