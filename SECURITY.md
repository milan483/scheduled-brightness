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
It resolves one exact published GitHub release, requires the matching source
archive and GitHub's SHA-256 asset digest, verifies the archive before
extraction, rejects links and unsafe paths, and only then runs the included
`install.sh`. It refuses draft/prerelease releases, missing digests, unexpected
hosts and oversized archives. It does not pipe downloaded code into a shell.
The bootstrap itself is executable code: obtain it from the official
repository over HTTPS and review it before running it. This flow trusts GitHub
release metadata and the reviewed bootstrap source. The installed controller
and scheduler do not use the network.

Please allow time for investigation and a coordinated fix before public
disclosure.
