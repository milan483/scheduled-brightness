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

The installer is designed for the current unprivileged user. It should not
require root privileges, download or execute remote code, or modify unrelated
user files.

Please allow time for investigation and a coordinated fix before public
disclosure.
