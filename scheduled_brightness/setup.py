"""Interactive, read-only PowerDevil discovery and safe config creation."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Callable, TextIO

from .config import (
    ControllerConfig,
    DisplaySelector,
    Schedule,
    parse_controller_config,
)
from .deployment import (
    DIRECTORY_MODE,
    FILE_MAX_BYTES,
    InstallPaths,
    DeploymentError,
    _atomic_write,
    _fsync_directory,
    _read_regular_file,
    _safe_directory,
)
from .powerdevil import DisplayInfo, PowerDevilBackend, PowerDevilError


class SetupError(RuntimeError):
    """The setup wizard cannot safely create a configuration."""


Input = Callable[[str], str]


def _parse_time(value: str) -> int:
    if (
        not isinstance(value, str)
        or re.fullmatch(r"[0-2][0-9]:[0-5][0-9]", value, re.ASCII) is None
    ):
        raise ValueError("enter a 24-hour time in HH:MM format")
    hour = int(value[:2])
    minute = int(value[3:])
    if hour > 23:
        raise ValueError("hour must be between 00 and 23")
    return hour * 60 + minute


def _format_time(value: int) -> str:
    return f"{value // 60:02d}:{value % 60:02d}"


def render_config(display: DisplayInfo, schedule: Schedule) -> str:
    """Render a complete, validated TOML document without persisting D-Bus IDs."""
    config = ControllerConfig(
        schedule,
        DisplaySelector(display.label, display.is_internal),
    )
    text = (
        "[brightness]\n"
        f"day = {config.schedule.day}\n"
        f"night = {config.schedule.night}\n"
        f"minimum = {config.schedule.minimum}\n\n"
        "[schedule]\n"
        f"morning_start = {json.dumps(_format_time(config.schedule.morning_start))}\n"
        f"evening_start = {json.dumps(_format_time(config.schedule.evening_start))}\n"
        f"transition_minutes = {config.schedule.transition_minutes}\n"
        'curve = "smoothstep"\n\n'
        "[display]\n"
        f"label = {json.dumps(config.display.label, ensure_ascii=False)}\n"
        f"is_internal = {str(config.display.is_internal).lower()}\n"
    )
    parse_controller_config(text)
    return text


def _create_exclusive(path: Path, content: bytes, uid: int) -> None:
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = -1
    created = False
    try:
        descriptor = os.open(path, flags, 0o600)
        created = True
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            if os.fstat(stream.fileno()).st_uid != uid:
                raise SetupError("new configuration file is not owned by the current user")
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        _fsync_directory(path.parent)
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        if created:
            try:
                os.unlink(path)
                _fsync_directory(path.parent)
            except OSError:
                pass
        raise


def write_config(
    path: Path,
    content: str,
    *,
    replace: bool = False,
    expected_existing: bytes | None = None,
    uid: int | None = None,
) -> Path:
    """Create a private config file, or atomically replace it after confirmation."""
    path = Path(path)
    if not path.is_absolute():
        raise SetupError("configuration path must be absolute")
    if type(replace) is not bool:
        raise SetupError("replace must be a boolean")
    if expected_existing is not None and not isinstance(expected_existing, bytes):
        raise SetupError("expected existing configuration must be bytes")
    owner = os.getuid() if uid is None else uid
    if type(owner) is not int or owner < 0:
        raise SetupError("configuration owner ID is invalid")
    if not isinstance(content, str):
        raise SetupError("configuration content must be text")
    encoded = content.encode("utf-8")
    if len(encoded) > FILE_MAX_BYTES:
        raise SetupError("configuration is unexpectedly large")
    parse_controller_config(content)

    created_directories: list[Path] = []
    succeeded = False
    try:
        _safe_directory(
            path.parent,
            uid=owner,
            create=True,
            final_mode=DIRECTORY_MODE,
            created=created_directories,
        )
        existing = _read_regular_file(path, uid=owner, maximum=FILE_MAX_BYTES)
        if existing is None:
            if expected_existing is not None:
                raise SetupError(
                    "configuration disappeared after replacement was confirmed; no file was written"
                )
            _create_exclusive(path, encoded, owner)
        else:
            if not replace:
                raise SetupError(
                    f"configuration already exists: {path}; it was left unchanged"
                )
            if expected_existing is not None and existing[0] != expected_existing:
                raise SetupError(
                    "configuration changed after replacement was confirmed; no file was written"
                )
            _atomic_write(path, encoded, 0o600)
        succeeded = True
        return path
    except SetupError:
        raise
    except (DeploymentError, OSError, ValueError) as exc:
        raise SetupError(str(exc)) from exc
    finally:
        if not succeeded:
            for directory in reversed(created_directories):
                try:
                    os.rmdir(directory)
                except OSError:
                    pass


def _prompt_integer(
    label: str,
    default: int,
    minimum: int,
    maximum: int,
    input_fn: Input,
    output: TextIO,
) -> int:
    while True:
        raw = input_fn(f"{label} [{default}]: ").strip()
        if not raw:
            return default
        if not raw.isascii() or not raw.isdecimal():
            print(f"Enter a whole number from {minimum} to {maximum}.", file=output)
            continue
        value = int(raw)
        if minimum <= value <= maximum:
            return value
        print(f"Enter a whole number from {minimum} to {maximum}.", file=output)


def _prompt_time(
    label: str,
    default: str,
    input_fn: Input,
    output: TextIO,
) -> str:
    while True:
        value = input_fn(f"{label} [{default}]: ").strip() or default
        try:
            _parse_time(value)
        except ValueError as exc:
            print(f"{exc}.", file=output)
            continue
        return value


def _select_display(
    displays: tuple[DisplayInfo, ...],
    input_fn: Input,
    output: TextIO,
) -> DisplayInfo:
    if not displays:
        raise SetupError(
            "PowerDevil did not report any displays. Start a KDE Plasma session "
            "and check that PowerDevil is running."
        )

    selectors = [(display.label, display.is_internal) for display in displays]
    if len(set(selectors)) != len(selectors):
        raise SetupError(
            "PowerDevil reported displays with duplicate label/type selectors. "
            "The controller cannot distinguish them safely."
        )

    if len(displays) == 1:
        display = displays[0]
        kind = "internal" if display.is_internal else "external"
        print(f"Selected {kind} display: {display.label}", file=output)
        return display

    print("Available displays:", file=output)
    for index, display in enumerate(displays, start=1):
        kind = "internal" if display.is_internal else "external"
        print(f"  {index}. {display.label} ({kind})", file=output)

    while True:
        raw = input_fn("Select a display [1]: ").strip() or "1"
        if raw.isascii() and raw.isdecimal():
            index = int(raw)
            if 1 <= index <= len(displays):
                return displays[index - 1]
        print(f"Choose a number from 1 to {len(displays)}.", file=output)


def run_setup(
    *,
    backend: PowerDevilBackend | None = None,
    input_fn: Input = input,
    output: TextIO | None = None,
    config_path: Path | None = None,
) -> int:
    """Run the wizard. It never calls the brightness setter or changes brightness."""
    stream = sys.stdout if output is None else output
    target = (
        InstallPaths.from_environment().config_file
        if config_path is None
        else Path(config_path)
    )
    if not target.is_absolute():
        raise SetupError("configuration path must be absolute")

    selected_backend = PowerDevilBackend() if backend is None else backend
    try:
        displays = selected_backend.discover_displays()
    except PowerDevilError as exc:
        raise SetupError(f"could not discover PowerDevil displays: {exc}") from exc
    display = _select_display(displays, input_fn, stream)

    print("\nChoose brightness percentages (1–100).", file=stream)
    day = _prompt_integer("Day brightness (%)", 70, 1, 100, input_fn, stream)
    night = _prompt_integer(
        "Night brightness (%)", min(20, day), 1, day, input_fn, stream
    )
    minimum = _prompt_integer(
        "Minimum brightness (%)", min(10, night), 1, night, input_fn, stream
    )

    print("\nChoose local 24-hour schedule times.", file=stream)
    morning = _prompt_time("Morning transition start", "06:00", input_fn, stream)
    while True:
        evening = _prompt_time("Evening transition start", "18:00", input_fn, stream)
        morning_minute = _parse_time(morning)
        evening_minute = _parse_time(evening)
        day_span = (evening_minute - morning_minute) % 1440
        maximum_transition = min(day_span, 1440 - day_span)
        if maximum_transition >= 1:
            break
        print("Morning and evening start times must be different.", file=stream)

    transition = _prompt_integer(
        "Transition duration (minutes)",
        min(120, maximum_transition),
        1,
        maximum_transition,
        input_fn,
        stream,
    )
    schedule = Schedule(
        day,
        night,
        minimum,
        morning_minute,
        evening_minute,
        transition,
    )
    content = render_config(display, schedule)

    existing = _read_regular_file(
        target,
        uid=os.getuid(),
        maximum=FILE_MAX_BYTES,
    )
    replace = False
    if existing is not None:
        print(f"\nA configuration already exists at {target}.", file=stream)
        answer = input_fn("Type REPLACE to replace it, or anything else to keep it: ")
        if answer.strip() != "REPLACE":
            print("Existing configuration preserved; no changes made.", file=stream)
            return 1
        replace = True

    saved = write_config(
        target,
        content,
        replace=replace,
        expected_existing=None if existing is None else existing[0],
    )
    print(f"\nConfiguration saved to {saved}.", file=stream)
    print("Next: run 'scheduled-brightness preview' to check the target.", file=stream)
    print("The scheduler is still disabled; no brightness was changed.", file=stream)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Discover a PowerDevil display and create a brightness schedule."
    )
    parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return run_setup()
    except (EOFError, KeyboardInterrupt):
        print("Setup cancelled; no changes were made.", file=sys.stderr)
        return 1
    except (DeploymentError, OSError, ValueError, SetupError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
