"""Read-only diagnostics and explicit systemd timer controls."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Callable, TextIO

from .config import ConfigError, load_controller_config
from .controller import main as controller_main
from .deployment import (
    DeploymentError,
    DeploymentManager,
    InstallPaths,
    SystemdManager,
    UNIT_FILES,
)
from .powerdevil import PowerDevilBackend, PowerDevilError


Confirm = Callable[[str], bool]
Preview = Callable[[], int]
VerifyInstall = Callable[[], object]


def _expected_unit_path(paths: InstallPaths, unit: str) -> str:
    return os.path.abspath(paths.unit_directory / unit)


def _managed_states(
    paths: InstallPaths,
    systemd: SystemdManager,
) -> dict:
    states = systemd.inspect()
    systemd.validate_states(states)
    for unit, status in states.items():
        if status.fragment_path is None:
            raise DeploymentError(f"{unit} is not loaded from the installed user-unit directory")
        if os.path.abspath(status.fragment_path) != _expected_unit_path(paths, unit):
            raise DeploymentError(
                f"{unit} is loaded from an unexpected path: {status.fragment_path}"
            )
    return states


def _display_match_count(backend: PowerDevilBackend, config) -> int:
    displays = backend.discover_displays()
    return sum(
        display.label == config.display.label
        and display.is_internal is config.display.is_internal
        for display in displays
    )


def _print_check(
    output: TextIO,
    status: str,
    name: str,
    detail: str,
) -> None:
    print(f"[{status}] {name}: {detail}", file=output)


def doctor(
    *,
    paths: InstallPaths | None = None,
    systemd: SystemdManager | None = None,
    backend: PowerDevilBackend | None = None,
    output: TextIO | None = None,
) -> int:
    """Inspect prerequisites, configuration and PowerDevil without writing."""
    stream = sys.stdout if output is None else output
    install_paths = InstallPaths.from_environment() if paths is None else paths
    manager = SystemdManager() if systemd is None else systemd
    powerdevil = PowerDevilBackend() if backend is None else backend
    failures = 0
    warnings = 0

    python_ok = sys.version_info >= (3, 11)
    _print_check(
        stream,
        "PASS" if python_ok else "FAIL",
        "Python",
        f"{sys.version_info.major}.{sys.version_info.minor} (requires 3.11 or newer)",
    )
    failures += not python_ok

    for executable in (
        "/usr/bin/python3",
        "/usr/bin/systemctl",
        "/usr/bin/systemd-analyze",
        "/usr/bin/busctl",
    ):
        exists = os.path.isfile(executable) and os.access(executable, os.X_OK)
        _print_check(
            stream,
            "PASS" if exists else "FAIL",
            Path(executable).name,
            "available" if exists else f"not executable at {executable}",
        )
        failures += not exists

    if not os.path.lexists(install_paths.manifest_file):
        _print_check(stream, "WARN", "installation manifest", "not found; run the installer")
        warnings += 1
    else:
        try:
            manifest = DeploymentManager(
                install_paths,
                install_paths.application_root,
            ).verify_installed()
        except DeploymentError as exc:
            _print_check(stream, "FAIL", "installation integrity", str(exc))
            failures += 1
        else:
            _print_check(
                stream,
                "PASS",
                "installation integrity",
                f"all {len(manifest.files)} managed files match version {manifest.version}",
            )

    try:
        states = manager.inspect()
        manager.validate_states(states)
    except DeploymentError as exc:
        _print_check(stream, "FAIL", "systemd user manager", str(exc))
        failures += 1
        states = None
    else:
        _print_check(stream, "PASS", "systemd user manager", "responding")
        for unit, status in states.items():
            expected = _expected_unit_path(install_paths, unit)
            if status.fragment_path is None:
                state = "WARN"
                detail = "unit is not loaded; run the installer"
                warnings += 1
            elif os.path.abspath(status.fragment_path) != expected:
                state = "FAIL"
                detail = f"loaded from unexpected path {status.fragment_path}"
                failures += 1
            else:
                state = "PASS"
                detail = (
                    f"loaded from the installation path; "
                    f"active={status.active}, enabled={status.enabled}"
                )
            _print_check(stream, state, unit, detail)

    config = None
    if not install_paths.config_file.exists():
        _print_check(
            stream,
            "WARN",
            "configuration",
            f"not created yet; run 'scheduled-brightness setup' ({install_paths.config_file})",
        )
        warnings += 1
    else:
        try:
            config = load_controller_config(install_paths.config_file)
        except ConfigError as exc:
            _print_check(stream, "FAIL", "configuration", str(exc))
            failures += 1
        else:
            _print_check(stream, "PASS", "configuration", "valid")

    try:
        displays = powerdevil.discover_displays()
    except PowerDevilError as exc:
        _print_check(
            stream,
            "WARN",
            "PowerDevil",
            f"not available in this session ({exc}); run diagnostics inside KDE Plasma",
        )
        warnings += 1
    else:
        if not displays:
            state = "FAIL" if config is not None else "WARN"
            _print_check(stream, state, "PowerDevil", "no displays were reported")
            if config is None:
                warnings += 1
            else:
                failures += 1
        else:
            _print_check(
                stream,
                "PASS",
                "PowerDevil",
                f"discovered {len(displays)} display(s) without calling the brightness setter",
            )
            if config is not None:
                matches = sum(
                    display.label == config.display.label
                    and display.is_internal is config.display.is_internal
                    for display in displays
                )
                if matches == 1:
                    _print_check(stream, "PASS", "display selection", "exactly one configured display matches")
                else:
                    _print_check(
                        stream,
                        "FAIL",
                        "display selection",
                        f"configured selector matches {matches} displays; exactly one is required",
                    )
                    failures += 1

    if states is not None and (
        states[UNIT_FILES[1]].is_enabled or states[UNIT_FILES[1]].is_active
    ) and config is None:
        _print_check(
            stream,
            "FAIL",
            "scheduler safety",
            "timer is enabled but no valid configuration is available",
        )
        failures += 1

    print(
        f"\nDoctor finished: {failures} failure(s), {warnings} warning(s). "
        "No brightness setter was called.",
        file=stream,
    )
    return 1 if failures else 0


def status(
    *,
    paths: InstallPaths | None = None,
    systemd: SystemdManager | None = None,
    output: TextIO | None = None,
) -> int:
    """Show configuration and unit state without changing either."""
    stream = sys.stdout if output is None else output
    install_paths = InstallPaths.from_environment() if paths is None else paths
    manager = SystemdManager() if systemd is None else systemd

    result = 0
    if not install_paths.config_file.exists():
        print(f"Configuration: not created ({install_paths.config_file})", file=stream)
    else:
        try:
            load_controller_config(install_paths.config_file)
        except ConfigError as exc:
            print(f"Configuration: INVALID ({exc})", file=stream)
            result = 1
        else:
            print(f"Configuration: valid ({install_paths.config_file})", file=stream)

    try:
        states = manager.inspect()
        manager.validate_states(states)
    except DeploymentError as exc:
        print(f"systemd user manager: unavailable ({exc})", file=stream)
        return 1

    for unit, unit_status in states.items():
        expected = _expected_unit_path(install_paths, unit)
        if unit_status.fragment_path is None:
            origin = "not loaded"
        elif os.path.abspath(unit_status.fragment_path) == expected:
            origin = "installed file"
        else:
            origin = f"unexpected source: {unit_status.fragment_path}"
            result = 1
        print(
            f"{unit}: active={unit_status.active}, enabled={unit_status.enabled}, "
            f"source={origin}",
            file=stream,
        )
    timer_status = states[UNIT_FILES[1]]
    if (timer_status.is_active or timer_status.is_enabled) and not install_paths.config_file.exists():
        print("ERROR: the timer is active/enabled but configuration is missing.", file=stream)
        result = 1
    return result


def enable_scheduler(
    *,
    paths: InstallPaths | None = None,
    systemd: SystemdManager | None = None,
    backend: PowerDevilBackend | None = None,
    preview: Preview | None = None,
    confirm: Confirm | None = None,
    verify_install: VerifyInstall | None = None,
    output: TextIO | None = None,
) -> int:
    """Verify, preview and confirm before enabling the timer."""
    stream = sys.stdout if output is None else output
    install_paths = InstallPaths.from_environment() if paths is None else paths
    manager = SystemdManager() if systemd is None else systemd
    powerdevil = PowerDevilBackend() if backend is None else backend
    try:
        if verify_install is None:
            DeploymentManager(
                install_paths,
                install_paths.application_root,
            ).verify_installed()
        else:
            verify_install()
        config = load_controller_config(install_paths.config_file)
        matches = _display_match_count(powerdevil, config)
        if matches != 1:
            raise DeploymentError(
                f"configured display selector matches {matches} displays; exactly one is required"
            )
        states = _managed_states(install_paths, manager)
    except (ConfigError, DeploymentError, PowerDevilError, OSError) as exc:
        print(f"ERROR: {exc}", file=stream)
        return 1

    timer = states[UNIT_FILES[1]]
    if timer.is_enabled and timer.is_active:
        print("Scheduled Brightness timer is already enabled and active.", file=stream)
        return 0

    print(
        "Enabling the timer starts it immediately. The first evaluation may "
        "change hardware brightness.",
        file=stream,
    )
    preview_result = controller_main(["--dry-run"]) if preview is None else preview()
    if preview_result != 0:
        print("Preview failed; the timer was not enabled.", file=stream)
        return 1

    approval = confirm or (lambda prompt: input(prompt).strip().lower() == "enable")
    try:
        accepted = approval("Type 'enable' to enable and start the timer now: ")
    except (EOFError, KeyboardInterrupt):
        accepted = False
    if not accepted:
        print("Cancelled; the timer remains unchanged.", file=stream)
        return 1

    try:
        manager.enable_timer()
    except DeploymentError as exc:
        print(f"ERROR: {exc}", file=stream)
        return 1
    print("Timer enabled and started. Use 'scheduled-brightness status' to inspect it.", file=stream)
    return 0


def disable_scheduler(
    *,
    paths: InstallPaths | None = None,
    systemd: SystemdManager | None = None,
    confirm: Confirm | None = None,
    output: TextIO | None = None,
) -> int:
    """Disable and stop only the timer; an already-running oneshot may finish."""
    stream = sys.stdout if output is None else output
    install_paths = InstallPaths.from_environment() if paths is None else paths
    manager = SystemdManager() if systemd is None else systemd
    try:
        states = _managed_states(install_paths, manager)
    except DeploymentError as exc:
        print(f"ERROR: {exc}", file=stream)
        return 1

    timer = states[UNIT_FILES[1]]
    if not timer.is_enabled and not timer.is_active:
        print("Scheduled Brightness timer is already disabled and inactive.", file=stream)
        return 0

    approval = confirm or (lambda prompt: input(prompt).strip().lower() == "disable")
    try:
        accepted = approval("Type 'disable' to stop and disable the timer: ")
    except (EOFError, KeyboardInterrupt):
        accepted = False
    if not accepted:
        print("Cancelled; the timer remains unchanged.", file=stream)
        return 1

    try:
        manager.disable_timer()
    except DeploymentError as exc:
        print(f"ERROR: {exc}", file=stream)
        return 1
    print(
        "Timer disabled. An already-running one-shot service is allowed to finish.",
        file=stream,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect and control the Scheduled Brightness user timer."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("doctor", help="run read-only environment diagnostics")
    subparsers.add_parser("status", help="show current configuration and unit status")
    enable_parser = subparsers.add_parser("enable", help="preview, confirm and enable the timer")
    enable_parser.add_argument("--yes", action="store_true", help="confirm the activation prompt")
    disable_parser = subparsers.add_parser("disable", help="confirm and disable the timer")
    disable_parser.add_argument("--yes", action="store_true", help="confirm the disable prompt")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    try:
        paths = InstallPaths.from_environment()
        manager = SystemdManager()
        if args.command == "doctor":
            return doctor(paths=paths, systemd=manager)
        if args.command == "status":
            return status(paths=paths, systemd=manager)
        if args.command == "enable":
            confirm = (lambda _prompt: True) if args.yes else None
            return enable_scheduler(paths=paths, systemd=manager, confirm=confirm)
        confirm = (lambda _prompt: True) if args.yes else None
        return disable_scheduler(paths=paths, systemd=manager, confirm=confirm)
    except (DeploymentError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
