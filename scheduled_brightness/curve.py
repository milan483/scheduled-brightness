"""Deterministic smoothstep interpolation at local wall-clock times."""

from datetime import time

from .config import MINUTES_PER_DAY, Schedule

SECONDS_PER_DAY = MINUTES_PER_DAY * 60


def _ramp(start: int, end: int, elapsed: int, duration: int) -> int:
    # Smoothstep t²(3-2t), evaluated as an exact rational; round half up.
    denominator = duration ** 3
    weight = elapsed ** 2 * (3 * duration - 2 * elapsed)
    numerator = start * denominator + (end - start) * weight
    return (2 * numerator + denominator) // (2 * denominator)


def target_percent(schedule: Schedule, at: time) -> int:
    """Return the target integer percent at a naive local time (second resolution).

    The caller supplies local wall time. No timezone conversions, system clock
    access, I/O or hardware writes occur here. Microseconds are ignored.
    """
    if not isinstance(at, time) or at.tzinfo is not None:
        raise ValueError("at must be a naive local datetime.time")
    now = at.hour * 3600 + at.minute * 60 + at.second
    elapsed = (now - schedule.morning_start * 60) % SECONDS_PER_DAY
    day_span = ((schedule.evening_start - schedule.morning_start) % MINUTES_PER_DAY) * 60
    duration = schedule.transition_minutes * 60
    if elapsed < duration:
        return _ramp(schedule.night, schedule.day, elapsed, duration)
    if elapsed < day_span:
        return schedule.day
    if elapsed < day_span + duration:
        return _ramp(schedule.day, schedule.night, elapsed - day_span, duration)
    return schedule.night
