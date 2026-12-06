# Changelog

Notable user-visible changes are recorded here.

## [Unreleased]

### Installation and onboarding

- Add an interactive post-install flow for configuration, read-only preview and optional timer activation.
- Reuse existing configuration by default and require the existing explicit `enable` confirmation before activation.
- Add a separate exact-version online bootstrap that verifies GitHub release SHA-256 metadata and safely extracts the archive before running the installer.
- Keep the core installer and installed runtime offline; no root privileges or package installation are introduced.

## [0.1.0] - 2026-11-29

First public release.

### Features

- Time-of-day hardware brightness scheduling through KDE PowerDevil.
- Smooth morning and evening transitions using a smoothstep curve.
- Exact display selection using PowerDevil display metadata.
- Best-effort two-hour hold after a detected manual brightness change.
- One-shot Python controller and sandboxed systemd user timer.
- Crash-recoverable runtime state and protection against overlapping runs.
- Read-only preview, diagnostics, status and explicit scheduler controls.
- No third-party Python runtime dependencies or custom resident daemon.

### Installation and safety

- Guided shell installer and interactive display/configuration wizard.
- Manifest-based per-user installation with managed-file integrity checks.
- Installation leaves the timer disabled and does not create configuration,
  enable user lingering, install packages, require root privileges or change
  brightness.
- Uninstallation removes only unchanged manifest-owned files and preserves
  user configuration and unrelated files.

### Known limitations

- Manual override detection is best-effort; a one-shot controller cannot
  observe a change that occurs and is reversed between timer evaluations.
- Some physical monitor controls may not be reflected in PowerDevil's logical
  brightness property.
- The timer runs while the user's systemd manager is running; installation
  does not enable user lingering.
- Native behavior depends on the KDE session, PowerDevil and display hardware.
  Automated tests mock desktop and hardware interactions.
- Native integration and resource measurements were performed on the
  documented CachyOS reference environment; other distributions, Plasma
  versions and display hardware are not all independently verified.
