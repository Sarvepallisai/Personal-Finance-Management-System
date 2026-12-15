"""Pure date maths for payment schedules. No database access here."""
import calendar
from datetime import date

STEP_MONTHS = {"MONTHLY": 1, "QUARTERLY": 3, "YEARLY": 12}
MAX_OCCURRENCES = 600


def clamp_day(year, month, day):
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def shift_month(year, month, offset):
    index = year * 12 + (month - 1) + offset
    return index // 12, index % 12 + 1


def first_due_date(start_date, due_day):
    # First date on or after start_date that matches due_day (clamped to month end).
    candidate = clamp_day(start_date.year, start_date.month, due_day)
    if candidate >= start_date:
        return candidate
    year, month = shift_month(start_date.year, start_date.month, 1)
    return clamp_day(year, month, due_day)


def iter_schedule(frequency, start_date, due_day=None, installment_count=None, end_date=None):
    # Yields (sequence, date). Every date is computed from due_day plus the month
    # index, never from the previous date, so 31 -> 28 -> 31 does not drift.
    if frequency == "ONE_TIME":
        if end_date is None or start_date <= end_date:
            yield 1, start_date
        return
    step = STEP_MONTHS[frequency]
    first = first_due_date(start_date, due_day)
    sequence = 1
    while True:
        if installment_count is not None and sequence > installment_count:
            return
        year, month = shift_month(first.year, first.month, (sequence - 1) * step)
        due = clamp_day(year, month, due_day)
        if end_date is not None and due > end_date:
            return
        yield sequence, due
        sequence += 1


def schedule_for(frequency, start_date, due_day, installment_count, end_date, through):
    # Limited series (loans) and one-time payments ignore `through`;
    # open-ended payments are generated up to `through`.
    bounded = installment_count is None and frequency != "ONE_TIME"
    result = []
    for sequence, due in iter_schedule(frequency, start_date, due_day, installment_count, end_date):
        if bounded and due > through:
            break
        result.append((sequence, due))
        if len(result) >= MAX_OCCURRENCES:
            break
    return result


def default_horizon(today, months=12):
    year, month = shift_month(today.year, today.month, months)
    return date(year, month, calendar.monthrange(year, month)[1])
