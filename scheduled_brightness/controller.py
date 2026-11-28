"""One-shot orchestration for the scheduled brightness controller."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from collections import namedtuple
from datetime import datetime
import os
import sys

from .config import ConfigError, ControllerConfig, DisplaySelector, load_controller_config
from .curve import target_percent
from ._records import ValidatedRecord
from .powerdevil import (
    BrightnessChanged,
    DisplayInfo,
    DisplaySnapshot,
    PowerDevilBackend,
    PowerDevilError,
    percent_to_native,
)
from .state import RuntimeState, StateError, StateStore


MANUAL_OVERRIDE_SECONDS = 2 * 60 * 60
Clock = Callable[[], datetime]


class ControllerError(RuntimeError):
    """The controller cannot safely complete this invocation."""


class DisplaySelectionError(ControllerError):
    """The configured stable display selector did not match exactly one display."""


_RunResult = namedtuple(
    "_RunResult", ("status", "display_label", "current", "target", "detail"), module=__name__
)


class RunResult(ValidatedRecord, _RunResult):
    __slots__ = ()
    __match_args__ = _RunResult._fields
    __annotations__ = {
        "status": str,
        "display_label": str,
        "current": int,
        "target": int,
        "detail": str,
    }

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and tuple.__eq__(self, other)

    __hash__ = tuple.__hash__


def default_config_path(environ: Mapping[str, str] | None = None) -> str:
    """Resolve the XDG config path, ignoring a non-absolute XDG_CONFIG_HOME."""
    source = os.environ if environ is None else environ
    config_home = source.get("XDG_CONFIG_HOME")
    if config_home and os.path.isabs(config_home):
        return os.path.join(config_home, "scheduled-brightness", "config.toml")
    home = source.get("HOME") or os.path.expanduser("~")
    return os.path.join(home, ".config", "scheduled-brightness", "config.toml")


def select_display_snapshot(
    snapshots: tuple[DisplaySnapshot, ...],
    selector: DisplaySelector,
) -> DisplaySnapshot:
    """Require one exact display match and retain its same-call brightness."""
    matches = tuple(
        snapshot
        for snapshot in snapshots
        if snapshot.display.label == selector.label
        and snapshot.display.is_internal is selector.is_internal
    )
    if len(matches) != 1:
        raise DisplaySelectionError(
            f"display selector matched {len(matches)} displays; exactly one is required"
        )
    return matches[0]


def _local_now(clock: Clock | None) -> datetime:
    now = datetime.now().astimezone() if clock is None else clock()
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ControllerError("controller clock must return an aware local datetime")
    return now


def _override_state(
    state: RuntimeState,
    observed: int,
    now_epoch: float,
) -> RuntimeState:
    return state._replace(
        override_value=observed,
        override_until=now_epoch + MANUAL_OVERRIDE_SECONDS,
        pending_previous=None,
        pending_target=None,
    )


def _clear_override(state: RuntimeState) -> RuntimeState:
    return state._replace(override_value=None, override_until=None)


def _result(
    status: str,
    display: DisplayInfo,
    current: int,
    target: int,
    detail: str,
) -> RunResult:
    return RunResult(status, display.label, current, target, detail)


def _run_with_state(
    *,
    config: ControllerConfig,
    now: datetime,
    backend: PowerDevilBackend,
    store: StateStore,
) -> RunResult:
    with store.locked() as acquired:
        if not acquired:
            return RunResult(
                "skipped-locked",
                config.display.label,
                -1,
                -1,
                "another controller invocation holds the runtime lock",
            )

        # Rediscover on every invocation while holding the process-wide lock.
        snapshot = select_display_snapshot(
            backend.discover_display_snapshots(),
            config.display,
        )
        display = snapshot.display
        brightness = snapshot.brightness
        current = brightness.value
        target = percent_to_native(
            target_percent(config.schedule, now.replace(tzinfo=None).time()),
            brightness.maximum,
        )
        now_epoch = now.timestamp()

        state = store._load_locked(config.display, brightness.maximum)
        if state is None:
            state = RuntimeState(config.display, brightness.maximum)

        # Reconcile a write whose process may have exited between the setter
        # reply and the final atomic state replacement.
        if state.pending_previous is not None:
            previous = state.pending_previous
            pending_target = state.pending_target
            if current == pending_target:
                state = state._replace(
                    last_requested=pending_target,
                    pending_previous=None,
                    pending_target=None,
                )
                store._save_locked(state)
            elif current == previous:
                if target == current:
                    state = state._replace(
                        last_requested=target,
                        pending_previous=None,
                        pending_target=None,
                    )
                    store._save_locked(state)
                    return _result(
                        "unchanged", display, current, target,
                        "current brightness already matches the schedule",
                    )
                # The previous setter did not converge to its target. Replace
                # a stale pending target with the schedule for this invocation.
                state = state._replace(pending_target=target)
            else:
                state = _override_state(state, current, now_epoch)
                store._save_locked(state)
                return _result(
                    "manual-override", display, current, target,
                    "an external brightness change was observed during write recovery",
                )

        expired_override_cleared = False
        if state.override_value is not None:
            if current != state.override_value:
                state = _override_state(state, current, now_epoch)
                store._save_locked(state)
                return _result(
                    "manual-override", display, current, target,
                    "manual override changed; the two-hour hold was restarted",
                )
            if now_epoch < state.override_until:
                return _result(
                    "override-held", display, current, target,
                    "manual override remains active",
                )
            state = _clear_override(state)
            expired_override_cleared = True

        elif state.last_requested is not None and current != state.last_requested:
            state = _override_state(state, current, now_epoch)
            store._save_locked(state)
            return _result(
                "manual-override", display, current, target,
                "brightness differs from the last scheduler request; automation paused",
            )

        if current == target:
            updated_state = state._replace(
                last_requested=target,
                override_value=None,
                override_until=None,
                pending_previous=None,
                pending_target=None,
            )
            if expired_override_cleared or updated_state != state:
                store._save_locked(updated_state)
            return _result(
                "unchanged", display, current, target,
                "current brightness already matches the schedule",
            )

        # Write intent before calling PowerDevil. If the process exits during
        # the D-Bus call, the next invocation can reconcile the observed value.
        state = state._replace(
            override_value=None,
            override_until=None,
            pending_previous=current,
            pending_target=target,
        )
        store._save_locked(state)

        try:
            backend.set_brightness(display, target, expected_current=current)
        except BrightnessChanged as exc:
            observed = exc.current.value
            if observed == target:
                state = state._replace(
                    last_requested=target,
                    override_value=None,
                    override_until=None,
                    pending_previous=None,
                    pending_target=None,
                )
                store._save_locked(state)
                return _result(
                    "unchanged", display, observed, target,
                    "the target was reached by an external change before the setter",
                )
            state = _override_state(state, observed, now_epoch)
            store._save_locked(state)
            return _result(
                "manual-override", display, observed, target,
                "brightness changed before the setter; the external value was preserved",
            )

        state = state._replace(
            last_requested=target,
            override_value=None,
            override_until=None,
            pending_previous=None,
            pending_target=None,
        )
        store._save_locked(state)
        return _result(
            "applied", display, target, target,
            "PowerDevil accepted the scheduled brightness request",
        )


def run_once(
    *,
    config_path: str | os.PathLike[str] | None = None,
    dry_run: bool = False,
    backend: PowerDevilBackend | None = None,
    clock: Clock | None = None,
    environ: Mapping[str, str] | None = None,
    state_store: StateStore | None = None,
) -> RunResult:
    """Run one bounded evaluation; dry-run never creates or changes runtime state."""
    if type(dry_run) is not bool:
        raise ValueError("dry_run must be a boolean")

    config_file = config_path if config_path is not None else default_config_path(environ)
    config = load_controller_config(config_file)
    now = _local_now(clock)
    selected_backend = backend if backend is not None else PowerDevilBackend()

    if dry_run:
        snapshot = select_display_snapshot(
            selected_backend.discover_display_snapshots(),
            config.display,
        )
        display = snapshot.display
        brightness = snapshot.brightness
        target = percent_to_native(
            target_percent(config.schedule, now.replace(tzinfo=None).time()),
            brightness.maximum,
        )
        return _result(
            "dry-run", display, brightness.value, target,
            "read-only evaluation; no setter or runtime-state operation was performed",
        )

    store = state_store if state_store is not None else StateStore.from_environment(
        None if environ is None else dict(environ)
    )
    return _run_with_state(
        config=config,
        now=now,
        backend=selected_backend,
        store=store,
    )


def _parse_arguments(argv: list[str]) -> tuple[str | None, bool]:
    """Parse the small service CLI without importing argparse on valid calls."""
    config_path: str | None = None
    dry_run = False
    index = 0
    while index < len(argv):
        argument = argv[index]
        if argument == "--dry-run":
            dry_run = True
        elif argument == "--config" and index + 1 < len(argv):
            value = argv[index + 1]
            if value.startswith("-"):
                break
            config_path = value
            index += 1
        elif argument.startswith("--config="):
            config_path = argument.partition("=")[2]
        else:
            break
        index += 1
    else:
        return config_path, dry_run

    # Preserve argparse's standard help and invalid-argument behavior.
    import argparse

    parser = argparse.ArgumentParser(
        description="Evaluate and apply one time-of-day brightness target."
    )
    parser.add_argument(
        "--config",
        type=str,
        help="configuration file (default: XDG_CONFIG_HOME or ~/.config)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="discover and calculate without calling the setter or writing runtime state",
    )
    args = parser.parse_args(argv)
    return args.config, args.dry_run


def main(argv: list[str] | None = None) -> int:
    config_path, dry_run = _parse_arguments(sys.argv[1:] if argv is None else argv)
    handled_errors = (ConfigError, ControllerError, PowerDevilError, OSError, ValueError)
    if not dry_run:
        handled_errors += (StateError,)
    try:
        result = run_once(config_path=config_path, dry_run=dry_run)
    except handled_errors as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    current = result.current if result.current >= 0 else "not-read"
    target = result.target if result.target >= 0 else "not-calculated"
    print(
        f"INFO: {result.status}: {result.display_label}; "
        f"current={current} target={target}; {result.detail}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
