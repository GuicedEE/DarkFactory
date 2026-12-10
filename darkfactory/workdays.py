"""South African working days.

Public holidays are computed from the rules in the Public Holidays Act (Act 36 of 1994), for any year:

* fixed-date holidays,
* Good Friday and Family Day (the Monday after Easter Sunday), from the Gregorian Easter computus,
* any holiday that falls on a Sunday is observed on the Monday that follows it (a holiday on a Saturday
  has no substitute).

The result is checked against the official list at https://www.gov.za/about-sa/public-holidays for 2026
and 2027 in ``tests/test_workdays.py``.

Limitation: holidays proclaimed for a single occasion (for example an election day) cannot be derived from
rules. A small table of the well known ones is kept in ``PROCLAIMED``; it is not exhaustive, so dates
before 2019 and any future proclamation are not covered until added there.

A working day is a Monday to Friday that is not a public holiday. Saturdays and Sundays are never working
days, which is what the Act's "Sunday becomes Monday" rule is for.
"""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache

# (month, day, name) holidays on a fixed date every year
FIXED = (
    (1, 1, "New Year's Day"),
    (3, 21, "Human Rights Day"),
    (4, 27, "Freedom Day"),
    (5, 1, "Workers' Day"),
    (6, 16, "Youth Day"),
    (8, 9, "National Women's Day"),
    (9, 24, "Heritage Day"),
    (12, 16, "Day of Reconciliation"),
    (12, 25, "Christmas Day"),
    (12, 26, "Day of Goodwill"),
)

# One-off holidays proclaimed by the President (not derivable from rules). Not exhaustive.
PROCLAIMED = {
    date(2019, 5, 8): "General election day",
    date(2021, 11, 1): "Local government election day",
    date(2022, 9, 22): "National day of mourning",
    date(2022, 12, 27): "Public holiday (Christmas Day fell on a Sunday)",
    date(2024, 5, 29): "General election day",
}


def easter_sunday(year: int) -> date:
    """Gregorian Easter Sunday (anonymous Gregorian algorithm, Meeus/Jones/Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


@lru_cache(maxsize=None)
def public_holidays(year: int) -> dict[date, str]:
    """Every public holiday observed in ``year`` as {date: name}, including Sunday-to-Monday substitutes."""
    base: dict[date, str] = {date(year, m, d): name for m, d, name in FIXED}
    easter = easter_sunday(year)
    base[easter - timedelta(days=2)] = "Good Friday"
    base[easter + timedelta(days=1)] = "Family Day"
    out = dict(base)
    for day, name in base.items():
        if day.weekday() == 6:  # Sunday
            monday = day + timedelta(days=1)
            out.setdefault(monday, f"{name} (observed)")
    for day, name in PROCLAIMED.items():
        if day.year == year:
            out.setdefault(day, name)
    return dict(sorted(out.items()))


def holiday_name(day: date) -> str | None:
    return public_holidays(day.year).get(day)


def is_holiday(day: date) -> bool:
    return day in public_holidays(day.year)


def is_workday(day: date) -> bool:
    return day.weekday() < 5 and not is_holiday(day)


def non_workday_reason(day: date) -> str | None:
    """None when ``day`` is a working day, else why it is not (weekday name or holiday name)."""
    if day.weekday() >= 5:
        return day.strftime("a %A")
    return holiday_name(day)


def next_workday(day: date) -> date:
    """The first working day strictly after ``day``."""
    day += timedelta(days=1)
    while not is_workday(day):
        day += timedelta(days=1)
    return day


def add_workdays(start: date, n: int) -> date:
    """``start`` moved by ``n`` working days (negative moves back). ``start`` itself need not be a working day;
    n == 0 returns it unchanged. A forecast of ``estimate`` days starting on a working day ``s`` finishes on
    ``add_workdays(s, estimate - 1)``."""
    step = 1 if n >= 0 else -1
    day = start
    for _ in range(abs(n)):
        day += timedelta(days=step)
        while not is_workday(day):
            day += timedelta(days=step)
    return day


def workdays_between(start: date, end: date) -> int:
    """Number of working days in the inclusive range start..end (0 when end < start)."""
    count, day = 0, start
    while day <= end:
        count += is_workday(day)
        day += timedelta(days=1)
    return count
