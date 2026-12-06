"""Optional guided setup after a successful per-user installation."""

from __future__ import annotations

import argparse
import shlex
import sys
from typing import Callable, TextIO

from . import admin, setup
from .deployment import DeploymentError, InstallPaths

Input = Callable[[str], str]
SetupRunner = Callable[..., int]
EnableRunner = Callable[..., int]


def _ask_yes_no(
    prompt: str,
    input_fn: Input,
    *,
    default_yes: bool = True,
) -> bool:
    try:
        answer = input_fn(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    if not answer:
        return default_yes
    return answer in {"y", "yes"}


def _print_next_steps(output: TextIO, command: str) -> None:
    quoted = shlex.quote(command)
    print("\nNext steps:", file=output)
    print(f"  {quoted} setup", file=output)
    print(f"  {quoted} preview", file=output)
    print(f"  {quoted} doctor", file=output)
    print("After reviewing the preview, enable explicitly with:", file=output)
    print(f"  {quoted} enable", file=output)


def run_guided_onboarding(
    *,
    input_fn: Input = input,
    output: TextIO | None = None,
    interactive: bool | None = None,
    no_setup: bool = False,
    setup_runner: SetupRunner | None = None,
    enable_runner: EnableRunner | None = None,
) -> int:
    """Configure, preview and optionally activate without implicit side effects."""
    if type(no_setup) is not bool:
        raise ValueError("no_setup must be a boolean")
    if interactive is not None and type(interactive) is not bool:
        raise ValueError("interactive must be a boolean or None")

    stream = sys.stdout if output is None else output
    is_interactive = sys.stdin.isatty() if interactive is None else interactive
    paths = InstallPaths.from_environment()
    command = str(paths.bin_directory / "scheduled-brightness")

    if no_setup:
        print(
            "Guided setup skipped by request. The timer remains disabled; "
            "no brightness was changed.",
            file=stream,
        )
        _print_next_steps(stream, command)
        return 0

    if not is_interactive:
        print(
            "Guided setup skipped because no interactive terminal is available. "
            "The timer remains disabled; no brightness was changed.",
            file=stream,
        )
        _print_next_steps(stream, command)
        return 0

    configured = False
    if paths.config_file.exists():
        print(f"Existing configuration detected at {paths.config_file}.", file=stream)
        configured = _ask_yes_no(
            "Keep this configuration and continue to the activation preview? [Y/n] ",
            input_fn,
        )
        if not configured and not _ask_yes_no(
            "Run setup and explicitly choose whether to replace it? [y/N] ",
            input_fn,
            default_yes=False,
        ):
            print("Existing configuration preserved; activation skipped.", file=stream)
            _print_next_steps(stream, command)
            return 0
    elif not _ask_yes_no(
        "Run guided display and schedule setup now? [Y/n] ",
        input_fn,
    ):
        print(
            "Setup skipped. No configuration was created and the timer remains disabled.",
            file=stream,
        )
        _print_next_steps(stream, command)
        return 0

    if not configured:
        run_setup = setup.run_setup if setup_runner is None else setup_runner
        try:
            setup_result = run_setup(input_fn=input_fn, output=stream)
        except (setup.SetupError, DeploymentError, OSError, ValueError) as exc:
            print(f"ERROR: guided setup failed: {exc}", file=stream)
            print(
                "Installation is complete, but activation was not attempted; "
                "the timer remains disabled.",
                file=stream,
            )
            _print_next_steps(stream, command)
            return 1
        except (EOFError, KeyboardInterrupt):
            print("Setup cancelled. The timer remains disabled.", file=stream)
            _print_next_steps(stream, command)
            return 0

        if setup_result != 0:
            print(
                "Setup was not completed; activation was not attempted and the "
                "timer remains disabled.",
                file=stream,
            )
            _print_next_steps(stream, command)
            return 0

    declined = False

    def confirm_activation(prompt: str) -> bool:
        nonlocal declined
        try:
            accepted = input_fn(prompt).strip() == "enable"
        except (EOFError, KeyboardInterrupt):
            accepted = False
        if not accepted:
            declined = True
        return accepted

    run_enable = admin.enable_scheduler if enable_runner is None else enable_runner
    try:
        result = run_enable(confirm=confirm_activation, output=stream)
    except (DeploymentError, OSError, ValueError) as exc:
        print(f"ERROR: activation checks failed: {exc}", file=stream)
        _print_next_steps(stream, command)
        return 1

    if declined:
        print("Activation cancelled. The timer remains disabled.", file=stream)
        _print_next_steps(stream, command)
        return 0
    if result != 0:
        print(
            "Activation did not complete. The installation remains in place; "
            "review the error above before trying again.",
            file=stream,
        )
        _print_next_steps(stream, command)
        return result

    print(
        "Guided setup complete. The timer is enabled; its first evaluation "
        "may change hardware brightness.",
        file=stream,
    )
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Complete optional post-install configuration and activation."
    )
    parser.add_argument(
        "--no-setup",
        action="store_true",
        help="skip configuration, preview and optional activation",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return run_guided_onboarding(no_setup=args.no_setup)
    except (DeploymentError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
