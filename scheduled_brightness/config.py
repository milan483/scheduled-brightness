"""Strict TOML configuration for a cyclic daily brightness schedule."""

from __future__ import annotations

from collections import namedtuple
import os
import tomllib

from ._records import ValidatedRecord

MINUTES_PER_DAY = 24 * 60


class ConfigError(ValueError):
    """Invalid or unreadable schedule configuration."""


def _integer(name: str, value: object, minimum: int, maximum: int) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be an integer in [{minimum}, {maximum}]")


_Schedule = namedtuple(
    "_Schedule",
    ("day", "night", "minimum", "morning_start", "evening_start", "transition_minutes"),
    module=__name__,
)


class Schedule(ValidatedRecord, _Schedule):
    """Validated immutable daily brightness schedule."""

    __slots__ = ()
    __match_args__ = _Schedule._fields
    __annotations__ = {
        "day": int,
        "night": int,
        "minimum": int,
        "morning_start": int,
        "evening_start": int,
        "transition_minutes": int,
    }

    def __new__(
        cls,
        day: int,
        night: int,
        minimum: int,
        morning_start: int,
        evening_start: int,
        transition_minutes: int,
    ) -> Schedule:
        _integer("brightness.minimum", minimum, 1, 100)
        _integer("brightness.night", night, minimum, 100)
        _integer("brightness.day", day, night, 100)
        _integer("schedule.morning_start", morning_start, 0, 1439)
        _integer("schedule.evening_start", evening_start, 0, 1439)
        _integer("schedule.transition_minutes", transition_minutes, 1, 720)
        day_span = (evening_start - morning_start) % MINUTES_PER_DAY
        if not transition_minutes <= day_span <= MINUTES_PER_DAY - transition_minutes:
            raise ConfigError("morning and evening transitions must not overlap")
        return super().__new__(cls, day, night, minimum, morning_start, evening_start, transition_minutes)

    def _replace(self, **changes):
        if any(name not in self._fields for name in changes):
            unknown = sorted(name for name in changes if name not in self._fields)
            raise ValueError(f"Got unexpected field names: {unknown!r}")
        return type(self)(*(changes.get(name, getattr(self, name)) for name in self._fields))

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and tuple.__eq__(self, other)

    __hash__ = tuple.__hash__


_DisplaySelector = namedtuple("_DisplaySelector", ("label", "is_internal"), module=__name__)


class DisplaySelector(ValidatedRecord, _DisplaySelector):
    """Stable, user-configured display identity; excludes ephemeral D-Bus names."""

    __slots__ = ()
    __match_args__ = _DisplaySelector._fields
    __annotations__ = {"label": str, "is_internal": bool}

    def __new__(cls, label: str, is_internal: bool) -> DisplaySelector:
        if type(label) is not str or not label.strip() or "\x00" in label:
            raise ConfigError("display.label must be a non-empty display label")
        if type(is_internal) is not bool:
            raise ConfigError("display.is_internal must be a boolean")
        return super().__new__(cls, label, is_internal)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and tuple.__eq__(self, other)

    __hash__ = tuple.__hash__


_ControllerConfig = namedtuple("_ControllerConfig", ("schedule", "display"), module=__name__)


class ControllerConfig(ValidatedRecord, _ControllerConfig):
    __slots__ = ()
    __match_args__ = _ControllerConfig._fields
    __annotations__ = {"schedule": Schedule, "display": DisplaySelector}

    def __new__(cls, schedule: Schedule, display: DisplaySelector) -> ControllerConfig:
        if not isinstance(schedule, Schedule):
            raise ConfigError("schedule configuration is invalid")
        if not isinstance(display, DisplaySelector):
            raise ConfigError("display configuration is invalid")
        return super().__new__(cls, schedule, display)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and tuple.__eq__(self, other)

    __hash__ = tuple.__hash__


def _keys(name: str, table: object, expected: set[str]) -> dict:
    if not isinstance(table, dict):
        raise ConfigError(f"{name} must be a table")
    if table.keys() != expected:
        raise ConfigError(f"{name} requires exactly: {', '.join(sorted(expected))}")
    return table


def _document(text: str) -> dict:
    try:
        raw = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, TypeError) as exc:
        raise ConfigError("invalid TOML") from exc
    if not isinstance(raw, dict):
        raise ConfigError("configuration must be a TOML table")
    return raw


def _minute(name: str, value: object) -> int:
    if (
        not isinstance(value, str)
        or len(value) != 5
        or value[2] != ":"
        or any(character < "0" or character > "9" for character in value[:2] + value[3:])
    ):
        raise ConfigError(f"{name} must be a quoted HH:MM time")
    hour = (ord(value[0]) - 48) * 10 + ord(value[1]) - 48
    minute = (ord(value[3]) - 48) * 10 + ord(value[4]) - 48
    if hour > 23 or minute > 59:
        raise ConfigError(f"{name} must be a quoted HH:MM time")
    return hour * 60 + minute


def _schedule(raw: dict) -> Schedule:
    brightness = _keys("brightness", raw["brightness"], {"day", "night", "minimum"})
    schedule = _keys(
        "schedule", raw["schedule"],
        {"morning_start", "evening_start", "transition_minutes", "curve"},
    )
    if schedule["curve"] != "smoothstep":
        raise ConfigError("schedule.curve must be smoothstep")
    return Schedule(
        day=brightness["day"],
        night=brightness["night"],
        minimum=brightness["minimum"],
        morning_start=_minute("schedule.morning_start", schedule["morning_start"]),
        evening_start=_minute("schedule.evening_start", schedule["evening_start"]),
        transition_minutes=schedule["transition_minutes"],
    )


def _display(raw: object) -> DisplaySelector:
    table = _keys("display", raw, {"label", "is_internal"})
    try:
        return DisplaySelector(
            label=table["label"],
            is_internal=table["is_internal"],
        )
    except (TypeError, ValueError) as exc:
        raise ConfigError("invalid display selector") from exc


def parse_config(text: str) -> Schedule:
    """Parse schedule data, optionally validating a controller display table.

    The schedule-only form remains available to callers that use the pure
    interpolation API. The controller uses parse_controller_config(), which
    requires the display selector.
    """
    raw = _document(text)
    if set(raw) not in (
        {"brightness", "schedule"},
        {"brightness", "schedule", "display"},
    ):
        raise ConfigError("configuration requires brightness, schedule and optional display tables")
    result = _schedule(raw)
    if "display" in raw:
        _display(raw["display"])
    return result


def parse_controller_config(text: str) -> ControllerConfig:
    """Parse the complete strict configuration required by the controller."""
    raw = _document(text)
    _keys("configuration", raw, {"brightness", "schedule", "display"})
    return ControllerConfig(
        schedule=_schedule(raw),
        display=_display(raw["display"]),
    )


def load_config(path: str | os.PathLike[str]) -> Schedule:
    try:
        with open(path, encoding="utf-8") as stream:
            text = stream.read()
    except (OSError, UnicodeError) as exc:
        raise ConfigError("could not read UTF-8 configuration") from exc
    return parse_config(text)


def load_controller_config(path: str | os.PathLike[str]) -> ControllerConfig:
    try:
        with open(path, encoding="utf-8") as stream:
            text = stream.read()
    except (OSError, UnicodeError) as exc:
        raise ConfigError("could not read UTF-8 configuration") from exc
    return parse_controller_config(text)
