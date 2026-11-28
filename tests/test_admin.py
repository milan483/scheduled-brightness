from __future__ import annotations

import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scheduled_brightness import admin
from scheduled_brightness.config import Schedule
from scheduled_brightness.deployment import DeploymentError, InstallPaths, UNIT_FILES
from scheduled_brightness.powerdevil import DisplayInfo
from scheduled_brightness.setup import render_config, write_config
from scheduled_brightness.deployment import UnitStatus


class FakeBackend:
    def __init__(self, displays):
        self.displays = tuple(displays)
        self.setter_calls = 0

    def discover_displays(self):
        return self.displays

    def set_brightness(self, *args, **kwargs):
        self.setter_calls += 1
        raise AssertionError("diagnostics and scheduler controls must not call the setter")


class FakeSystemd:
    def __init__(self, paths, *, timer_active="inactive", timer_enabled="disabled",
                 service_active="inactive"):
        self.paths = paths
        self.states = {
            UNIT_FILES[0]: UnitStatus(
                service_active, "static", str(paths.unit_directory / UNIT_FILES[0])
            ),
            UNIT_FILES[1]: UnitStatus(
                timer_active, timer_enabled, str(paths.unit_directory / UNIT_FILES[1])
            ),
        }
        self.enable_calls = 0
        self.disable_calls = 0

    def inspect(self):
        return dict(self.states)

    def validate_states(self, states):
        if set(states) != set(UNIT_FILES):
            raise AssertionError("unexpected unit set")

    def enable_timer(self):
        self.enable_calls += 1
        self.states[UNIT_FILES[1]] = UnitStatus(
            "active", "enabled", str(self.paths.unit_directory / UNIT_FILES[1])
        )

    def disable_timer(self):
        self.disable_calls += 1
        self.states[UNIT_FILES[1]] = UnitStatus(
            "inactive", "disabled", str(self.paths.unit_directory / UNIT_FILES[1])
        )


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name) / "home"
        self.home.mkdir(mode=0o700)
        self.paths = InstallPaths.under_home(self.home)
        self.display = DisplayInfo("display0", "Example External Display", False)
        self.backend = FakeBackend([self.display])
        self.systemd = FakeSystemd(self.paths)
        self.config = render_config(
            self.display,
            Schedule(70, 20, 10, 360, 1080, 120),
        )

    def _write_config(self):
        write_config(self.paths.config_file, self.config)

    def test_enable_previews_and_requires_explicit_confirmation(self):
        self._write_config()
        preview_calls = []
        result = admin.enable_scheduler(
            paths=self.paths,
            systemd=self.systemd,
            backend=self.backend,
            verify_install=lambda: None,
            preview=lambda: preview_calls.append(True) or 0,
            confirm=lambda _prompt: False,
            output=io.StringIO(),
        )
        self.assertEqual(result, 1)
        self.assertEqual(preview_calls, [True])
        self.assertEqual(self.systemd.enable_calls, 0)
        self.assertEqual(self.backend.setter_calls, 0)

    def test_enable_requires_valid_display_and_preview_before_activation(self):
        self._write_config()
        verification_calls = []
        result = admin.enable_scheduler(
            paths=self.paths,
            systemd=self.systemd,
            backend=self.backend,
            verify_install=lambda: verification_calls.append(True),
            preview=lambda: 0,
            confirm=lambda prompt: prompt.startswith("Type 'enable'"),
            output=io.StringIO(),
        )
        self.assertEqual(result, 0)
        self.assertEqual(verification_calls, [True])
        self.assertEqual(self.systemd.enable_calls, 1)
        self.assertEqual(self.systemd.states[UNIT_FILES[1]].enabled, "enabled")
        self.assertEqual(self.backend.setter_calls, 0)

    def test_enable_verifies_install_before_preview_and_confirmation(self):
        self._write_config()
        events = []
        result = admin.enable_scheduler(
            paths=self.paths,
            systemd=self.systemd,
            backend=self.backend,
            verify_install=lambda: events.append("verify"),
            preview=lambda: events.append("preview") or 0,
            confirm=lambda _prompt: events.append("confirm") or True,
            output=io.StringIO(),
        )
        self.assertEqual(result, 0)
        self.assertEqual(events, ["verify", "preview", "confirm"])
        self.assertEqual(self.systemd.enable_calls, 1)

    def test_enable_aborts_when_preview_fails(self):
        self._write_config()
        result = admin.enable_scheduler(
            paths=self.paths,
            systemd=self.systemd,
            backend=self.backend,
            verify_install=lambda: None,
            preview=lambda: 1,
            confirm=lambda _prompt: True,
            output=io.StringIO(),
        )
        self.assertEqual(result, 1)
        self.assertEqual(self.systemd.enable_calls, 0)

    def test_enable_aborts_when_configured_display_is_ambiguous(self):
        self._write_config()
        backend = FakeBackend([self.display, DisplayInfo("display1", self.display.label, False)])
        result = admin.enable_scheduler(
            paths=self.paths,
            systemd=self.systemd,
            backend=backend,
            verify_install=lambda: None,
            preview=lambda: 0,
            confirm=lambda _prompt: True,
            output=io.StringIO(),
        )
        self.assertEqual(result, 1)
        self.assertEqual(self.systemd.enable_calls, 0)

    def test_enable_aborts_when_installation_integrity_fails(self):
        self._write_config()
        result = admin.enable_scheduler(
            paths=self.paths,
            systemd=self.systemd,
            backend=self.backend,
            verify_install=lambda: (_ for _ in ()).throw(
                DeploymentError("managed launcher was modified")
            ),
            preview=lambda: 0,
            confirm=lambda _prompt: True,
            output=io.StringIO(),
        )
        self.assertEqual(result, 1)
        self.assertEqual(self.systemd.enable_calls, 0)

    def test_enable_aborts_without_configuration(self):
        result = admin.enable_scheduler(
            paths=self.paths,
            systemd=self.systemd,
            backend=self.backend,
            verify_install=lambda: None,
            preview=lambda: 0,
            confirm=lambda _prompt: True,
            output=io.StringIO(),
        )
        self.assertEqual(result, 1)
        self.assertEqual(self.systemd.enable_calls, 0)

    def test_disable_stops_only_timer_and_leaves_running_oneshot_alone(self):
        self.systemd = FakeSystemd(
            self.paths,
            timer_active="active",
            timer_enabled="enabled",
            service_active="active",
        )
        result = admin.disable_scheduler(
            paths=self.paths,
            systemd=self.systemd,
            confirm=lambda prompt: prompt.startswith("Type 'disable'"),
            output=io.StringIO(),
        )
        self.assertEqual(result, 0)
        self.assertEqual(self.systemd.disable_calls, 1)
        self.assertEqual(self.systemd.states[UNIT_FILES[1]].active, "inactive")
        self.assertEqual(self.systemd.states[UNIT_FILES[0]].active, "active")

    def test_disable_cancel_leaves_timer_unchanged(self):
        self.systemd = FakeSystemd(
            self.paths,
            timer_active="active",
            timer_enabled="enabled",
        )
        result = admin.disable_scheduler(
            paths=self.paths,
            systemd=self.systemd,
            confirm=lambda _prompt: False,
            output=io.StringIO(),
        )
        self.assertEqual(result, 1)
        self.assertEqual(self.systemd.disable_calls, 0)
        self.assertEqual(self.systemd.states[UNIT_FILES[1]].active, "active")

    def test_status_is_read_only_and_reports_unit_state(self):
        self._write_config()
        output = io.StringIO()
        result = admin.status(
            paths=self.paths,
            systemd=self.systemd,
            output=output,
        )
        self.assertEqual(result, 0)
        self.assertIn("Configuration: valid", output.getvalue())
        self.assertIn("active=inactive", output.getvalue())
        self.assertEqual(self.systemd.enable_calls, 0)
        self.assertEqual(self.systemd.disable_calls, 0)
        self.assertEqual(self.backend.setter_calls, 0)

    def test_doctor_reports_valid_setup_without_writing_or_setting_brightness(self):
        self._write_config()
        output = io.StringIO()
        with (
            patch("scheduled_brightness.admin.os.path.isfile", return_value=True),
            patch("scheduled_brightness.admin.os.access", return_value=True),
        ):
            result = admin.doctor(
                paths=self.paths,
                systemd=self.systemd,
                backend=self.backend,
                output=output,
            )
        self.assertEqual(result, 0, output.getvalue())
        self.assertIn("[PASS] configuration: valid", output.getvalue())
        self.assertIn("[PASS] display selection", output.getvalue())
        self.assertIn("No brightness setter was called", output.getvalue())
        self.assertEqual(self.backend.setter_calls, 0)
        self.assertEqual(self.systemd.enable_calls, 0)

    def test_status_fails_if_timer_is_active_without_configuration(self):
        self.systemd = FakeSystemd(
            self.paths,
            timer_active="active",
            timer_enabled="enabled",
        )
        result = admin.status(
            paths=self.paths,
            systemd=self.systemd,
            output=io.StringIO(),
        )
        self.assertEqual(result, 1)

    def test_doctor_detects_corrupt_installation_manifest_without_repairing_it(self):
        self._write_config()
        for directory in (
            self.paths.application_root / "scheduled_brightness",
            self.paths.unit_directory,
            self.paths.bin_directory,
            self.paths.manifest_directory,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self.paths.manifest_directory.chmod(0o700)
        self.paths.manifest_file.write_text("{broken", encoding="utf-8")
        self.paths.manifest_file.chmod(0o600)
        before = self.paths.manifest_file.read_bytes()
        output = io.StringIO()
        with (
            patch("scheduled_brightness.admin.os.path.isfile", return_value=True),
            patch("scheduled_brightness.admin.os.access", return_value=True),
        ):
            result = admin.doctor(
                paths=self.paths,
                systemd=self.systemd,
                backend=self.backend,
                output=output,
            )
        self.assertEqual(result, 1)
        self.assertIn("[FAIL] installation integrity", output.getvalue())
        self.assertEqual(self.paths.manifest_file.read_bytes(), before)
        self.assertEqual(self.backend.setter_calls, 0)

    def test_doctor_fails_when_display_selector_does_not_match(self):
        self._write_config()
        backend = FakeBackend([DisplayInfo("display0", "Different display", False)])
        with (
            patch("scheduled_brightness.admin.os.path.isfile", return_value=True),
            patch("scheduled_brightness.admin.os.access", return_value=True),
        ):
            result = admin.doctor(
                paths=self.paths,
                systemd=self.systemd,
                backend=backend,
                output=io.StringIO(),
            )
        self.assertEqual(result, 1)
        self.assertEqual(backend.setter_calls, 0)


if __name__ == "__main__":
    unittest.main()
