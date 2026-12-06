from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import unittest


ROOT = Path(__file__).parents[1]


class ScriptTests(unittest.TestCase):
    def test_shell_entrypoints_have_valid_syntax(self):
        for script in ("install.sh", "uninstall.sh"):
            with self.subTest(script=script):
                result = subprocess.run(
                    ["bash", "-n", str(ROOT / script)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

        launcher = subprocess.run(
            ["sh", "-n", str(ROOT / "bin" / "scheduled-brightness")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(launcher.returncode, 0, launcher.stderr)

    def test_user_entrypoints_are_executable(self):
        for script in (
            ROOT / "install.sh",
            ROOT / "uninstall.sh",
            ROOT / "bin" / "scheduled-brightness",
        ):
            with self.subTest(script=script.name):
                self.assertTrue(script.stat().st_mode & 0o111)

    def test_installer_is_local_and_delegates_activation_to_guided_onboarding(self):
        script = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("deployment install --dry-run", script)
        self.assertIn("deployment install", script)
        self.assertIn("scheduled_brightness.onboarding", script)
        self.assertIn("--no-guided-setup", script)
        self.assertIn("PATH=/usr/bin:/bin", script)
        self.assertIn("/usr/bin/id -u", script)
        uninstaller = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
        self.assertIn("PATH=/usr/bin:/bin", uninstaller)
        self.assertIn("/usr/bin/id -u", uninstaller)
        self.assertIsNone(re.search(r"(?m)^\s*sudo(?:\s|$)", script))
        self.assertIsNone(re.search(r"(?m)^\s*curl(?:\s|$)", script))
        self.assertNotIn("systemctl --user enable", script)
        self.assertNotIn("systemctl --user start", script)

    def test_installed_launcher_uses_isolated_standard_library_mode(self):
        script = (ROOT / "bin" / "scheduled-brightness").read_text(encoding="utf-8")
        self.assertIn("/usr/bin/python3 -P -S", script)
        self.assertIn(".local/lib/scheduled-brightness", script)
        self.assertNotIn("eval ", script)
        self.assertNotIn("curl ", script)
        self.assertNotIn("PYTHONPATH:+", script)

    def test_launcher_dispatches_cli_help_from_installed_layout(self):
        import os
        from shutil import copytree
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as home:
            application = Path(home) / ".local" / "lib" / "scheduled-brightness"
            application.mkdir(parents=True)
            copytree(ROOT / "scheduled_brightness", application / "scheduled_brightness")
            environment = os.environ.copy()
            environment["HOME"] = home
            environment.pop("PYTHONPATH", None)
            result = subprocess.run(
                [str(ROOT / "bin" / "scheduled-brightness"), "--help"],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("setup", result.stdout)
        self.assertIn("doctor", result.stdout)

    def test_shell_bootstrap_help_does_not_touch_the_user_manager(self):
        for script in ("install.sh", "uninstall.sh"):
            with self.subTest(script=script):
                result = subprocess.run(
                    [str(ROOT / script), "--help"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

        guided_opt_out = subprocess.run(
            [str(ROOT / "install.sh"), "--no-guided-setup", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(guided_opt_out.returncode, 0, guided_opt_out.stderr)
        self.assertIn("--no-guided-setup", guided_opt_out.stdout)

        online = subprocess.run(
            [sys.executable, str(ROOT / "install_online.py"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(online.returncode, 0, online.stderr)
        self.assertIn("--version", online.stdout)


if __name__ == "__main__":
    unittest.main()
