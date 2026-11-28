from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scheduled_brightness.config import DisplaySelector
from scheduled_brightness.controller import (
    ControllerError,
    DisplaySelectionError,
    default_config_path,
    main,
    run_once,
)
from scheduled_brightness.powerdevil import (
    BrightnessChanged,
    BrightnessState,
    DBusCallError,
    DisplayInfo,
    DisplaySnapshot,
)
from scheduled_brightness.state import RuntimeState, StateError, StateStore


CONFIG = """[brightness]
day = 70
night = 20
minimum = 10

[schedule]
morning_start = "06:00"
evening_start = "18:00"
transition_minutes = 120
curve = "smoothstep"

[display]
label = "External monitor"
is_internal = false
"""


class FakeBackend:
    def __init__(self, current=1500, displays=None):
        self.current = current
        self.maximum = 10000
        self.displays = displays or (DisplayInfo("display7", "External monitor", False),)
        self.discover_calls = 0
        self.read_calls = 0
        self.setter_calls = []
        self.discovery_error = None
        self.race_to = None
        self.setter_error = None

    def discover_display_snapshots(self):
        self.discover_calls += 1
        if self.discovery_error is not None:
            raise self.discovery_error
        brightness = BrightnessState(self.current, self.maximum)
        return tuple(
            DisplaySnapshot(display, brightness)
            for display in self.displays
        )

    def read_brightness(self, display):
        self.read_calls += 1
        return BrightnessState(self.current, self.maximum)

    def set_brightness(self, display, value, *, expected_current=None):
        if self.race_to is not None:
            self.current = self.race_to
            self.race_to = None
            raise BrightnessChanged(BrightnessState(self.current, self.maximum))
        if expected_current is not None and self.current != expected_current:
            raise BrightnessChanged(BrightnessState(self.current, self.maximum))
        if self.setter_error is not None:
            raise self.setter_error
        if value == self.current:
            return False
        self.setter_calls.append((display.dbus_name, value, expected_current))
        self.current = value
        return True


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        os.chmod(self.root, 0o700)
        self.config_path = self.root / "config.toml"
        self.config_path.write_text(CONFIG, encoding="utf-8")
        self.backend = FakeBackend()
        self.store = StateStore(self.root)
        self.now = datetime(2026, 11, 27, 7, 0, tzinfo=timezone.utc)

    def run_at(self, at=None, **kwargs):
        return run_once(
            config_path=self.config_path,
            backend=self.backend,
            clock=lambda: self.now if at is None else at,
            state_store=self.store,
            **kwargs,
        )

    def load_state(self):
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            return self.store.load(DisplaySelector("External monitor", False), 10000)

    def test_first_invocation_applies_current_schedule_and_exits(self):
        result = self.run_at()
        self.assertEqual(result.status, "applied")
        self.assertEqual(result.target, 4500)
        self.assertEqual(self.backend.setter_calls, [("display7", 4500, 1500)])
        self.assertEqual(self.load_state().last_requested, 4500)

    def test_first_invocation_records_already_matching_target_without_write(self):
        self.backend.current = 4500
        result = self.run_at()
        self.assertEqual(result.status, "unchanged")
        self.assertEqual(self.backend.setter_calls, [])
        self.assertEqual(self.load_state().last_requested, 4500)

    def test_controller_validates_runtime_directories_once_under_lock(self):
        with patch.object(self.store, "_ensure_directory", wraps=self.store._ensure_directory) as ensure:
            result = self.run_at()

        self.assertEqual(result.status, "applied")
        ensure.assert_called_once()

    def test_repeated_unchanged_invocation_does_not_rewrite_runtime_state(self):
        self.backend.current = 4500
        first = self.run_at()
        self.assertEqual(first.status, "unchanged")
        self.assertEqual(self.load_state().last_requested, 4500)

        with patch.object(self.store, "_save_locked", wraps=self.store._save_locked) as save:
            second = self.run_at()

        self.assertEqual(second.status, "unchanged")
        save.assert_not_called()
        self.assertEqual(self.load_state().last_requested, 4500)
        self.assertEqual(self.backend.setter_calls, [])

    def test_manual_override_is_detected_and_held_for_two_hours(self):
        self.run_at()
        self.backend.current = 5000
        first = self.run_at(datetime(2026, 11, 27, 7, 1, tzinfo=timezone.utc))
        self.assertEqual(first.status, "manual-override")
        state = self.load_state()
        self.assertEqual(state.override_value, 5000)
        self.assertEqual(
            state.override_until,
            datetime(2026, 11, 27, 9, 1, tzinfo=timezone.utc).timestamp(),
        )

        held = self.run_at(datetime(2026, 11, 27, 8, 59, tzinfo=timezone.utc))
        self.assertEqual(held.status, "override-held")
        self.assertEqual(self.backend.setter_calls, [("display7", 4500, 1500)])

        expired = self.run_at(datetime(2026, 11, 27, 9, 1, tzinfo=timezone.utc))
        self.assertEqual(expired.status, "applied")
        self.assertEqual(self.backend.current, 7000)

    def test_expired_override_matching_schedule_is_persistently_cleared(self):
        self.backend.current = 4500
        expiry = self.now.timestamp() - 1
        self.store.save(
            RuntimeState(
                DisplaySelector("External monitor", False),
                10000,
                last_requested=4500,
                override_value=4500,
                override_until=expiry,
            )
        )

        with patch.object(self.store, "_save_locked", wraps=self.store._save_locked) as save:
            result = self.run_at()

        self.assertEqual(result.status, "unchanged")
        save.assert_called_once()
        state = self.load_state()
        self.assertEqual(state.last_requested, 4500)
        self.assertIsNone(state.override_value)
        self.assertIsNone(state.override_until)
        self.assertEqual(self.backend.setter_calls, [])

    def test_distinct_manual_change_restarts_override_expiry(self):
        self.run_at()
        self.backend.current = 5000
        self.run_at(datetime(2026, 11, 27, 7, 1, tzinfo=timezone.utc))
        self.backend.current = 5500
        result = self.run_at(datetime(2026, 11, 27, 7, 3, tzinfo=timezone.utc))
        self.assertEqual(result.status, "manual-override")
        self.assertEqual(
            self.load_state().override_until,
            datetime(2026, 11, 27, 9, 3, tzinfo=timezone.utc).timestamp(),
        )
        held = self.run_at(datetime(2026, 11, 27, 9, 2, tzinfo=timezone.utc))
        self.assertEqual(held.status, "override-held")

    def test_manual_change_to_zero_is_preserved_during_hold(self):
        self.run_at()
        self.backend.current = 0
        result = self.run_at(datetime(2026, 11, 27, 7, 1, tzinfo=timezone.utc))
        self.assertEqual(result.status, "manual-override")
        self.assertEqual(self.backend.current, 0)
        self.assertEqual(self.load_state().override_value, 0)

    def test_display_selector_requires_exactly_one_label_and_internal_match(self):
        self.backend.displays = (
            DisplayInfo("display0", "External monitor", True),
        )
        with self.assertRaises(DisplaySelectionError):
            self.run_at()
        self.assertEqual(self.backend.setter_calls, [])

        self.backend.displays = (
            DisplayInfo("display0", "External monitor", False),
            DisplayInfo("display1", "External monitor", False),
        )
        with self.assertRaises(DisplaySelectionError):
            self.run_at()
        self.assertEqual(self.backend.setter_calls, [])

    def test_no_display_fails_closed(self):
        self.backend.displays = ()
        with self.assertRaises(DisplaySelectionError):
            self.run_at()
        self.assertEqual(self.backend.setter_calls, [])

    def test_dry_run_does_not_create_state_or_call_setter(self):
        state_directory = Path(self.store.directory)
        result = self.run_at(dry_run=True)
        self.assertEqual(result.status, "dry-run")
        self.assertEqual(result.current, 1500)
        self.assertEqual(result.target, 4500)
        self.assertEqual(self.backend.setter_calls, [])
        self.assertEqual(self.backend.read_calls, 0)
        self.assertFalse(state_directory.exists())

    def test_dry_run_does_not_require_xdg_runtime_dir(self):
        result = run_once(
            config_path=self.config_path,
            dry_run=True,
            backend=self.backend,
            clock=lambda: self.now,
            environ={},
        )
        self.assertEqual(result.status, "dry-run")

    def test_lock_contention_skips_without_display_discovery(self):
        with self.store.locked() as acquired:
            self.assertTrue(acquired)
            result = self.run_at()
            self.assertEqual(result.status, "skipped-locked")
        self.assertEqual(self.backend.discover_calls, 0)
        self.assertEqual(self.backend.setter_calls, [])

    def test_pending_write_target_already_observed_is_reconciled(self):
        self.store.save(RuntimeState(
            DisplaySelector("External monitor", False),
            10000,
            last_requested=1500,
            pending_previous=1500,
            pending_target=4000,
        ))
        self.backend.current = 4000
        result = self.run_at()
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.backend.setter_calls, [("display7", 4500, 4000)])
        self.assertEqual(self.load_state().last_requested, 4500)

    def test_pending_write_retries_current_schedule_if_previous_value_remains(self):
        self.store.save(RuntimeState(
            DisplaySelector("External monitor", False),
            10000,
            last_requested=1500,
            pending_previous=1500,
            pending_target=4000,
        ))
        result = self.run_at()
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.backend.setter_calls, [("display7", 4500, 1500)])

    def test_pending_write_unexpected_value_becomes_manual_override(self):
        self.store.save(RuntimeState(
            DisplaySelector("External monitor", False),
            10000,
            last_requested=1500,
            pending_previous=1500,
            pending_target=4000,
        ))
        self.backend.current = 5500
        result = self.run_at()
        self.assertEqual(result.status, "manual-override")
        self.assertEqual(self.backend.setter_calls, [])
        self.assertEqual(self.load_state().override_value, 5500)

    def test_setter_failure_leaves_recoverable_pending_intent(self):
        self.backend.setter_error = DBusCallError("simulated failure")
        with self.assertRaises(DBusCallError):
            self.run_at()
        state = self.load_state()
        self.assertEqual(state.pending_previous, 1500)
        self.assertEqual(state.pending_target, 4500)

        self.backend.setter_error = None
        self.backend.current = 4500
        result = self.run_at(datetime(2026, 11, 27, 7, 1, tzinfo=timezone.utc))
        self.assertEqual(result.status, "applied")
        self.assertEqual(self.load_state().last_requested, 4600)

    def test_race_between_observation_and_setter_preserves_external_change(self):
        self.backend.race_to = 5200
        result = self.run_at()
        self.assertEqual(result.status, "manual-override")
        self.assertEqual(self.backend.current, 5200)
        self.assertEqual(self.backend.setter_calls, [])
        self.assertEqual(self.load_state().override_value, 5200)

    def test_corrupt_state_fails_closed_without_setter(self):
        self.store._ensure_directory()
        state_path = Path(self.store.directory) / self.store._state_filename(
            DisplaySelector("External monitor", False)
        )
        state_path.write_text("{broken", encoding="utf-8")
        os.chmod(state_path, 0o600)
        with self.assertRaises(StateError):
            self.run_at()
        self.assertEqual(self.backend.setter_calls, [])

    def test_backend_failure_during_discovery_fails_without_state_write(self):
        self.backend.discovery_error = DBusCallError("bus unavailable")
        with self.assertRaises(DBusCallError):
            self.run_at()
        self.assertEqual(list(Path(self.store.directory).glob("state-*.json")), [])
        self.assertEqual(self.backend.setter_calls, [])

    def test_invalid_config_fails_before_backend_discovery(self):
        self.config_path.write_text(CONFIG.replace("is_internal = false", "is_internal = 0"))
        with self.assertRaises(ValueError):
            self.run_at()
        self.assertEqual(self.backend.discover_calls, 0)
        self.assertEqual(self.backend.setter_calls, [])

    def test_missing_runtime_directory_fails_before_backend_discovery(self):
        with self.assertRaises(StateError):
            run_once(
                config_path=self.config_path,
                backend=self.backend,
                clock=lambda: self.now,
                environ={},
            )
        self.assertEqual(self.backend.discover_calls, 0)
        self.assertEqual(self.backend.setter_calls, [])

    def test_default_config_path_honors_only_absolute_xdg_config_home(self):
        self.assertEqual(
            default_config_path({"XDG_CONFIG_HOME": "/tmp/config"}),
            str(Path("/tmp/config/scheduled-brightness/config.toml")),
        )
        self.assertEqual(
            default_config_path({"XDG_CONFIG_HOME": "relative"}),
            str(Path.home() / ".config/scheduled-brightness/config.toml"),
        )

    def test_main_preserves_info_output_for_read_only_invocation(self):
        stderr = io.StringIO()
        with patch(
            "scheduled_brightness.controller.run_once",
            return_value=type("Result", (), {
                "status": "dry-run",
                "display_label": "External monitor",
                "current": 1500,
                "target": 4500,
                "detail": "read-only evaluation",
            })(),
        ), redirect_stderr(stderr):
            result = main(["--dry-run", "--config", str(self.config_path)])

        self.assertEqual(result, 0)
        self.assertEqual(
            stderr.getvalue(),
            "INFO: dry-run: External monitor; current=1500 target=4500; read-only evaluation\n",
        )

    def test_main_preserves_argparse_help(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout), self.assertRaises(SystemExit) as caught:
            main(["--help"])

        self.assertEqual(caught.exception.code, 0)
        self.assertIn("Evaluate and apply one time-of-day brightness target", stdout.getvalue())
        self.assertIn("--config", stdout.getvalue())
        self.assertIn("--dry-run", stdout.getvalue())

    def test_main_reports_controller_errors_without_logging_dependency(self):
        stderr = io.StringIO()
        with patch(
            "scheduled_brightness.controller.run_once",
            side_effect=ControllerError("simulated failure"),
        ), redirect_stderr(stderr):
            result = main([])

        self.assertEqual(result, 1)
        self.assertEqual(stderr.getvalue(), "ERROR: simulated failure\n")

    def test_naive_clock_is_rejected(self):
        with self.assertRaises(ControllerError):
            self.run_at(datetime(2026, 11, 27, 7, 0))


if __name__ == "__main__":
    unittest.main()
