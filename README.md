# Scheduled Brightness

[![Latest release](https://img.shields.io/github/v/release/milan483/scheduled-brightness?sort=semver)](https://github.com/milan483/scheduled-brightness/releases/latest)
[![CI](https://github.com/milan483/scheduled-brightness/actions/workflows/ci.yml/badge.svg)](https://github.com/milan483/scheduled-brightness/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](https://www.python.org/)

A lightweight, dependency-free time-of-day hardware brightness scheduler for
KDE Plasma Wayland. It uses KDE PowerDevil and systemd user timers to adjust
display brightness without a custom resident daemon.

## Features

- Smooth morning and evening transitions using a smoothstep curve.
- Native PowerDevil brightness control; no software dimming, Night Light
  manipulation or direct DDC/CI writes.
- Exact display selection using PowerDevil's display label and internal/external
  metadata.
- Best-effort two-hour hold after a detected manual brightness change.
- A short-lived, sandboxed systemd user service invoked once per minute.
- No third-party Python runtime dependencies.
- Guided setup, read-only preview, diagnostics and explicit scheduler controls.

There is no GUI or background Python daemon. The systemd timer starts a
short-lived controller, which exits after each evaluation.

## Requirements and support

- Linux with a running systemd user manager.
- KDE Plasma Wayland with PowerDevil for display discovery and brightness
  control.
- Python 3.11 or newer at `/usr/bin/python3`.
- `systemctl`, `systemd-analyze` and `busctl`.
- Bash for the guided installer.
- Git to use the clone instructions, or a browser and `tar` to use the
  downloadable source archive.
- `sha256sum` to verify the optional downloaded archive and checksum sidecar.
- `curl` for the optional online bootstrap or manual release-archive
  download.
- A display that exposes brightness through the PowerDevil ScreenBrightness
  D-Bus interface.

The reference environment used for native integration and resource
measurements is CachyOS with KDE Plasma 6.8.3 and systemd 262.2. CI tests
Python 3.11, 3.12, 3.13 and 3.14 on GitHub-hosted Linux. Other distributions,
Plasma versions and display hardware may work, but are not all independently
verified.

## Quick start

Install as your normal desktop user. The v0.2.0 online bootstrap downloads
the exact published release and verifies its SHA-256 asset digest before
extracting or executing the installer:

```sh
curl -fsSLo install_online.py https://raw.githubusercontent.com/milan483/scheduled-brightness/v0.2.0/install_online.py
```

Inspect the downloaded `install_online.py` before executing it. After reviewing
the source, run:

```sh
python3 install_online.py --version 0.2.0
```

The v0.2.0 release includes guided post-install onboarding and the optional
online bootstrap. The bootstrap installs only the exact published version
requested; it does not resolve a moving latest tag.

The bootstrap refuses draft or prerelease
tags, missing digests, unexpected download hosts, oversized archives and unsafe
tar entries. It does not pipe downloaded code into a shell. The v0.2.0
bootstrap predates the API-rate-limit fallback; if its metadata request is
rate-limited, use the verified archive and checksum-sidecar procedure in
[installation troubleshooting](docs/INSTALLATION.md#github-api-rate-limits).
The updated bootstrap code adds a fallback only when GitHub confirms that the
requested version is the latest stable release; it fails closed for older
versions when API metadata is unavailable.

The bootstrap script itself is executable code, so obtain it from the official
repository over HTTPS and review it before running it. Network access is
limited to this opt-in installation step; the installed controller remains
offline.

For an offline installation, clone the versioned v0.2.0 release tag:

```sh
git clone --branch v0.2.0 --depth 1 https://github.com/milan483/scheduled-brightness.git
cd scheduled-brightness
./install.sh
```

Alternatively, download the v0.2.0 source archive and its SHA-256 sidecar from
[GitHub Releases](https://github.com/milan483/scheduled-brightness/releases/latest).
Verify the archive before extracting it:

```sh
(
    set -eu
    sha256sum --check scheduled-brightness-0.2.0.tar.gz.sha256
    tar -xzf scheduled-brightness-0.2.0.tar.gz
    cd scheduled-brightness-0.2.0
    ./install.sh
)
```

The installer previews the files it will manage and asks for confirmation.
After installation, an interactive terminal launches guided onboarding. It
offers to create a configuration or reuse an existing one, then runs the
existing read-only preview and offers timer activation. Activation requires
typing `enable`; setup and preview are read-only and do not change brightness.
The first timer evaluation may change hardware brightness. If you skip
activation, the timer remains disabled. The installer does not use root
privileges, install packages or enable user lingering.

To install files only, use `./install.sh --no-guided-setup`. Non-interactive
installations also skip guided onboarding; after reviewing the install preview,
pass `--yes` to proceed without the file-install prompt. `--yes` skips only that
confirmation; it never authorizes timer activation.

If you skipped guided setup, create a configuration with the wizard:

```sh
~/.local/bin/scheduled-brightness setup
```

Then preview the current target:

```sh
~/.local/bin/scheduled-brightness preview
```

If the preview is correct, enable the timer:

```sh
~/.local/bin/scheduled-brightness enable
```

Enabling starts the timer immediately. The command verifies the installed manifest and managed file hashes, shows
a read-only preview, and requires confirmation because the first evaluation
may change hardware brightness.

If `~/.local/bin` is not in your `PATH`, use the full command path shown
above.

## Commands

| Command | Purpose |
|---|---|
| `scheduled-brightness setup` | Discover a display and create the configuration |
| `scheduled-brightness preview` | Read current brightness and calculate the target without writing |
| `scheduled-brightness doctor` | Check prerequisites, configuration and display selection |
| `scheduled-brightness status` | Show configuration and systemd unit state |
| `scheduled-brightness enable` | Preview, confirm and enable/start the timer |
| `scheduled-brightness disable` | Confirm and stop/disable the timer |
| `scheduled-brightness uninstall` | Preview and confirm removal of managed files |

Use `scheduled-brightness --help` or `scheduled-brightness COMMAND --help`
for command options.

The file-deployment stage leaves the timer disabled. Interactive guided
onboarding offers activation only after a read-only preview and explicit
confirmation; if you skip activation, the timer remains disabled. Disabling
the timer does not interrupt a one-shot service invocation that is already
running; that invocation is allowed to finish.

## Configuration

The setup wizard discovers PowerDevil displays and asks for:

- Daytime brightness.
- Nighttime brightness.
- Minimum brightness.
- Morning and evening transition start times.
- Transition duration.

The defaults are 70% day, 20% night, 10% minimum, 06:00 morning,
18:00 evening and a 120-minute transition. Every value can be changed in the
wizard.

It writes the configuration to
`$XDG_CONFIG_HOME/scheduled-brightness/config.toml`, falling back to
`~/.config/scheduled-brightness/config.toml`. The file is created with
mode `0600`. An existing configuration is never replaced unless the user
types the explicit replacement confirmation.

A generic example is available in
[`config.example.toml`](config.example.toml). Replace the display label with
the exact label reported by PowerDevil. The installer does not copy this
example or modify an existing configuration.

For a manual edit, open the existing file with
`micro ~/.config/scheduled-brightness/config.toml` (or the corresponding
`$XDG_CONFIG_HOME` path if you use an absolute override). The
[installation guide](docs/INSTALLATION.md#edit-the-configuration-manually)
explains the schedule fields, validation commands and when changes take effect.

## Resource use

A ten-minute measurement of the installed production timer on the reference
CachyOS system measured **0.094664% average gross service-cgroup CPU**, including
the service sandbox and waited child processes. The timer ran ten one-minute
evaluations while the display already matched its target, so the brightness
setter was not called.

This is a measurement of one reference system and workload, not a universal
CPU guarantee. See [development and verification](docs/DEVELOPMENT.md) for
the measurement scope and test boundaries.

## Limitations

- Manual override detection is best-effort. A one-shot controller cannot
  observe a manual change that occurs and is reversed between evaluations.
  Some physical monitor controls may not be reflected in PowerDevil's logical
  brightness property.
- Missed timer events are not replayed individually. After suspend or a
  stopped user manager, the next evaluation calculates the target for the
  current local time.
- Enabling the timer triggers an immediate evaluation.
- The timer runs only while the user's systemd manager is running. Installation
  does not enable user lingering.
- Automated tests mock PowerDevil and systemd interactions. Native behavior
  depends on the desktop session and display hardware.
- This project does not provide a graphical interface or a cross-desktop
  brightness backend.

## Documentation

- [Installation, configuration and removal](docs/INSTALLATION.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Development and verification](docs/DEVELOPMENT.md)
- [Contributing](CONTRIBUTING.md)
- [Security reporting](SECURITY.md)
- [Changelog](CHANGELOG.md)

## License

MIT. See [LICENSE](LICENSE).
