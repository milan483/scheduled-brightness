from __future__ import annotations

import unittest
from unittest.mock import call, patch

from scheduled_brightness import cli


class CliTests(unittest.TestCase):
    def test_setup_uses_the_single_managed_configuration_path(self):
        with patch("scheduled_brightness.cli.setup.main", return_value=0) as run:
            self.assertEqual(cli.main(["setup"]), 0)
        run.assert_called_once_with([])

    def test_setup_does_not_accept_an_unmanaged_config_path(self):
        with patch("scheduled_brightness.cli.setup.main", return_value=0) as run:
            with self.assertRaises(SystemExit):
                cli.main(["setup", "--config", "/tmp/example.toml"])
        run.assert_not_called()

    def test_preview_is_always_dry_run_against_the_managed_config(self):
        with patch("scheduled_brightness.cli.controller.main", return_value=0) as run:
            self.assertEqual(cli.main(["preview"]), 0)
        run.assert_called_once_with(["--dry-run"])

    def test_preview_does_not_accept_a_config_outside_the_managed_path(self):
        with patch("scheduled_brightness.cli.controller.main", return_value=0) as run:
            with self.assertRaises(SystemExit):
                cli.main(["preview", "--config", "/tmp/example.toml"])
        run.assert_not_called()

    def test_enable_and_disable_forward_explicit_yes(self):
        with patch("scheduled_brightness.cli.admin.main", return_value=0) as run:
            self.assertEqual(cli.main(["enable", "--yes"]), 0)
            self.assertEqual(cli.main(["disable", "--yes"]), 0)
        self.assertEqual(run.call_args_list, [call(["enable", "--yes"]), call(["disable", "--yes"])])

    def test_uninstall_previews_and_requires_typed_confirmation(self):
        with (
            patch("scheduled_brightness.cli.deployment.main", side_effect=[0, 0]) as run,
            patch("builtins.input", return_value="uninstall"),
        ):
            self.assertEqual(cli.main(["uninstall"]), 0)
        self.assertEqual(
            run.call_args_list,
            [call(["uninstall", "--dry-run"]), call(["uninstall"])],
        )

    def test_uninstall_deactivation_requires_distinct_confirmation(self):
        with (
            patch("scheduled_brightness.cli.deployment.main", side_effect=[0, 0]) as run,
            patch("builtins.input", return_value="uninstall"),
        ):
            self.assertEqual(cli.main(["uninstall", "--deactivate"]), 1)
        run.assert_called_once_with(["uninstall", "--dry-run", "--deactivate"])

    def test_uninstall_yes_still_previews_first(self):
        with patch("scheduled_brightness.cli.deployment.main", side_effect=[0, 0]) as run:
            self.assertEqual(cli.main(["uninstall", "--yes"]), 0)
        self.assertEqual(
            run.call_args_list,
            [call(["uninstall", "--dry-run"]), call(["uninstall"])],
        )

    def test_uninstall_dry_run_never_prompts_or_removes(self):
        with (
            patch("scheduled_brightness.cli.deployment.main", return_value=0) as run,
            patch("builtins.input") as prompt,
        ):
            self.assertEqual(cli.main(["uninstall", "--dry-run"]), 0)
        run.assert_called_once_with(["uninstall", "--dry-run"])
        prompt.assert_not_called()


if __name__ == "__main__":
    unittest.main()
