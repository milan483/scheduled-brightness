# Installation, configuration and removal

## Requirements

- Linux with a running systemd user manager.
- Python 3.11 or newer at `/usr/bin/python3`.
- `/usr/bin/systemctl` and `/usr/bin/systemd-analyze`.
- `/usr/bin/busctl` and an active KDE Plasma Wayland session with PowerDevil
  for display discovery and controller operation.
- Bash to run `install.sh`.
- Git to clone the repository, or `tar` to extract the release archive.
- `sha256sum` to verify the optional release archive checksum sidecar.
- `curl` for the optional online bootstrap or manual release-archive download.

No root privileges, package manager or third-party Python dependency is
required. The installer does not install missing software.

## Install

Use the versioned v0.2.0 release rather than an unpinned development checkout.

### Option 1: Online bootstrap

Download the standalone bootstrap from the official repository, inspect it,
then run it with an exact published version:

```sh
curl -fsSLo install_online.py https://raw.githubusercontent.com/milan483/scheduled-brightness/v0.2.0/install_online.py
```

Inspect the downloaded install_online.py before executing it. After reviewing it, run:

```sh
python3 install_online.py --version 0.2.0
```

The bootstrap resolves only the requested GitHub release tag, requires the
matching source archive and GitHub's SHA-256 asset digest, verifies the archive
before extraction, rejects unsafe archive entries, and then runs the included
installer. It refuses drafts, prereleases, missing digests, unexpected hosts
and oversized downloads. It does not pipe remote code into a shell. The
bootstrap itself is executable code and must be obtained from the official
repository over HTTPS and reviewed.

The core installer and runtime controller remain offline. The v0.2.0
release includes guided post-install onboarding and the optional online
bootstrap. The bootstrap installs only the exact published version requested;
it does not resolve a moving latest tag. The documented bootstrap source is
pinned to the v0.2.0 tag so the reviewed source and requested release version
match.

### Option 2: Clone the release tag

Run as your normal desktop user:

```sh
git clone --branch v0.2.0 --depth 1 https://github.com/milan483/scheduled-brightness.git
cd scheduled-brightness
./install.sh
```

### Option 3: Download the release archive

Download the v0.2.0 source archive and its SHA-256 sidecar from
[GitHub Releases](https://github.com/milan483/scheduled-brightness/releases/latest).
Verify the archive before extracting it, then run the installer from the
extracted directory:

```sh
(
    set -eu
    sha256sum --check scheduled-brightness-0.2.0.tar.gz.sha256
    tar -xzf scheduled-brightness-0.2.0.tar.gz
    cd scheduled-brightness-0.2.0
    ./install.sh
)
```

Do not run the installer as root. It checks the interpreter and current user,
then runs the Python installer in preview mode. Review the planned files and
confirm to continue. For non-interactive use, pass `--yes` only after
reviewing the preview. The option skips only the confirmation prompt; it does
not enable or start the timer.

```sh
./install.sh --yes
```

The installer:

1. Validates the source tree and the exact allowlist of managed files.
2. Checks destination paths for symlinks, unsafe ownership and permissions.
3. Verifies any existing installation manifest and refuses to overwrite
   modified managed files or unmanaged conflicts.
4. Copies the application, systemd user units and command launcher.
5. Compiles the managed Python modules for the read-only service environment.
6. Verifies the installed systemd units and reloads the user manager when
   needed.
7. Confirms that the timer remains disabled/inactive and the service inactive.

The file-deployment stage does not create or modify configuration, enable or
start the timer, enable user lingering, install packages, use root privileges
or change brightness. On an interactive terminal, the installer then launches
guided onboarding. It offers to create a configuration or reuse an existing
one, runs the read-only activation preview, and asks you to type `enable`
before activating the timer. Setup and preview do not change brightness; the
first timer evaluation may. If you skip setup or activation, the timer stays
disabled. Non-interactive installations skip onboarding.

`--yes` skips only the file-install confirmation; it does not authorize setup
or activation. For a non-interactive install, review the preview first and pass
`--yes`; onboarding will be skipped because no terminal is available. Use
`--no-guided-setup` to install files without launching onboarding even in an
interactive session.

The installed command is:

```sh
~/.local/bin/scheduled-brightness
```

If `~/.local/bin` is not in your `PATH`, use that full path.

## Configure

If you skipped guided onboarding, run the interactive setup wizard inside
your KDE Plasma session:

```sh
~/.local/bin/scheduled-brightness setup
```

The wizard:

- Discovers displays through PowerDevil.
- Requires a unique display label and internal/external selector.
- Asks for day, night and minimum brightness percentages.
- Asks for morning/evening start times and transition duration.
- Validates the complete configuration before writing it.
- Creates the configuration with mode `0600`.
- Refuses to overwrite an existing configuration unless you type
  `REPLACE` at the explicit confirmation prompt.

The wizard does not call the brightness setter or enable the timer.

The default configuration path is
`$XDG_CONFIG_HOME/scheduled-brightness/config.toml`, falling back to
`~/.config/scheduled-brightness/config.toml`. The installer preserves an
existing configuration during installation, upgrade and uninstallation.

A generic manual example is available at
[`config.example.toml`](../config.example.toml). If editing it manually,
replace the display label with the exact value reported by PowerDevil.

### Edit the configuration manually

The existing configuration can be edited without rerunning setup or
reinstalling the application. With the default configuration location, open it
as your desktop user:

```sh
micro ~/.config/scheduled-brightness/config.toml
```

If you set an absolute `XDG_CONFIG_HOME`, edit
`$XDG_CONFIG_HOME/scheduled-brightness/config.toml` instead.

Find the existing `[schedule]` table and change only the setting you need.
For example, to begin the evening transition at 16:30:

```toml
evening_start = "16:30"
```

Do not add a second `[schedule]` table. Times must remain quoted 24-hour
`HH:MM` values. The transition begins at `evening_start` and reaches the
night target after `transition_minutes`; a 30-minute transition starting at
16:30 completes at 17:00.

Save in micro with `Ctrl+S`, then exit with `Ctrl+Q`. Validate the file and
inspect the current target:

```sh
~/.local/bin/scheduled-brightness doctor
~/.local/bin/scheduled-brightness preview
```

`doctor` checks configuration validity. `preview` calculates the target for
the current local time and does not call the brightness setter. The timer
reloads configuration on each one-minute evaluation, so an edit is picked up
on the next evaluation. No service restart or reinstallation is required.

## Preview and diagnostics

Before activation, inspect the calculated target:

```sh
~/.local/bin/scheduled-brightness preview
```

This validates the configuration, discovers the selected display, reads its
logical brightness and calculates the current target. It does not call the
setter, create runtime state or change brightness.

Run environment checks:

```sh
~/.local/bin/scheduled-brightness doctor
```

Show the current configuration and unit state:

```sh
~/.local/bin/scheduled-brightness status
```

Both commands are read-only. The diagnostic command checks Python and system
utilities, systemd unit origins, installation manifest hashes and modes,
configuration validity and whether exactly one discovered display matches
the configured selector.

## Enable the scheduler

After reviewing the preview, run:

```sh
~/.local/bin/scheduled-brightness enable
```

The command verifies the installation manifest and managed file hashes,
validates the configuration and display selection, runs the read-only
controller preview, and asks you to type `enable`. After confirmation it runs:

```sh
systemctl --user enable --now scheduled-brightness.timer
```

The timer has `OnStartupSec=0`, so enabling it starts the timer and causes an
immediate evaluation. That first evaluation may change hardware brightness.
The command therefore does not enable the timer silently.

The installer does not enable systemd user lingering. The timer runs while
the user's systemd manager is running; behavior after logout depends on the
user manager's existing configuration.

## Disable the scheduler

Run:

```sh
~/.local/bin/scheduled-brightness disable
```

Type `disable` to stop and disable the timer. This stops future evaluations.
An already-running one-shot service is allowed to finish; the command does not
interrupt it.

## Upgrade

Use a newer clean source checkout and repeat the preview/install process:

```sh
./install.sh
```

The manifest tracks the project version, source revision, managed paths,
SHA-256 hashes and file modes. An upgrade updates only unchanged
manifest-owned files. It refuses to overwrite locally modified managed files
or unmanaged destinations. Existing user configuration is preserved.

## Uninstall

From the installed command:

```sh
~/.local/bin/scheduled-brightness uninstall
```

The command previews removal and requires you to type `uninstall`. It removes
only unchanged files recorded in the manifest. User configuration, unrelated
files and runtime state are preserved.

If the timer or service is active/enabled, uninstallation refuses by default.
To explicitly stop and disable the units before removal:

```sh
~/.local/bin/scheduled-brightness uninstall --deactivate
```

This path previews the deactivation and requires the distinct confirmation
`deactivate-uninstall`. It stops the timer before the service and disables
enabled units. Stopping an active one-shot service can interrupt that
invocation; use this option only when intended.

If you still have the source checkout, the equivalent wrapper is:

```sh
./uninstall.sh
./uninstall.sh --deactivate
```

Both wrappers preview first. For non-interactive use, add `--yes` only after
reviewing the preview.

## Managed paths

| Resource | Location |
|---|---|
| Python application | `~/.local/lib/scheduled-brightness/` |
| Command launcher | `~/.local/bin/scheduled-brightness` |
| systemd service | `$XDG_CONFIG_HOME/systemd/user/scheduled-brightness.service` |
| systemd timer | `$XDG_CONFIG_HOME/systemd/user/scheduled-brightness.timer` |
| User configuration | `$XDG_CONFIG_HOME/scheduled-brightness/config.toml` |
| Installation manifest | `$XDG_STATE_HOME/scheduled-brightness/install-manifest.json` |

When `XDG_CONFIG_HOME` or `XDG_STATE_HOME` is unset or relative, the
installer uses `~/.config` and `~/.local/state`, respectively. The
application and command paths remain under `~/.local`.

The manifest directory is mode `0700` and the manifest is mode `0600`.
Configuration is mode `0600`. Application and unit files are mode `0644`;
the command launcher is mode `0755`.

## Troubleshooting

Start with:

```sh
~/.local/bin/scheduled-brightness doctor
~/.local/bin/scheduled-brightness status
```

Common causes of a failed preview include:

- The command is not running inside the user's KDE session.
- PowerDevil or the session bus is unavailable.
- The configured display label or internal/external selector no longer matches
  exactly one display.
- The user manager cannot resolve the installed unit files.
- The configuration contains invalid values.

### GitHub API rate limits

The v0.2.0 online bootstrap requires GitHub release API metadata. If GitHub
rate-limits that request, the v0.2.0 bootstrap stops; use the manual
checksum-sidecar procedure below. The updated bootstrap code adds an
API-independent fallback, but only when GitHub's `releases/latest` endpoint
resolves to the exact requested tag. That endpoint identifies the latest
published stable release. The fallback then verifies the exact archive
against its release SHA-256 sidecar before extraction. It deliberately
refuses older tags when the API is unavailable because their prerelease status
cannot be established through that fallback.

For a rate-limited older release, or when using the v0.2.0 bootstrap, open
the [GitHub Releases page](https://github.com/milan483/scheduled-brightness/releases),
select the requested tag, and confirm that the release is published and is not
marked **Pre-release**. Then download and verify its archive and sidecar.
Replace `0.2.0` below with the exact version you confirmed:

```sh
(
    set -eu
    version=0.2.0
    archive="scheduled-brightness-${version}.tar.gz"
    base="https://github.com/milan483/scheduled-brightness/releases/download"
    curl --proto-redir '=https' -fL -o "$archive" "$base/v${version}/$archive"
    curl --proto-redir '=https' -fL -o "$archive.sha256" "$base/v${version}/$archive.sha256"
    sha256sum --check "$archive.sha256"
    tar -xzf "$archive"
    cd "scheduled-brightness-${version}"
    ./install.sh
)
```

The checksum sidecar verifies the archive against the digest published with
that release over HTTPS; it is not a detached cryptographic signature.

### Untrusted parent ownership

The installer checks every parent directory in the installation paths. Parent
directories must be owned by root or by the current user and must not have
unsafe write permissions. A container or user namespace can expose a
system-owned directory under an unmapped owner such as `nobody`, causing the
check to fail even when the normal desktop session sees the expected owner.

Run the installer from a terminal inside your normal logged-in desktop
session, not from a container or remote namespace. If the same error occurs
there, inspect the ownership and permissions of the exact path components
before proceeding. On Linux, `namei -l "$HOME/.local/bin"` shows the owner
and mode of each component in the default installation path. Do not run the
installer as root, change ownership or permissions on system directories such
as `/home` as a workaround, or weaken the installer's checks.

Do not work around installer refusals by deleting files manually. A modified
managed file or unexpected unit path should be inspected before attempting an
upgrade or removal.

See [architecture](ARCHITECTURE.md) for runtime details and
[development and verification](DEVELOPMENT.md) for test boundaries.
