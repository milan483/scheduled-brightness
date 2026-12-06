from __future__ import annotations

import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scheduled_brightness import onboarding
from scheduled_brightness.deployment import InstallPaths
from scheduled_brightness.setup import SetupError


class OnboardingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name) / "home"
        self.home.mkdir(mode=0o700)
        self.paths = InstallPaths.under_home(self.home)

    def _run(self, *, inputs=(), **kwargs):
        iterator = iter(inputs)
        input_fn = kwargs.pop("input_fn", lambda _prompt: next(iterator))
        output = kwargs.pop("output", io.StringIO())
        with patch(
            "scheduled_brightness.onboarding.InstallPaths.from_environment",
            return_value=self.paths,
        ):
            result = onboarding.run_guided_onboarding(
                input_fn=input_fn,
                output=output,
                **kwargs,
            )
        return result, output

    def test_no_setup_flag_skips_setup_and_activation(self):
        def unexpected(**_kwargs):
            self.fail("setup or activation must not run with --no-setup")

        result, output = self._run(
            no_setup=True,
            interactive=True,
            setup_runner=unexpected,
            enable_runner=unexpected,
        )
        self.assertEqual(result, 0)
        self.assertIn("Guided setup skipped by request", output.getvalue())

    def test_noninteractive_install_skips_guided_actions(self):
        def unexpected(**_kwargs):
            self.fail("setup or activation must not run without a terminal")

        result, output = self._run(
            interactive=False,
            setup_runner=unexpected,
            enable_runner=unexpected,
        )
        self.assertEqual(result, 0)
        self.assertIn("no interactive terminal", output.getvalue())

    def test_user_can_skip_first_time_setup(self):
        def unexpected(**_kwargs):
            self.fail("setup or activation must not run after setup is skipped")

        result, output = self._run(
            inputs=["n"],
            interactive=True,
            setup_runner=unexpected,
            enable_runner=unexpected,
        )
        self.assertEqual(result, 0)
        self.assertIn("No configuration was created", output.getvalue())

    def test_setup_runs_before_activation(self):
        calls = []

        def setup_runner(*, input_fn, output):
            calls.append("setup")
            self.assertIsNotNone(input_fn)
            self.assertIsNotNone(output)
            return 0

        def enable_runner(*, confirm, output):
            calls.append("activation")
            self.assertTrue(confirm("Type 'enable': "))
            return 0

        result, output = self._run(
            inputs=["", "enable"],
            interactive=True,
            setup_runner=setup_runner,
            enable_runner=enable_runner,
        )
        self.assertEqual(result, 0)
        self.assertEqual(calls, ["setup", "activation"])
        self.assertIn("timer is enabled", output.getvalue())

    def test_existing_configuration_is_preserved_by_default(self):
        self.paths.config_file.parent.mkdir(parents=True)
        self.paths.config_file.write_text("existing", encoding="utf-8")

        def unexpected(**_kwargs):
            self.fail("existing configuration should be reused, not rewritten")

        def enable_runner(*, confirm, output):
            self.assertTrue(confirm("Type 'enable': "))
            return 0

        result, output = self._run(
            inputs=["", "enable"],
            interactive=True,
            setup_runner=unexpected,
            enable_runner=enable_runner,
        )
        self.assertEqual(result, 0)
        self.assertEqual(self.paths.config_file.read_text(encoding="utf-8"), "existing")
        self.assertIn("Existing configuration detected", output.getvalue())

    def test_existing_configuration_can_be_reconfigured_explicitly(self):
        self.paths.config_file.parent.mkdir(parents=True)
        self.paths.config_file.write_text("existing", encoding="utf-8")
        calls = []

        def setup_runner(*, input_fn, output):
            calls.append("setup")
            return 0

        def enable_runner(*, confirm, output):
            calls.append("activation")
            self.assertTrue(confirm("Type 'enable': "))
            return 0

        result, _ = self._run(
            inputs=["n", "y", "enable"],
            interactive=True,
            setup_runner=setup_runner,
            enable_runner=enable_runner,
        )
        self.assertEqual(result, 0)
        self.assertEqual(calls, ["setup", "activation"])

    def test_setup_failure_prevents_activation(self):
        def setup_runner(**_kwargs):
            raise SetupError("PowerDevil is unavailable")

        def unexpected(**_kwargs):
            self.fail("activation must not run after setup failure")

        result, output = self._run(
            inputs=[""],
            interactive=True,
            setup_runner=setup_runner,
            enable_runner=unexpected,
        )
        self.assertEqual(result, 1)
        self.assertIn("PowerDevil is unavailable", output.getvalue())
        self.assertIn("activation was not attempted", output.getvalue())

    def test_cancelled_setup_prevents_activation(self):
        def setup_runner(**_kwargs):
            return 1

        def unexpected(**_kwargs):
            self.fail("activation must not run after setup is cancelled")

        result, output = self._run(
            inputs=[""],
            interactive=True,
            setup_runner=setup_runner,
            enable_runner=unexpected,
        )
        self.assertEqual(result, 0)
        self.assertIn("activation was not attempted", output.getvalue())

    def test_activation_requires_exact_confirmation(self):
        def setup_runner(**_kwargs):
            return 0

        def enable_runner(*, confirm, output):
            return 0 if confirm("Type 'enable': ") else 1

        result, output = self._run(
            inputs=["", "Enable"],
            interactive=True,
            setup_runner=setup_runner,
            enable_runner=enable_runner,
        )
        self.assertEqual(result, 0)
        self.assertIn("Activation cancelled", output.getvalue())

    def test_activation_error_is_reported(self):
        def setup_runner(**_kwargs):
            return 0

        def enable_runner(*, confirm, output):
            return 1

        result, output = self._run(
            inputs=["", "enable"],
            interactive=True,
            setup_runner=setup_runner,
            enable_runner=enable_runner,
        )
        self.assertEqual(result, 1)
        self.assertIn("Activation did not complete", output.getvalue())

    def test_non_boolean_flags_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "no_setup"):
            self._run(no_setup=1, interactive=True)


if __name__ == "__main__":
    unittest.main()
