# Security policy

## Reporting a vulnerability

Please do not report security vulnerabilities in a public issue.

Use GitHub's private vulnerability reporting for this repository when it is
available. If private reporting is not enabled, contact the maintainer
privately through their GitHub profile before sharing technical details.

Include the affected revision, environment, impact and a minimal reproduction
when possible. Do not attach credentials, private configuration or unredacted
system logs.

## Scope

Security-sensitive areas include:

- PowerDevil D-Bus command construction and response parsing.
- Configuration and runtime-state parsing.
- File ownership, permissions, symlink handling and atomic writes.
- Installation manifest validation, rollback and uninstallation.
- systemd unit sandboxing and command execution.

The core `install.sh` installer is designed for the current unprivileged user.
It does not download or execute remote code, require root privileges, or modify
unrelated user files.

The separate `install_online.py` bootstrap is an explicitly invoked exception.
Its primary path resolves one exact published GitHub release, requires the
matching source archive and GitHub's SHA-256 asset digest, verifies the archive
before extraction, rejects links and unsafe paths, and only then runs the
included `install.sh`. It refuses draft/prerelease releases, missing digests,
unexpected hosts and oversized archives. It does not pipe downloaded code
into a shell.

If GitHub rate-limits the release metadata API, the updated bootstrap code has
a narrow fallback: GitHub's `releases/latest` redirect must resolve to the
exact requested tag, confirming that it is the latest published stable
release.
The bootstrap then verifies the archive against the exact release's SHA-256
sidecar and retains the configured archive size ceiling and safe-extraction
limits. It refuses this fallback for older tags because their prerelease
status cannot be established without release metadata. The v0.2.0 bootstrap
predates this fallback.

The bootstrap itself is executable code: obtain it from the official
repository over HTTPS and review it before running it. These flows trust
GitHub's release metadata or latest-stable redirect, the release assets and
the reviewed bootstrap source. The installed controller and scheduler do not
use the network.

Please allow time for investigation and a coordinated fix before public
disclosure.
