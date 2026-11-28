import json
import unittest
from unittest.mock import patch
from unittest.mock import Mock

import scheduled_brightness.powerdevil as powerdevil_module
from scheduled_brightness.powerdevil import (
    BackendTimeout,
    CommandResult,
    CommandTimeout,
    BrightnessChanged,
    BackendUnavailable,
    BrightnessState,
    DBusCallError,
    DisplayInfo,
    DisplaySnapshot,
    DisplayUnavailable,
    PowerDevilBackend,
    ProtocolError,
    _run_process,
    percent_to_native,
)


def property_value(signature, value):
    return {"type": signature, "data": value}


def properties_reply(properties):
    return json.dumps({"type": "a{sv}", "data": [properties]}) + "\n"


def completed(stdout="", stderr="", returncode=0):
    return CommandResult(
        args=["busctl"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


class ProcessRunnerTests(unittest.TestCase):
    def test_posix_spawn_runner_captures_output_and_exit_status(self):
        result = _run_process(
            [
                "/usr/bin/python3",
                "-c",
                "import sys; print('stdout'); print('stderr', file=sys.stderr); raise SystemExit(7)",
            ],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stdout, "stdout\n")
        self.assertEqual(result.stderr, "stderr\n")

    def test_posix_spawn_runner_closes_inherited_file_descriptors(self):
        import os

        descriptor = os.open("/dev/null", os.O_RDONLY)
        try:
            os.set_inheritable(descriptor, True)
            info = os.fstat(descriptor)
            result = _run_process(
                [
                    "/usr/bin/python3",
                    "-S",
                    "-c",
                    "import os, sys\n"
                    "fd = int(sys.argv[1])\n"
                    "expected = (int(sys.argv[2]), int(sys.argv[3]))\n"
                    "try:\n actual = os.fstat(fd)\n"
                    "except OSError:\n actual = None\n"
                    "print('inherited' if actual and (actual.st_dev, actual.st_ino) == expected else 'closed')",
                    str(descriptor),
                    str(info.st_dev),
                    str(info.st_ino),
                ],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "closed\n")
        finally:
            os.close(descriptor)

    def test_posix_spawn_runner_captures_output_larger_than_pipe_buffer(self):
        result = _run_process(
            ["/usr/bin/python3", "-S", "-c", "print('x' * 131072)"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(result.stdout), 131073)

    def test_subprocess_fallback_closes_inherited_file_descriptors(self):
        import os

        descriptor = os.open("/dev/null", os.O_RDONLY)
        try:
            os.set_inheritable(descriptor, True)
            info = os.fstat(descriptor)
            with patch.object(powerdevil_module, "_POSIX_SPAWN_CLOSEFROM", None):
                result = _run_process(
                    [
                        "/usr/bin/python3",
                        "-S",
                        "-c",
                        "import os, sys\n"
                        "fd = int(sys.argv[1])\n"
                        "expected = (int(sys.argv[2]), int(sys.argv[3]))\n"
                        "try:\n actual = os.fstat(fd)\n"
                        "except OSError:\n actual = None\n"
                        "print('inherited' if actual and (actual.st_dev, actual.st_ino) == expected else 'closed')",
                        str(descriptor),
                        str(info.st_dev),
                        str(info.st_ino),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                    check=False,
                )
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "closed\n")
        finally:
            os.close(descriptor)

    def test_subprocess_fallback_preserves_timeout_behavior(self):
        with patch.object(powerdevil_module, "_POSIX_SPAWN_CLOSEFROM", None):
            with self.assertRaises(CommandTimeout):
                _run_process(
                    ["/usr/bin/python3", "-S", "-c", "import time; time.sleep(5)"],
                    capture_output=True,
                    text=True,
                    timeout=0.05,
                    check=False,
                )

    def test_posix_spawn_runner_kills_timed_out_process(self):
        with self.assertRaises(CommandTimeout):
            _run_process(
                ["/usr/bin/python3", "-c", "import time; time.sleep(5)"],
                capture_output=True,
                text=True,
                timeout=0.05,
                check=False,
            )

    def test_posix_spawn_runner_does_not_interpret_shell_metacharacters(self):
        result = _run_process(
            ["/usr/bin/printf", "%s", "$(touch /tmp/should-not-exist)"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "$(touch /tmp/should-not-exist)")


class PercentConversionTests(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(percent_to_native(1, 10000), 100)
        self.assertEqual(percent_to_native(100, 10000), 10000)
        self.assertEqual(percent_to_native(15, 10000), 1500)

    def test_rounds_to_nearest_with_half_up_ties(self):
        self.assertEqual(percent_to_native(50, 3), 2)
        self.assertEqual(percent_to_native(25, 6), 2)
        self.assertEqual(percent_to_native(75, 6), 5)

    def test_small_native_range_never_requests_zero(self):
        self.assertEqual(percent_to_native(1, 1), 1)
        self.assertEqual(percent_to_native(1, 10), 1)

    def test_rejects_invalid_percentages_and_maxima(self):
        for percent in (0, 101, -1, True, 1.0, "50"):
            with self.subTest(percent=percent), self.assertRaises(ValueError):
                percent_to_native(percent, 10000)
        for maximum in (0, -1, True, 1.0, "10000"):
            with self.subTest(maximum=maximum), self.assertRaises(ValueError):
                percent_to_native(50, maximum)


class ValueObjectTests(unittest.TestCase):
    def test_display_path_is_derived_from_validated_dynamic_name(self):
        display = DisplayInfo("display0", "External monitor", False)
        self.assertEqual(
            display.object_path,
            "/org/kde/ScreenBrightness/display0",
        )

    def test_display_rejects_invalid_name_or_metadata(self):
        for name in ("", "../display0", "display/0", "display-0", "displayé", "显示器"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                DisplayInfo(name, "Monitor", False)
        with self.assertRaises(ValueError):
            DisplayInfo("display0", 123, False)
        with self.assertRaises(ValueError):
            DisplayInfo("display0", "Monitor", 0)

    def test_brightness_state_accepts_zero_but_validates_native_range(self):
        self.assertEqual(BrightnessState(0, 10000), BrightnessState(0, 10000))
        for value, maximum in (
            (-1, 10000),
            (10001, 10000),
            (0, 0),
            (True, 10000),
            (1, False),
        ):
            with self.subTest(value=value, maximum=maximum):
                with self.assertRaises(ValueError):
                    BrightnessState(value, maximum)


class PowerDevilBackendTests(unittest.TestCase):
    def setUp(self):
        self.runner = Mock()
        self.backend = PowerDevilBackend(runner=self.runner)
        self.display = DisplayInfo("display0", "Example monitor", False)

    def test_discover_one_display(self):
        self.runner.side_effect = [
            completed(properties_reply({
                "DisplaysDBusNames": property_value("as", ["display0"]),
            })),
            completed(properties_reply({
                "Label": property_value("s", "Example External Display"),
                "IsInternal": property_value("b", False),
                "Brightness": property_value("i", 1500),
                "MaxBrightness": property_value("i", 10000),
            })),
        ]

        displays = self.backend.discover_displays()

        self.assertEqual(
            displays,
            (DisplayInfo("display0", "Example External Display", False),),
        )
        manager_command = self.runner.call_args_list[0].args[0]
        self.assertEqual(
            manager_command,
            [
                "busctl",
                "--user",
                "--no-pager",
                "--auto-start=no",
                "--json=short",
                "call",
                "org.kde.Solid.PowerManagement",
                "/org/kde/ScreenBrightness",
                "org.freedesktop.DBus.Properties",
                "GetAll",
                "s",
                "org.kde.ScreenBrightness",
            ],
        )
        display_command = self.runner.call_args_list[1].args[0]
        self.assertIn("/org/kde/ScreenBrightness/display0", display_command)
        self.assertEqual(
            display_command[-3:],
            ["GetAll", "s", "org.kde.ScreenBrightness.Display"],
        )

    def test_discover_multiple_displays_dynamically(self):
        self.runner.side_effect = [
            completed(properties_reply({
                "DisplaysDBusNames": property_value("as", ["display0", "display1"]),
            })),
            completed(properties_reply({
                "Label": property_value("s", "Internal panel"),
                "IsInternal": property_value("b", True),
            })),
            completed(properties_reply({
                "Label": property_value("s", "External monitor"),
                "IsInternal": property_value("b", False),
            })),
        ]

        displays = self.backend.discover_displays()

        self.assertEqual(
            [display.dbus_name for display in displays],
            ["display0", "display1"],
        )
        self.assertEqual(
            [display.is_internal for display in displays],
            [True, False],
        )
        self.assertIn(
            "/org/kde/ScreenBrightness/display1",
            self.runner.call_args_list[2].args[0],
        )

    def test_no_displays_returns_empty_tuple_without_child_calls(self):
        self.runner.return_value = completed(properties_reply({
            "DisplaysDBusNames": property_value("as", []),
        }))

        self.assertEqual(self.backend.discover_displays(), ())
        self.runner.assert_called_once()

    def test_duplicate_or_invalid_display_names_are_rejected(self):
        for names in (["display0", "display0"], ["../bad"], ["display/0"]):
            with self.subTest(names=names):
                self.runner.reset_mock()
                self.runner.return_value = completed(properties_reply({
                    "DisplaysDBusNames": property_value("as", names),
                }))
                with self.assertRaises(ProtocolError):
                    self.backend.discover_displays()
                self.runner.assert_called_once()

    def test_discovery_rejects_malformed_json_and_wrong_signature(self):
        for output in (
            "not-json\n",
            properties_reply({
                "DisplaysDBusNames": property_value("s", "display0"),
            }),
        ):
            with self.subTest(output=output):
                self.runner.reset_mock()
                self.runner.return_value = completed(output)
                with self.assertRaises(ProtocolError):
                    self.backend.discover_displays()

    def test_discovery_rejects_unexpected_number_of_json_records(self):
        self.runner.return_value = completed(
            properties_reply({
                "DisplaysDBusNames": property_value("as", ["display0"]),
            }) + "{}\n"
        )
        with self.assertRaises(ProtocolError):
            self.backend.discover_displays()

    def test_discovery_rejects_missing_or_invalid_required_metadata(self):
        for properties in (
            {"Label": property_value("s", "Monitor")},
            {
                "Label": property_value("s", "Monitor"),
                "IsInternal": property_value("s", "false"),
            },
            {
                "Label": property_value("s", 12),
                "IsInternal": property_value("b", False),
            },
        ):
            with self.subTest(properties=properties):
                self.runner.side_effect = [
                    completed(properties_reply({
                        "DisplaysDBusNames": property_value("as", ["display0"]),
                    })),
                    completed(properties_reply(properties)),
                ]
                with self.assertRaises(ProtocolError):
                    self.backend.discover_displays()

    def test_discover_display_snapshots_reads_metadata_and_brightness_together(self):
        self.runner.side_effect = [
            completed(properties_reply({
                "DisplaysDBusNames": property_value("as", ["display0"]),
            })),
            completed(properties_reply({
                "Label": property_value("s", "Example External Display"),
                "IsInternal": property_value("b", False),
                "Brightness": property_value("i", 1500),
                "MaxBrightness": property_value("i", 10000),
            })),
        ]

        snapshots = self.backend.discover_display_snapshots()

        self.assertEqual(
            snapshots,
            (
                DisplaySnapshot(
                    DisplayInfo("display0", "Example External Display", False),
                    BrightnessState(1500, 10000),
                ),
            ),
        )
        self.assertEqual(self.runner.call_count, 2)
        display_command = self.runner.call_args_list[1].args[0]
        self.assertIn("/org/kde/ScreenBrightness/display0", display_command)

    def test_discover_display_snapshots_rejects_invalid_brightness(self):
        for brightness in (
            {},
            {
                "Brightness": property_value("u", 1500),
                "MaxBrightness": property_value("i", 10000),
            },
            {
                "Brightness": property_value("i", 1500),
                "MaxBrightness": property_value("i", 0),
            },
        ):
            with self.subTest(brightness=brightness):
                self.runner.reset_mock()
                self.runner.side_effect = [
                    completed(properties_reply({
                        "DisplaysDBusNames": property_value("as", ["display0"]),
                    })),
                    completed(properties_reply({
                        "Label": property_value("s", "Monitor"),
                        "IsInternal": property_value("b", False),
                        **brightness,
                    })),
                ]
                with self.assertRaises(ProtocolError):
                    self.backend.discover_display_snapshots()
                self.assertEqual(self.runner.call_count, 2)

    def test_read_brightness_returns_logical_state(self):
        self.runner.return_value = completed(properties_reply({
            "Brightness": property_value("i", 1500),
            "MaxBrightness": property_value("i", 10000),
        }))

        state = self.backend.read_brightness(self.display)

        self.assertEqual(state, BrightnessState(1500, 10000))
        command = self.runner.call_args.args[0]
        self.assertEqual(
            command[-3:],
            ["GetAll", "s", "org.kde.ScreenBrightness.Display"],
        )
        self.assertIn("--json=short", command)
        self.assertIn("--auto-start=no", command)

    def test_read_brightness_accepts_zero_as_native_lowest_value(self):
        self.runner.return_value = completed(properties_reply({
            "Brightness": property_value("i", 0),
            "MaxBrightness": property_value("i", 10000),
        }))
        self.assertEqual(
            self.backend.read_brightness(self.display),
            BrightnessState(0, 10000),
        )

    def test_read_brightness_rejects_invalid_ranges_and_types(self):
        for value, maximum in (
            (-1, 10000),
            (10001, 10000),
            (1500, 0),
            (True, 10000),
            (1500, False),
        ):
            with self.subTest(value=value, maximum=maximum):
                self.runner.return_value = completed(properties_reply({
                    "Brightness": property_value("i", value),
                    "MaxBrightness": property_value("i", maximum),
                }))
                with self.assertRaises(ProtocolError):
                    self.backend.read_brightness(self.display)

    def test_read_brightness_rejects_wrong_property_signature(self):
        self.runner.return_value = completed(properties_reply({
            "Brightness": property_value("u", 1500),
            "MaxBrightness": property_value("i", 10000),
        }))
        with self.assertRaises(ProtocolError):
            self.backend.read_brightness(self.display)

    def test_read_brightness_rejects_invalid_property_map(self):
        for output in (
            json.dumps({"type": "a{sv}", "data": []}),
            json.dumps({"type": "as", "data": ["unexpected"]}),
            "{}",
        ):
            with self.subTest(output=output):
                self.runner.return_value = completed(output + "\n")
                with self.assertRaises(ProtocolError):
                    self.backend.read_brightness(self.display)

    def test_setter_uses_contextual_method_and_suppression_flag(self):
        self.runner.side_effect = [
            completed(properties_reply({
                "Brightness": property_value("i", 1500),
                "MaxBrightness": property_value("i", 10000),
            })),
            completed(),
        ]

        changed = self.backend.set_brightness(self.display, 2000)

        self.assertTrue(changed)
        self.assertEqual(self.runner.call_count, 2)
        command = self.runner.call_args_list[1].args[0]
        self.assertEqual(
            command,
            [
                "busctl",
                "--user",
                "--no-pager",
                "--auto-start=no",
                "--json=short",
                "call",
                "org.kde.Solid.PowerManagement",
                "/org/kde/ScreenBrightness/display0",
                "org.kde.ScreenBrightness.Display",
                "SetBrightnessWithContext",
                "ius",
                "2000",
                "1",
                "scheduled-brightness",
            ],
        )

    def test_redundant_write_is_skipped_after_fresh_read(self):
        self.runner.return_value = completed(properties_reply({
            "Brightness": property_value("i", 1500),
            "MaxBrightness": property_value("i", 10000),
        }))

        changed = self.backend.set_brightness(self.display, 1500)

        self.assertFalse(changed)
        self.runner.assert_called_once()

    def test_setter_rejects_invalid_target_without_calling_setter(self):
        for value in (0, -1, True, 1.0):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.backend.set_brightness(self.display, value)
        self.runner.assert_not_called()

    def test_setter_rejects_value_above_maximum_without_calling_setter(self):
        self.runner.return_value = completed(properties_reply({
            "Brightness": property_value("i", 1500),
            "MaxBrightness": property_value("i", 10000),
        }))

        with self.assertRaises(ValueError):
            self.backend.set_brightness(self.display, 10001)

        self.runner.assert_called_once()

    def test_runner_uses_bounded_capture_without_a_shell(self):
        self.runner.return_value = completed(properties_reply({
            "DisplaysDBusNames": property_value("as", []),
        }))

        self.backend.discover_displays()

        args, kwargs = self.runner.call_args
        self.assertIsInstance(args[0], list)
        self.assertEqual(
            kwargs,
            {
                "capture_output": True,
                "text": True,
                "timeout": 3.0,
                "check": False,
            },
        )

    def test_missing_busctl_is_backend_unavailable(self):
        self.runner.side_effect = FileNotFoundError

        with self.assertRaises(BackendUnavailable):
            self.backend.discover_displays()

    def test_other_process_start_errors_are_backend_unavailable(self):
        self.runner.side_effect = PermissionError("not executable")

        with self.assertRaises(BackendUnavailable):
            self.backend.discover_displays()

    def test_service_absence_is_backend_unavailable(self):
        self.runner.return_value = completed(
            stderr=(
                "Call failed: org.freedesktop.DBus.Error.ServiceUnknown: "
                "The name was not provided by any .service files"
            ),
            returncode=1,
        )

        with self.assertRaises(BackendUnavailable):
            self.backend.discover_displays()

    def test_user_bus_absence_is_backend_unavailable(self):
        self.runner.return_value = completed(
            stderr="Failed to connect to bus: No medium found",
            returncode=1,
        )

        with self.assertRaises(BackendUnavailable):
            self.backend.discover_displays()

    def test_removed_display_is_display_unavailable(self):
        self.runner.return_value = completed(
            stderr="org.freedesktop.DBus.Error.UnknownObject: Unknown object",
            returncode=1,
        )

        with self.assertRaises(DisplayUnavailable):
            self.backend.read_brightness(self.display)

    def test_other_dbus_errors_are_not_silently_ignored(self):
        self.runner.return_value = completed(
            stderr="org.freedesktop.DBus.Error.UnknownProperty: Unknown property",
            returncode=1,
        )

        with self.assertRaises(DBusCallError):
            self.backend.read_brightness(self.display)

    def test_timeout_is_reported(self):
        self.runner.side_effect = CommandTimeout

        with self.assertRaises(BackendTimeout):
            self.backend.discover_displays()

    def test_constructor_rejects_invalid_timeout(self):
        for timeout in (0, -1, float("inf"), float("nan"), True, 10**1000):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                PowerDevilBackend(timeout_seconds=timeout)

    def test_setter_aborts_when_brightness_changed_since_controller_read(self):
        self.runner.return_value = completed(properties_reply({
            "Brightness": property_value("i", 2500),
            "MaxBrightness": property_value("i", 10000),
        }))

        with self.assertRaises(BrightnessChanged) as caught:
            self.backend.set_brightness(
                self.display,
                4500,
                expected_current=1500,
            )

        self.assertEqual(caught.exception.current, BrightnessState(2500, 10000))
        self.runner.assert_called_once()

    def test_setter_rejects_expected_current_above_native_maximum(self):
        self.runner.return_value = completed(properties_reply({
            "Brightness": property_value("i", 1500),
            "MaxBrightness": property_value("i", 10000),
        }))
        with self.assertRaises(ValueError):
            self.backend.set_brightness(
                self.display,
                4500,
                expected_current=10001,
            )
        self.runner.assert_called_once()


if __name__ == "__main__":
    unittest.main()
