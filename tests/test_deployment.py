from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import scheduled_brightness.deployment as deployment_module
from scheduled_brightness.deployment import (
    APPLICATION_PATHS,
    COMMAND_FILES,
    COMMAND_MODE,
    FILE_MODE,
    FileEntry,
    MANIFEST_MODE,
    PACKAGE_FILES,
    PROJECT_NAME,
    RUNTIME_SOURCE_FILES,
    UNIT_FILES,
    DeploymentError,
    DeploymentManager,
    InstallPaths,
    SystemdManager,
)


class FakeSystemdRunner:
    def __init__(self, unit_directory: Path | None = None):
        self.calls: list[tuple[str, ...]] = []
        self.unit_directory = unit_directory
        self.fragment_paths = {unit: "" for unit in UNIT_FILES}
        self.fail_verify = False
        self.fail_reload = False
        self.activate_after_reload = False
        self.hide_fragment_paths_after_reload = False
        self.states = {
            unit: {"active": "not-found", "enabled": "not-found"}
            for unit in UNIT_FILES
        }

    def __call__(self, command, **kwargs):
        command = tuple(command)
        self.calls.append(command)
        if command[0] == "/usr/bin/systemd-analyze":
            if self.fail_verify:
                return subprocess.CompletedProcess(command, 1, "", "injected verify failure")
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[:2] != ("/usr/bin/systemctl", "--user"):
            return subprocess.CompletedProcess(command, 127, "", "unexpected command")

        verb = command[2]
        if verb == "show":
            unit = command[3]
            return subprocess.CompletedProcess(command, 0, self.fragment_paths[unit] + "\n", "")
        if verb in {"is-active", "is-enabled"}:
            unit = command[3]
            key = "active" if verb == "is-active" else "enabled"
            value = self.states[unit][key]
            codes = {
                "active": 0,
                "activating": 0,
                "inactive": 3,
                "failed": 3,
                "not-found": 4,
                "enabled": 0,
                "enabled-runtime": 0,
                "linked": 0,
                "linked-runtime": 0,
                "alias": 0,
                "disabled": 1,
                "static": 0,
                "indirect": 0,
                "generated": 0,
                "transient": 0,
                "masked": 1,
                "masked-runtime": 1,
            }
            return subprocess.CompletedProcess(command, codes.get(value, 3), value + "\n", "")
        if verb == "daemon-reload":
            if self.fail_reload:
                return subprocess.CompletedProcess(command, 1, "", "injected reload failure")
            self.states["scheduled-brightness.service"] = {
                "active": "inactive",
                "enabled": "static",
            }
            self.states["scheduled-brightness.timer"] = {
                "active": "inactive",
                "enabled": "disabled",
            }
            for unit in UNIT_FILES:
                path = None if self.unit_directory is None else self.unit_directory / unit
                self.fragment_paths[unit] = (
                    str(path)
                    if path is not None and path.exists() and not self.hide_fragment_paths_after_reload
                    else ""
                )
            if self.activate_after_reload:
                self.states["scheduled-brightness.timer"] = {
                    "active": "active",
                    "enabled": "enabled",
                }
            return subprocess.CompletedProcess(command, 0, "", "")
        if verb == "stop":
            self.states[command[3]]["active"] = "inactive"
            return subprocess.CompletedProcess(command, 0, "", "")
        if verb == "enable":
            unit = command[-1]
            self.states[unit]["enabled"] = "enabled"
            if "--now" in command:
                self.states[unit]["active"] = "active"
            return subprocess.CompletedProcess(command, 0, "", "")
        if verb == "disable":
            unit = command[-1]
            self.states[unit]["enabled"] = "disabled"
            if "--now" in command:
                self.states[unit]["active"] = "inactive"
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(command, 127, "", "unexpected systemctl command")


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.home = root / "home"
        self.home.mkdir(mode=0o700)
        self.source = root / "source"
        self._make_source(self.source)
        self.paths = InstallPaths.under_home(self.home)
        self.runner = FakeSystemdRunner(self.paths.unit_directory)
        self.systemd = SystemdManager(runner=self.runner)
        self.manager = DeploymentManager(
            self.paths,
            self.source,
            systemd=self.systemd,
            source_revision="a" * 40,
        )

    def _make_source(self, root: Path, *, version: str = "0.1.0"):
        package = root / "scheduled_brightness"
        units = root / "systemd" / "user"
        commands = root / "bin"
        package.mkdir(parents=True)
        units.mkdir(parents=True)
        commands.mkdir(parents=True)
        (root / "pyproject.toml").write_text(
            f'[project]\nname = "{PROJECT_NAME}"\nversion = "{version}"\n',
            encoding="utf-8",
        )
        for name in PACKAGE_FILES:
            (package / name).write_text(f"# fixture {name}\nVALUE = {name!r}\n", encoding="utf-8")
        for name in UNIT_FILES:
            (units / name).write_text(f"# fixture {name}\n[Unit]\nDescription=fixture\n", encoding="utf-8")
        for name in COMMAND_FILES:
            (commands / name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

    def _installed_file(self, area: str, relative: str) -> Path:
        if area == "application":
            return self.paths.application_root / relative
        if area == "unit":
            return self.paths.unit_directory / relative
        return self.paths.bin_directory / relative

    def _install(self):
        self.manager.install()
        self.assertTrue(self.paths.manifest_file.is_file())

    def test_install_writes_only_managed_files_with_restrictive_manifest(self):
        actions = self.manager.install()
        self.assertGreater(len(actions), 0)
        for relative in APPLICATION_PATHS:
            path = self._installed_file("application", relative)
            self.assertTrue(path.is_file(), relative)
            self.assertEqual(path.stat().st_mode & 0o777, FILE_MODE)
        for name in UNIT_FILES:
            path = self._installed_file("unit", name)
            self.assertTrue(path.is_file(), name)
            self.assertEqual(path.stat().st_mode & 0o777, FILE_MODE)
        for name in COMMAND_FILES:
            path = self._installed_file("command", name)
            self.assertTrue(path.is_file(), name)
            self.assertEqual(path.stat().st_mode & 0o777, COMMAND_MODE)

        self.assertEqual(self.paths.manifest_directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.paths.manifest_file.stat().st_mode & 0o777, MANIFEST_MODE)
        manifest = json.loads(self.paths.manifest_file.read_text(encoding="utf-8"))
        self.assertEqual(manifest["project"], PROJECT_NAME)
        self.assertEqual(manifest["source_revision"], "a" * 40)
        self.assertEqual(
            len(manifest["files"]),
            len(PACKAGE_FILES) + len(UNIT_FILES) + len(COMMAND_FILES),
        )
        self.assertFalse(self.paths.config_file.exists())
        self.assertEqual(
            (self.paths.bin_directory / "scheduled-brightness").stat().st_mode & 0o111,
            0o111,
        )
        self.assertNotIn("enable", [call[2] for call in self.runner.calls if call[:2] == ("/usr/bin/systemctl", "--user")])
        self.assertNotIn("start", [call[2] for call in self.runner.calls if call[:2] == ("/usr/bin/systemctl", "--user")])
        self.assertEqual(
            sum(call[:3] == ("/usr/bin/systemctl", "--user", "daemon-reload") for call in self.runner.calls),
            1,
        )
        self.assertEqual(self.runner.states["scheduled-brightness.timer"]["active"], "inactive")
        self.assertEqual(self.runner.states["scheduled-brightness.timer"]["enabled"], "disabled")

    def test_created_directories_use_declared_modes_even_with_restrictive_umask(self):
        previous_umask = os.umask(0o077)
        try:
            self.manager.install()
        finally:
            os.umask(previous_umask)
        self.assertEqual(self.paths.application_root.stat().st_mode & 0o777, 0o755)
        self.assertEqual(
            (self.paths.application_root / "scheduled_brightness").stat().st_mode & 0o777,
            0o755,
        )
        self.assertEqual(self.paths.unit_directory.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.paths.bin_directory.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.paths.manifest_directory.stat().st_mode & 0o777, 0o700)

    def test_install_precompiles_runtime_modules_with_current_source_timestamps(self):
        self.manager.install()
        package_directory = self.paths.application_root / "scheduled_brightness"
        cache_directory = package_directory / "__pycache__"
        self.assertTrue(cache_directory.is_dir())
        for filename in RUNTIME_SOURCE_FILES:
            source = package_directory / filename
            cache_path = Path(importlib.util.cache_from_source(str(source), optimization=""))
            self.assertTrue(cache_path.is_file(), filename)
            info = cache_path.stat()
            self.assertEqual(info.st_uid, os.getuid())
            self.assertEqual(info.st_mode & 0o022, 0)
            bytecode = cache_path.read_bytes()
            self.assertEqual(bytecode[:4], importlib.util.MAGIC_NUMBER)
            self.assertEqual(int.from_bytes(bytecode[4:8], "little"), 0)
            self.assertEqual(int.from_bytes(bytecode[8:12], "little"), int(source.stat().st_mtime) & 0xFFFFFFFF)
            self.assertEqual(int.from_bytes(bytecode[12:16], "little"), source.stat().st_size & 0xFFFFFFFF)

    def test_failed_bytecode_precompile_restores_existing_cache_files(self):
        self.manager.install()
        package_directory = self.paths.application_root / "scheduled_brightness"
        cache_directory = package_directory / "__pycache__"
        cache_files = {
            Path(importlib.util.cache_from_source(str(package_directory / filename), optimization="")):
            Path(importlib.util.cache_from_source(str(package_directory / filename), optimization="")).read_bytes()
            for filename in RUNTIME_SOURCE_FILES
        }
        original_compile = deployment_module.py_compile.compile
        calls = 0

        def fail_after_first_compile(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated bytecode compiler failure")
            return original_compile(*args, **kwargs)

        with patch("scheduled_brightness.deployment.py_compile.compile", side_effect=fail_after_first_compile):
            with self.assertRaisesRegex(DeploymentError, "could not precompile runtime module"):
                self.manager.install()

        self.assertTrue(cache_directory.is_dir())
        for path, content in cache_files.items():
            self.assertEqual(path.read_bytes(), content)

    def test_failed_first_bytecode_precompile_removes_partial_cache_directory(self):
        original_compile = deployment_module.py_compile.compile
        calls = 0

        def fail_after_first_compile(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated bytecode compiler failure")
            return original_compile(*args, **kwargs)

        with patch("scheduled_brightness.deployment.py_compile.compile", side_effect=fail_after_first_compile):
            with self.assertRaisesRegex(DeploymentError, "could not precompile runtime module"):
                self.manager.install()

        self.assertFalse((self.paths.application_root / "scheduled_brightness").exists())

    def test_install_rejects_symlinked_bytecode_cache_directory(self):
        package_directory = self.paths.application_root / "scheduled_brightness"
        package_directory.mkdir(parents=True, mode=0o755)
        outside = self.home / "outside-cache"
        outside.mkdir()
        (package_directory / "__pycache__").symlink_to(outside, target_is_directory=True)
        sentinel = outside / "preserve.txt"
        sentinel.write_text("preserve", encoding="utf-8")
        with self.assertRaisesRegex(DeploymentError, "symlink or non-directory"):
            self.manager.install()
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "preserve")
        self.assertEqual(tuple(outside.iterdir()), (sentinel,))

    def test_install_dry_run_does_not_create_directories_or_files(self):
        actions = self.manager.install(dry_run=True)
        self.assertIn("write manifest", actions)
        self.assertTrue(any(action.startswith("create directory ") for action in actions))
        self.assertFalse(self.paths.application_root.exists())
        self.assertFalse(self.paths.unit_directory.exists())
        self.assertFalse(self.paths.bin_directory.exists())
        self.assertFalse(self.paths.manifest_directory.exists())
        self.assertFalse(any(call[:3] == ("/usr/bin/systemctl", "--user", "daemon-reload") for call in self.runner.calls))

    def test_verify_installed_checks_manifest_hashes_and_modes(self):
        self.manager.install()
        manifest = self.manager.verify_installed()
        self.assertEqual(manifest.version, "0.1.0")
        self.assertEqual(
            len(manifest.files),
            len(PACKAGE_FILES) + len(UNIT_FILES) + len(COMMAND_FILES),
        )

    def test_verify_installed_rejects_modified_launcher(self):
        self.manager.install()
        launcher = self._installed_file("command", "scheduled-brightness")
        launcher.write_text("# modified\\n", encoding="utf-8")
        with self.assertRaises(DeploymentError):
            self.manager.verify_installed()

    def test_verify_installed_rejects_manifest_with_missing_managed_entry(self):
        self.manager.install()
        manifest = json.loads(self.paths.manifest_file.read_text(encoding="utf-8"))
        manifest["files"] = [
            entry
            for entry in manifest["files"]
            if not (entry["area"] == "command" and entry["path"] == "scheduled-brightness")
        ]
        self.paths.manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
        os.chmod(self.paths.manifest_file, MANIFEST_MODE)
        with self.assertRaisesRegex(DeploymentError, "complete managed file set"):
            self.manager.verify_installed()

    def test_verify_installed_requires_manifest(self):
        for directory in (
            self.paths.application_root / "scheduled_brightness",
            self.paths.unit_directory,
            self.paths.bin_directory,
            self.paths.manifest_directory,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self.paths.manifest_directory.chmod(0o700)
        with self.assertRaisesRegex(DeploymentError, "manifest is missing"):
            self.manager.verify_installed()

    def test_install_is_idempotent_and_does_not_reload_unchanged_units(self):
        self._install()
        reloads = sum(call[:3] == ("/usr/bin/systemctl", "--user", "daemon-reload") for call in self.runner.calls)
        actions = self.manager.install()
        self.assertEqual(actions, ("already up to date",))
        self.assertEqual(
            sum(call[:3] == ("/usr/bin/systemctl", "--user", "daemon-reload") for call in self.runner.calls),
            reloads,
        )

    def test_upgrade_replaces_only_unchanged_manifest_owned_files(self):
        self._install()
        target = self._installed_file("application", "scheduled_brightness/config.py")
        target_before = target.read_bytes()
        source_file = self.source / "scheduled_brightness" / "config.py"
        source_file.write_text("# upgraded source\nVALUE = 2\n", encoding="utf-8")
        (self.source / "pyproject.toml").write_text(
            f'[project]\nname = "{PROJECT_NAME}"\nversion = "0.2.0"\n',
            encoding="utf-8",
        )
        actions = self.manager.install()
        self.assertIn("replace application:scheduled_brightness/config.py", actions)
        self.assertNotEqual(target.read_bytes(), target_before)
        manifest = json.loads(self.paths.manifest_file.read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "0.2.0")

    def test_unmanaged_destination_conflict_is_preserved(self):
        target = self._installed_file("application", "scheduled_brightness/config.py")
        target.parent.mkdir(parents=True)
        target.write_text("user-owned content\n", encoding="utf-8")
        with self.assertRaisesRegex(DeploymentError, "unmanaged destination"):
            self.manager.install()
        self.assertEqual(target.read_text(encoding="utf-8"), "user-owned content\n")
        self.assertFalse(self.paths.manifest_file.exists())

    def test_unmanaged_launcher_destination_conflict_is_preserved(self):
        self.paths.bin_directory.mkdir(parents=True)
        target = self.paths.bin_directory / "scheduled-brightness"
        target.write_text("user-owned launcher\n", encoding="utf-8")
        with self.assertRaisesRegex(DeploymentError, "unmanaged destination"):
            self.manager.install()
        self.assertEqual(target.read_text(encoding="utf-8"), "user-owned launcher\n")
        self.assertFalse(self.paths.manifest_file.exists())

    def test_symlinked_bin_directory_is_rejected(self):
        outside = self.home.parent / "outside-bin"
        outside.mkdir()
        self.paths.bin_directory.parent.mkdir(parents=True)
        self.paths.bin_directory.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(DeploymentError, "symlink"):
            self.manager.install()
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlinked_application_directory_is_rejected(self):
        outside = self.home.parent / "outside"
        outside.mkdir()
        self.paths.application_root.parent.mkdir(parents=True)
        self.paths.application_root.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(DeploymentError, "symlink"):
            self.manager.install()
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlinked_managed_file_is_rejected(self):
        self._install()
        target = self._installed_file("application", "scheduled_brightness/config.py")
        outside = self.home.parent / "outside-file"
        outside.write_text("do not follow\n", encoding="utf-8")
        target.unlink()
        target.symlink_to(outside)
        with self.assertRaises(DeploymentError):
            self.manager.install()
        self.assertEqual(outside.read_text(encoding="utf-8"), "do not follow\n")

    def test_modified_managed_file_blocks_upgrade(self):
        self._install()
        target = self._installed_file("application", "scheduled_brightness/config.py")
        target.write_text("modified by user\n", encoding="utf-8")
        with self.assertRaisesRegex(DeploymentError, "modified outside"):
            self.manager.install()
        self.assertEqual(target.read_text(encoding="utf-8"), "modified by user\n")

    def test_install_refuses_a_unit_loaded_from_an_unmanaged_system_path(self):
        self.runner.fragment_paths["scheduled-brightness.timer"] = (
            "/usr/lib/systemd/user/scheduled-brightness.timer"
        )
        with self.assertRaisesRegex(DeploymentError, "unmanaged unit path"):
            self.manager.install()
        self.assertFalse(self.paths.application_root.exists())
        self.assertFalse(self.paths.unit_directory.exists())

    def test_install_refuses_active_or_enabled_units_before_writing(self):
        self.runner.states["scheduled-brightness.timer"] = {
            "active": "active",
            "enabled": "enabled",
        }
        with self.assertRaisesRegex(DeploymentError, "active"):
            self.manager.install()
        self.assertFalse(self.paths.application_root.exists())
        self.assertFalse(self.paths.unit_directory.exists())

    def test_failed_systemd_verification_rolls_back_all_files_and_directories(self):
        self.runner.fail_verify = True
        with self.assertRaisesRegex(DeploymentError, "injected verify failure"):
            self.manager.install()
        self.assertFalse(self.paths.application_root.exists())
        self.assertFalse(self.paths.unit_directory.exists())
        self.assertFalse(self.paths.manifest_file.exists())

    def test_failed_daemon_reload_rolls_back_files_and_reports_reload_uncertainty(self):
        self.runner.fail_reload = True
        with self.assertRaisesRegex(DeploymentError, "rollback was incomplete"):
            self.manager.install()
        self.assertFalse(self.paths.application_root.exists())
        self.assertFalse(self.paths.manifest_file.exists())

    def test_partial_file_write_failure_rolls_back_already_replaced_files(self):
        real_write = deployment_module._atomic_write
        calls = 0

        def fail_second(path, content, mode):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise DeploymentError("injected partial deployment failure")
            return real_write(path, content, mode)

        with patch.object(deployment_module, "_atomic_write", side_effect=fail_second):
            with self.assertRaisesRegex(DeploymentError, "partial deployment failure"):
                self.manager.install()
        self.assertFalse(self.paths.application_root.exists())
        self.assertFalse(self.paths.unit_directory.exists())
        self.assertFalse(self.paths.manifest_file.exists())

    def test_install_rolls_back_if_user_manager_cannot_resolve_installed_units(self):
        self.runner.hide_fragment_paths_after_reload = True
        with self.assertRaisesRegex(DeploymentError, "not resolved"):
            self.manager.install()
        self.assertFalse(self.paths.application_root.exists())
        self.assertFalse(self.paths.manifest_file.exists())

    def test_external_activation_after_reload_is_reported_without_rollback_or_disable(self):
        self.runner.activate_after_reload = True
        with self.assertRaisesRegex(DeploymentError, "files were left in place"):
            self.manager.install()
        self.assertTrue(self.paths.manifest_file.exists())
        self.assertTrue(self._installed_file("unit", UNIT_FILES[1]).exists())
        verbs = [call[2] for call in self.runner.calls if call[:2] == ("/usr/bin/systemctl", "--user")]
        self.assertNotIn("enable", verbs)
        self.assertNotIn("start", verbs)
        self.assertNotIn("disable", verbs)
        self.assertNotIn("stop", verbs)

    def test_uninstall_dry_run_preserves_all_files(self):
        self._install()
        reloads_before = sum(
            call[:3] == ("/usr/bin/systemctl", "--user", "daemon-reload")
            for call in self.runner.calls
        )
        actions = self.manager.uninstall(dry_run=True)
        self.assertIn("remove installation manifest", actions)
        self.assertTrue(self.paths.manifest_file.exists())
        self.assertTrue(self._installed_file("unit", UNIT_FILES[0]).exists())
        self.assertEqual(
            sum(call[:3] == ("/usr/bin/systemctl", "--user", "daemon-reload") for call in self.runner.calls),
            reloads_before,
        )

    def test_uninstall_removes_generated_bytecode_and_preserves_unknown_cache_files(self):
        self.manager.install()
        package_directory = self.paths.application_root / "scheduled_brightness"
        cache_directory = package_directory / "__pycache__"
        unknown = cache_directory / "keep.txt"
        unknown.write_text("preserve", encoding="utf-8")
        cache_paths = tuple(
            Path(importlib.util.cache_from_source(str(package_directory / filename), optimization=""))
            for filename in RUNTIME_SOURCE_FILES
        )
        self.assertTrue(all(path.is_file() for path in cache_paths))

        self.manager.uninstall()

        self.assertTrue(unknown.is_file())
        self.assertEqual(unknown.read_text(encoding="utf-8"), "preserve")
        self.assertTrue(cache_directory.is_dir())
        self.assertTrue(all(not path.exists() for path in cache_paths))

    def test_uninstall_removes_only_managed_files_and_preserves_user_data(self):
        self._install()
        config = self.paths.config_file
        config.parent.mkdir(parents=True)
        config.write_text("[user]\nvalue = 42\n", encoding="utf-8")
        unrelated_unit = self.paths.unit_directory / "unrelated.service"
        unrelated_unit.write_text("[Unit]\nDescription=keep\n", encoding="utf-8")
        unrelated_app = self.paths.application_root / "keep.txt"
        unrelated_app.write_text("keep\n", encoding="utf-8")
        unrelated_command = self.paths.bin_directory / "unrelated-command"
        unrelated_command.write_text("keep command\n", encoding="utf-8")
        runtime = self.home / "runtime-state"
        runtime.mkdir()
        (runtime / "state.json").write_text("preserve\n", encoding="utf-8")

        actions = self.manager.uninstall()
        self.assertIn("remove installation manifest", actions)
        self.assertFalse(self.paths.manifest_file.exists())
        for relative in APPLICATION_PATHS:
            self.assertFalse(self._installed_file("application", relative).exists())
        for name in UNIT_FILES:
            self.assertFalse(self._installed_file("unit", name).exists())
        for name in COMMAND_FILES:
            self.assertFalse(self._installed_file("command", name).exists())
        self.assertEqual(config.read_text(encoding="utf-8"), "[user]\nvalue = 42\n")
        self.assertEqual(unrelated_unit.read_text(encoding="utf-8"), "[Unit]\nDescription=keep\n")
        self.assertEqual(unrelated_app.read_text(encoding="utf-8"), "keep\n")
        self.assertEqual(unrelated_command.read_text(encoding="utf-8"), "keep command\n")
        self.assertEqual((runtime / "state.json").read_text(encoding="utf-8"), "preserve\n")

    def test_uninstall_refuses_active_or_enabled_units_without_deactivation(self):
        self._install()
        self.runner.states["scheduled-brightness.timer"] = {
            "active": "active",
            "enabled": "enabled",
        }
        with self.assertRaisesRegex(DeploymentError, "active"):
            self.manager.uninstall()
        self.assertTrue(self.paths.manifest_file.exists())
        self.assertTrue(self._installed_file("unit", UNIT_FILES[1]).exists())
        verbs = [call[2] for call in self.runner.calls if call[:2] == ("/usr/bin/systemctl", "--user")]
        self.assertNotIn("stop", verbs)
        self.assertNotIn("disable", verbs)

    def test_uninstall_deactivates_only_with_explicit_option(self):
        self._install()
        self.runner.states["scheduled-brightness.timer"] = {
            "active": "active",
            "enabled": "enabled",
        }
        self.manager.uninstall(deactivate=True)
        self.assertFalse(self.paths.manifest_file.exists())
        self.assertEqual(self.runner.states["scheduled-brightness.timer"]["active"], "inactive")
        self.assertEqual(self.runner.states["scheduled-brightness.timer"]["enabled"], "disabled")
        verbs = [call[2] for call in self.runner.calls if call[:2] == ("/usr/bin/systemctl", "--user")]
        self.assertIn("stop", verbs)
        self.assertIn("disable", verbs)

    def test_uninstall_reload_failure_restores_files_and_manifest(self):
        self._install()
        self.runner.fail_reload = True
        with self.assertRaisesRegex(DeploymentError, "rollback was incomplete"):
            self.manager.uninstall()
        self.assertTrue(self.paths.manifest_file.exists())
        for relative in APPLICATION_PATHS:
            self.assertTrue(self._installed_file("application", relative).exists())
        for name in UNIT_FILES:
            self.assertTrue(self._installed_file("unit", name).exists())

    def test_uninstall_preserves_modified_file_and_manifest(self):
        self._install()
        target = self._installed_file("application", "scheduled_brightness/config.py")
        target.write_text("local modification\n", encoding="utf-8")
        with self.assertRaisesRegex(DeploymentError, "modified outside"):
            self.manager.uninstall()
        self.assertTrue(self.paths.manifest_file.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "local modification\n")

    def test_uninstall_tolerates_missing_managed_file(self):
        self._install()
        target = self._installed_file("application", "scheduled_brightness/config.py")
        target.unlink()
        self.manager.uninstall()
        self.assertFalse(self.paths.manifest_file.exists())

    def test_corrupt_manifest_fails_closed(self):
        self.paths.manifest_directory.mkdir(parents=True, mode=0o700)
        self.paths.manifest_file.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
        os.chmod(self.paths.manifest_file, MANIFEST_MODE)
        with self.assertRaisesRegex(DeploymentError, "duplicate JSON keys"):
            self.manager.install()

    def test_manifest_accepts_only_the_installed_launcher_and_executable_mode(self):
        valid = {
            "area": "command",
            "path": "scheduled-brightness",
            "sha256": "a" * 64,
            "mode": COMMAND_MODE,
        }
        self.assertEqual(FileEntry.from_mapping(valid).mode, COMMAND_MODE)
        for invalid in (
            {**valid, "path": "../scheduled-brightness"},
            {**valid, "mode": FILE_MODE},
            {**valid, "area": "application"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(DeploymentError):
                FileEntry.from_mapping(invalid)

    def test_manifest_path_traversal_is_rejected(self):
        self.paths.manifest_directory.mkdir(parents=True, mode=0o700)
        invalid = {
            "project": PROJECT_NAME,
            "schema_version": 1,
            "version": "0.1",
            "source_revision": "a" * 40,
            "files": [{
                "area": "application",
                "path": "../outside",
                "sha256": "0" * 64,
                "mode": FILE_MODE,
            }],
        }
        self.paths.manifest_file.write_text(json.dumps(invalid), encoding="utf-8")
        os.chmod(self.paths.manifest_file, MANIFEST_MODE)
        with self.assertRaisesRegex(DeploymentError, "unmanaged path"):
            self.manager.uninstall()
        self.assertTrue(self.paths.manifest_file.exists())

    def test_symlinked_manifest_is_rejected(self):
        self.paths.manifest_directory.mkdir(parents=True, mode=0o700)
        outside = self.home.parent / "outside-manifest"
        outside.write_text("{}", encoding="utf-8")
        self.paths.manifest_file.symlink_to(outside)
        with self.assertRaises(DeploymentError):
            self.manager.install()
        self.assertEqual(outside.read_text(encoding="utf-8"), "{}")

    def test_unsafe_application_directory_permissions_are_rejected(self):
        self.paths.application_root.mkdir(parents=True)
        os.chmod(self.paths.application_root, 0o777)
        with self.assertRaisesRegex(DeploymentError, "unsafe permissions"):
            self.manager.install()

    def test_manifest_with_insecure_permissions_is_rejected(self):
        self.paths.manifest_directory.mkdir(parents=True, mode=0o700)
        self.paths.manifest_file.write_text("{}", encoding="utf-8")
        os.chmod(self.paths.manifest_file, 0o644)
        with self.assertRaisesRegex(DeploymentError, "permissions changed"):
            self.manager.install()

    def test_absolute_xdg_paths_are_used_and_relative_values_are_ignored(self):
        custom_config = self.home / "custom-config"
        custom_state = self.home / "custom-state"
        paths = InstallPaths.from_environment({
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(custom_config),
            "XDG_STATE_HOME": str(custom_state),
        })
        self.assertEqual(paths.unit_directory, custom_config / "systemd" / "user")
        self.assertEqual(paths.bin_directory, self.home / ".local" / "bin")
        self.assertEqual(paths.manifest_directory, custom_state / PROJECT_NAME)
        defaults = InstallPaths.from_environment({
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": "relative-config",
            "XDG_STATE_HOME": "relative-state",
        })
        self.assertEqual(defaults.unit_directory, self.home / ".config" / "systemd" / "user")
        self.assertEqual(defaults.manifest_directory, self.home / ".local" / "state" / PROJECT_NAME)


class InstalledCommandIntegrationTests(unittest.TestCase):
    def test_deployed_launcher_runs_cli_without_source_checkout_or_user_site(self):
        with TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            home.mkdir(mode=0o700)
            paths = InstallPaths.under_home(home)
            runner = FakeSystemdRunner(paths.unit_directory)
            manager = DeploymentManager(
                paths,
                Path(__file__).parents[1],
                systemd=SystemdManager(runner=runner),
                source_revision="a" * 40,
            )

            manager.install()

            launcher = paths.bin_directory / "scheduled-brightness"
            self.assertTrue(launcher.is_file())
            self.assertEqual(launcher.stat().st_mode & 0o777, COMMAND_MODE)
            environment = os.environ.copy()
            environment["HOME"] = str(home)
            environment.pop("PYTHONPATH", None)
            result = subprocess.run(
                [str(launcher), "--help"],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("setup", result.stdout)
            self.assertIn("doctor", result.stdout)
            self.assertFalse(
                any(call[2] in {"enable", "start"} for call in runner.calls if len(call) > 2)
            )


class UnitDefinitionTests(unittest.TestCase):
    def test_service_uses_system_path_and_session_bus_compatible_sandbox(self):
        service = (Path(__file__).parents[1] / "systemd/user/scheduled-brightness.service").read_text(encoding="utf-8")
        self.assertIn('ExecStart=/usr/bin/python3 -P -S -c "from scheduled_brightness.controller import main; raise SystemExit(main())"', service)
        self.assertIn("Environment=PATH=/usr/bin", service)
        self.assertIn("Environment=PYTHONPATH=%h/.local/lib/scheduled-brightness", service)
        self.assertIn("ProtectHome=read-only", service)
        self.assertIn("RestrictAddressFamilies=AF_UNIX", service)
        for directive in (
            "PrivateDevices=yes",
            "ProtectClock=yes",
            "ProtectKernelLogs=yes",
            "RestrictSUIDSGID=yes",
            "RestrictRealtime=yes",
            "SystemCallArchitectures=native",
            "MemoryDenyWriteExecute=yes",
            "ProtectProc=invisible",
            "ProcSubset=pid",
        ):
            self.assertIn(directive, service)
        self.assertNotIn("--dry-run", service)
        self.assertNotIn("WantedBy=", service)

    def test_service_python_entrypoint_works_without_site_or_current_directory(self):
        repository = Path(__file__).parents[1]
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(repository)
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        result = subprocess.run(
            [
                sys.executable,
                "-P",
                "-S",
                "-c",
                "from scheduled_brightness.controller import main; raise SystemExit(0)",
            ],
            cwd="/tmp",
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_timer_is_a_source_definition_not_an_enabled_unit(self):
        timer = (Path(__file__).parents[1] / "systemd/user/scheduled-brightness.timer").read_text(encoding="utf-8")
        self.assertIn("OnStartupSec=0", timer)
        self.assertIn("OnCalendar=*-*-* *:*:00", timer)
        self.assertIn("WantedBy=timers.target", timer)


class SystemdManagerTests(unittest.TestCase):
    def test_timer_enable_starts_timer_and_verifies_postcondition(self):
        runner = FakeSystemdRunner()
        runner.states["scheduled-brightness.service"] = {
            "active": "inactive",
            "enabled": "static",
        }
        runner.states["scheduled-brightness.timer"] = {
            "active": "inactive",
            "enabled": "disabled",
        }
        manager = SystemdManager(runner=runner)
        manager.enable_timer()
        self.assertEqual(
            runner.states["scheduled-brightness.timer"],
            {"active": "active", "enabled": "enabled"},
        )
        self.assertIn(
            ("/usr/bin/systemctl", "--user", "enable", "--now", "scheduled-brightness.timer"),
            runner.calls,
        )

    def test_timer_disable_does_not_interrupt_an_active_oneshot(self):
        runner = FakeSystemdRunner()
        runner.states["scheduled-brightness.service"] = {
            "active": "active",
            "enabled": "static",
        }
        runner.states["scheduled-brightness.timer"] = {
            "active": "active",
            "enabled": "enabled",
        }
        manager = SystemdManager(runner=runner)
        manager.disable_timer()
        self.assertEqual(
            runner.states["scheduled-brightness.timer"],
            {"active": "inactive", "enabled": "disabled"},
        )
        self.assertEqual(runner.states["scheduled-brightness.service"]["active"], "active")
        self.assertIn(
            ("/usr/bin/systemctl", "--user", "disable", "--now", "scheduled-brightness.timer"),
            runner.calls,
        )
        self.assertFalse(any(call[:3] == ("/usr/bin/systemctl", "--user", "stop") for call in runner.calls))

    def test_assert_inactive_rejects_unknown_states(self):
        runner = FakeSystemdRunner()
        runner.states["scheduled-brightness.timer"]["active"] = "unknown"
        manager = SystemdManager(runner=runner)
        with self.assertRaisesRegex(DeploymentError, "unrecognized active state"):
            manager.assert_inactive()

    def test_deactivation_stops_timer_before_service(self):
        runner = FakeSystemdRunner()
        runner.states["scheduled-brightness.timer"] = {
            "active": "active",
            "enabled": "enabled",
        }
        runner.states["scheduled-brightness.service"] = {
            "active": "active",
            "enabled": "static",
        }
        manager = SystemdManager(runner=runner)
        manager.deactivate()
        stop_units = [
            call[3] for call in runner.calls
            if call[:3] == ("/usr/bin/systemctl", "--user", "stop")
        ]
        self.assertEqual(stop_units, ["scheduled-brightness.timer", "scheduled-brightness.service"])

    def test_invalid_systemd_timeout_is_rejected(self):
        for timeout in (0, -1, True, float("inf"), float("nan")):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    SystemdManager(timeout_seconds=timeout)

    def test_service_command_timeout_fails_closed(self):
        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], 1)
        manager = SystemdManager(runner=timeout, timeout_seconds=1)
        with self.assertRaisesRegex(DeploymentError, "timed out"):
            manager.inspect()


if __name__ == "__main__":
    unittest.main()
