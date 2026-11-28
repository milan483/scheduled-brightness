from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scheduled_brightness.config import (
    ConfigError,
    ControllerConfig,
    DisplaySelector,
    Schedule,
    load_config,
    load_controller_config,
    parse_config,
    parse_controller_config,
)

EXAMPLE = Path(__file__).resolve().parents[1] / "config.example.toml"
TEXT = EXAMPLE.read_text(encoding="utf-8")


class ConfigTests(unittest.TestCase):
    def test_example(self):
        self.assertEqual(load_config(EXAMPLE), Schedule(70, 20, 10, 360, 1080, 120))

    def test_invalid_values(self):
        for original, invalid in [
            ("day = 70", "day = true"),
            ("day = 70", "day = 70.0"),
            ("day = 70", "day = 101"),
            ("day = 70", "day = 19"),
            ("night = 20", "night = 9"),
            ("minimum = 10", "minimum = 0"),
            ("transition_minutes = 120", "transition_minutes = 0"),
            ("transition_minutes = 120", "transition_minutes = 721"),
            ("transition_minutes = 120", "transition_minutes = false"),
            ('"06:00"', '"6:00"'),
            ('"06:00"', '"24:00"'),
            ('"06:00"', '"06:60"'),
            ('"06:00"', '06:00:00'),
            ('"06:00"', '" 06:00"'),
            ('"06:00"', '"０６:００"'),
            ('"06:00"', '"06:0٥"'),
            ('"smoothstep"', '"linear"'),
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ConfigError):
                parse_config(TEXT.replace(original, invalid))

    def test_missing_extra_and_wrong_tables(self):
        for invalid in [
            TEXT.replace("day = 70\n", ""),
            TEXT + "\nmisspelled = 42\n",
            TEXT + "\n[unexpected]\nx = 1\n",
            TEXT.replace("[brightness]", "[brightness_wrong]"),
            "brightness = 1\nschedule = 2",
            "",
            TEXT + "\ncurve = 'smoothstep'\n",
            "[brightness",
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ConfigError):
                parse_config(invalid)

    def test_overlap_in_both_directions(self):
        for evening in (360, 361, 359):
            with self.subTest(evening=evening), self.assertRaises(ConfigError):
                load_config(EXAMPLE)._replace(evening_start=evening)

    def test_schedule_replace_is_immutable_and_validated(self):
        schedule = load_config(EXAMPLE)
        changed = schedule._replace(day=71)
        self.assertEqual(schedule.day, 70)
        self.assertEqual(changed.day, 71)
        with self.assertRaises(ConfigError):
            schedule._replace(day=19)
        with self.assertRaises(ValueError):
            schedule._replace(unknown=1)

    def test_exactly_adjacent_transitions(self):
        self.assertEqual(Schedule(70, 20, 10, 360, 1080, 720).transition_minutes, 720)

    def test_direct_construction_is_validated(self):
        with self.assertRaises(ConfigError):
            Schedule(True, 20, 10, 360, 1080, 120)

    def test_missing_and_invalid_utf8_file(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            with self.assertRaises(ConfigError):
                load_config(path)
            path.write_bytes(b"\xff")
            with self.assertRaises(ConfigError):
                load_config(path)


    def test_controller_config_requires_exact_display_selector(self):
        config = parse_controller_config(TEXT)
        self.assertEqual(
            config,
            ControllerConfig(
                Schedule(70, 20, 10, 360, 1080, 120),
                DisplaySelector("REPLACE_WITH_EXACT_POWERDEVIL_LABEL", False),
            ),
        )

    def test_controller_config_rejects_missing_or_invalid_display(self):
        for invalid in (
            TEXT.rsplit("[display]", 1)[0],
            TEXT.replace('is_internal = false', 'is_internal = "false"'),
            TEXT.replace('label = "REPLACE_WITH_EXACT_POWERDEVIL_LABEL"', 'label = ""'),
            TEXT.replace('is_internal = false', 'is_internal = 0'),
            TEXT + chr(10) + "[display.extra]" + chr(10) + "x = 1" + chr(10),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigError):
                parse_controller_config(invalid)

    def test_schedule_parser_validates_optional_display_table(self):
        self.assertEqual(
            parse_config(TEXT),
            Schedule(70, 20, 10, 360, 1080, 120),
        )
        with self.assertRaises(ConfigError):
            parse_config(TEXT.replace('is_internal = false', 'is_internal = 0'))

    def test_load_controller_config(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(TEXT, encoding="utf-8")
            self.assertEqual(
                load_controller_config(path).display.label,
                "REPLACE_WITH_EXACT_POWERDEVIL_LABEL",
            )
