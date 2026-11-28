"""Public command-line interface for Scheduled Brightness."""

from __future__ import annotations

import argparse
import sys

from . import admin, controller, deployment, setup


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scheduled-brightness",
        description="Configure and manage time-of-day hardware brightness scheduling.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("setup", help="discover a display and create configuration")
    commands.add_parser(
        "preview", help="read current brightness and calculate the target without writing"
    )

    commands.add_parser("doctor", help="run read-only environment diagnostics")
    commands.add_parser("status", help="show configuration and systemd unit status")

    enable_parser = commands.add_parser(
        "enable", help="preview, confirm and enable the timer (immediate evaluation)"
    )
    enable_parser.add_argument("--yes", action="store_true", help="confirm activation")

    disable_parser = commands.add_parser("disable", help="stop and disable the timer")
    disable_parser.add_argument("--yes", action="store_true", help="confirm deactivation")

    uninstall_parser = commands.add_parser(
        "uninstall", help="remove files owned by the Scheduled Brightness installer"
    )
    uninstall_parser.add_argument("--dry-run", action="store_true", help="preview removal")
    uninstall_parser.add_argument(
        "--deactivate",
        action="store_true",
        help="explicitly stop/disable active units before removal",
    )
    uninstall_parser.add_argument("--yes", action="store_true", help="confirm removal")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(sys.argv[1:] if argv is None else argv)

    if args.command == "setup":
        return setup.main([])

    if args.command == "preview":
        return controller.main(["--dry-run"])

    if args.command in {"doctor", "status"}:
        return admin.main([args.command])

    if args.command == "enable":
        forwarded = ["enable"]
        if args.yes:
            forwarded.append("--yes")
        return admin.main(forwarded)

    if args.command == "disable":
        forwarded = ["disable"]
        if args.yes:
            forwarded.append("--yes")
        return admin.main(forwarded)

    flags = ["--deactivate"] if args.deactivate else []
    if args.dry_run:
        return deployment.main(["uninstall", "--dry-run", *flags])

    preview_result = deployment.main(["uninstall", "--dry-run", *flags])
    if preview_result != 0:
        return preview_result

    prompt = (
        "Type 'deactivate-uninstall' to stop/disable units and remove managed files: "
        if args.deactivate
        else "Type 'uninstall' to remove the listed managed files: "
    )
    try:
        accepted = args.yes or input(prompt).strip() == (
            "deactivate-uninstall" if args.deactivate else "uninstall"
        )
    except (EOFError, KeyboardInterrupt):
        accepted = False
    if not accepted:
        print("Cancelled; no files or units were changed.")
        return 1
    return deployment.main(["uninstall", *flags])


if __name__ == "__main__":
    raise SystemExit(main())
