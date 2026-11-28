from __future__ import annotations

import io
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest

from scheduled_brightness.config import Schedule, load_controller_config, parse_controller_config
from scheduled_brightness.powerdevil import DisplayInfo
from scheduled_brightness.setup import (
    SetupError,
    render_config,
    run_setup,
    write_config,
)


class FakeBackend:
    def __init__(self, displays):
        self.displays = tuple(displays)
        self.setter_calls = 0

    def discover_displays(self):
        return self.displays

    def set_brightness(self, *args, **kwargs):
        self.setter_calls += 1
        raise AssertionError("setup must never call the brightness setter")


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name) / "home"
        self.home.mkdir(mode=0o700)
        self.config = self.home / ".config" / "scheduled-brightness" / "config.toml"
        self.display = DisplayInfo("display0", "Example External Display", False)

    def _inputs(self, values):
        iterator = iter(values)
        return lambda _prompt: next(iterator)

    def test_render_config_escapes_display_label_and_round_trips(self):
        display = DisplayInfo("display0", 'Desk "Panel" \\ A', False)
        text = render_config(display, Schedule(70, 20, 10, 360, 1080, 120))
        config = parse_controller_config(text)
        self.assertEqual(config.display.label, display.label)
        self.assertEqual(config.schedule.day, 70)

    def test_write_config_creates_private_file_and_safe_parent(self):
        content = render_config(self.display, Schedule(70, 20, 10, 360, 1080, 120))
        saved = write_config(self.config, content)
        self.assertEqual(saved, self.config)
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
        self.assertEqual(
            load_controller_config(saved).display.label,
            self.display.label,
        )

    def test_write_config_refuses_to_overwrite_without_explicit_consent(self):
        original = (
            '[brightness]\nday = 70\nnight = 20\nminimum = 10\n\n'
            '[schedule]\nmorning_start = "06:00"\nevening_start = "18:00"\n'
            'transition_minutes = 120\ncurve = "smoothstep"\n\n'
            '[display]\nlabel = "First"\nis_internal = false\n'
        )
        replacement = original.replace('"First"', '"Second"')
        write_config(self.config, original)
        with self.assertRaisesRegex(SetupError, "already exists"):
            write_config(self.config, replacement)
        self.assertEqual(load_controller_config(self.config).display.label, "First")

    def test_write_config_replaces_only_when_requested(self):
        original = (
            '[brightness]\nday = 70\nnight = 20\nminimum = 10\n\n'
            '[schedule]\nmorning_start = "06:00"\nevening_start = "18:00"\n'
            'transition_minutes = 120\ncurve = "smoothstep"\n\n'
            '[display]\nlabel = "First"\nis_internal = false\n'
        )
        replacement = original.replace('"First"', '"Second"')
        write_config(self.config, original)
        write_config(self.config, replacement, replace=True)
        self.assertEqual(load_controller_config(self.config).display.label, "Second")
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)

    def test_write_config_does_not_overwrite_a_concurrent_change_after_confirmation(self):
        original = render_config(self.display, Schedule(70, 20, 10, 360, 1080, 120))
        concurrent = render_config(self.display, Schedule(65, 25, 10, 360, 1080, 120))
        replacement = render_config(self.display, Schedule(60, 20, 10, 360, 1080, 120))
        write_config(self.config, original)
        write_config(self.config, concurrent, replace=True)
        with self.assertRaisesRegex(SetupError, "changed after replacement was confirmed"):
            write_config(
                self.config,
                replacement,
                replace=True,
                expected_existing=original.encode("utf-8"),
            )
        self.assertEqual(
            load_controller_config(self.config).schedule.day,
            65,
        )

    def test_write_config_refuses_symlinked_file_and_parent(self):
        target = self.home / "target.toml"
        target.write_text("keep", encoding="utf-8")
        self.config.parent.mkdir(parents=True)
        self.config.symlink_to(target)
        valid = render_config(self.display, Schedule(70, 20, 10, 360, 1080, 120))
        with self.assertRaises(SetupError):
            write_config(self.config, valid, replace=True)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")

        link_parent = self.home / "linked-config"
        real_parent = self.home / "real-config"
        real_parent.mkdir()
        link_parent.symlink_to(real_parent, target_is_directory=True)
        with self.assertRaises(SetupError):
            write_config(link_parent / "config.toml", valid)
        self.assertFalse((real_parent / "config.toml").exists())

    def test_setup_wizard_uses_defaults_and_never_calls_setter(self):
        backend = FakeBackend([self.display])
        output = io.StringIO()
        result = run_setup(
            backend=backend,
            input_fn=self._inputs(["", "", "", "", "", ""]),
            output=output,
            config_path=self.config,
        )
        self.assertEqual(result, 0)
        config = load_controller_config(self.config)
        self.assertEqual(config.schedule.day, 70)
        self.assertEqual(config.schedule.night, 20)
        self.assertEqual(config.schedule.minimum, 10)
        self.assertEqual(config.schedule.morning_start, 360)
        self.assertEqual(config.schedule.evening_start, 1080)
        self.assertEqual(config.schedule.transition_minutes, 120)
        self.assertEqual(config.display.label, self.display.label)
        self.assertEqual(backend.setter_calls, 0)
        self.assertIn("scheduler is still disabled", output.getvalue())

    def test_setup_wizard_selects_display_and_accepts_custom_values(self):
        internal = DisplayInfo("display0", "Built-in panel", True)
        external = DisplayInfo("display1", "Desk display", False)
        backend = FakeBackend([internal, external])
        output = io.StringIO()
        result = run_setup(
            backend=backend,
            input_fn=self._inputs(["2", "65", "25", "10", "07:00", "19:00", "90"]),
            output=output,
            config_path=self.config,
        )
        self.assertEqual(result, 0)
        config = load_controller_config(self.config)
        self.assertEqual(config.display.label, "Desk display")
        self.assertFalse(config.display.is_internal)
        self.assertEqual(config.schedule.morning_start, 420)
        self.assertEqual(config.schedule.evening_start, 1140)
        self.assertEqual(config.schedule.transition_minutes, 90)
        self.assertEqual(backend.setter_calls, 0)

    def test_setup_rejects_duplicate_display_selectors(self):
        backend = FakeBackend([
            DisplayInfo("display0", "Same display", False),
            DisplayInfo("display1", "Same display", False),
        ])
        with self.assertRaisesRegex(SetupError, "duplicate"):
            run_setup(backend=backend, output=io.StringIO(), config_path=self.config)
        self.assertFalse(self.config.exists())

    def test_setup_rejects_no_displays(self):
        with self.assertRaisesRegex(SetupError, "did not report any displays"):
            run_setup(
                backend=FakeBackend([]),
                output=io.StringIO(),
                config_path=self.config,
            )

    def test_setup_preserves_existing_config_when_replacement_is_not_confirmed(self):
        original = render_config(
            self.display,
            Schedule(70, 20, 10, 360, 1080, 120),
        )
        write_config(self.config, original)
        backend = FakeBackend([self.display])
        values = ["", "", "", "", "", "", "no"]
        result = run_setup(
            backend=backend,
            input_fn=self._inputs(values),
            output=io.StringIO(),
            config_path=self.config,
        )
        self.assertEqual(result, 1)
        self.assertEqual(self.config.read_text(encoding="utf-8"), original)

    def test_setup_replaces_existing_config_only_after_exact_confirmation(self):
        original = render_config(
            self.display,
            Schedule(70, 20, 10, 360, 1080, 120),
        )
        write_config(self.config, original)
        backend = FakeBackend([self.display])
        values = ["60", "25", "10", "07:00", "19:00", "90", "REPLACE"]
        result = run_setup(
            backend=backend,
            input_fn=self._inputs(values),
            output=io.StringIO(),
            config_path=self.config,
        )
        self.assertEqual(result, 0)
        self.assertEqual(load_controller_config(self.config).schedule.day, 60)
        self.assertEqual(backend.setter_calls, 0)


if __name__ == "__main__":
    unittest.main()
