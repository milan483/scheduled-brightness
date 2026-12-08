# Changelog

Notable user-visible changes are recorded here.

## [Unreleased]

### Installation reliability and guidance

- Detect GitHub API rate limits and use the exact release checksum sidecar only
  when GitHub confirms the requested tag is the latest stable release; fail
  closed for older tags without API metadata.
- Document manual configuration edits, transition timing, checksum-sidecar
  installation and parent-ownership troubleshooting.

## [0.2.0] - 2026-12-06

### Installation and onboarding

- Add interactive post-install onboarding for first-time configuration, existing-configuration reuse and a read-only activation preview.
- Preserve existing configuration by default; replacing it still requires the setup wizard's explicit `REPLACE` confirmation.
- Require the exact `enable` confirmation before activating the timer. Skipped, cancelled, failed and non-interactive onboarding leaves it disabled.

### Online installation and safety

- Add a separate exact-version online bootstrap that verifies GitHub release metadata, archive size and SHA-256 before safe extraction.
- Reject unsafe archive paths, links, special files, oversized entries and mismatched project identity/version.
- Keep the core installer and installed runtime offline; no root privileges, package installation or third-party runtime dependencies are introduced.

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
