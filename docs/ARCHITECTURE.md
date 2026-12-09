# Architecture

## Scope

Scheduled Brightness adjusts a selected display's hardware brightness according
to local time. It uses KDE PowerDevil for brightness access and a systemd user
timer to invoke a short-lived Python controller.

The installed runtime deliberately has no custom resident daemon, GUI, network
access, ambient-light sensor, software dimming, Night Light control, direct
DDC/CI writes or third-party Python runtime dependency. The optional
`install_online.py` bootstrap is separate from the runtime and accesses only
GitHub release metadata or the latest-stable redirect, plus the exact requested
release archive and checksum sidecar. If the API is rate-limited, the updated
bootstrap code can use the redirect and sidecar only when GitHub confirms the
requested tag is the latest stable release. Older tags fail closed without API
metadata because their prerelease status cannot be independently established.

## Configuration and scheduling

Configuration is UTF-8 TOML loaded with Python's standard-library
`tomllib`. The controller validates the complete schema on every invocation.
Unknown keys, missing values, invalid types, unsafe brightness ranges,
overlapping transitions and invalid display selectors are rejected.

The configuration contains three tables:

- `[brightness]`: integer day, night and minimum percentages.
- `[schedule]`: local `HH:MM` morning/evening start times, transition duration
  and the `smoothstep` curve.
- `[display]`: exact PowerDevil `Label` and boolean `IsInternal` selector.

The selector must match exactly one discovered display. The controller does
not choose the first display, fan out to multiple displays or persist
PowerDevil's ephemeral D-Bus object names.

The scheduling function is pure. It accepts a naive local wall-clock time with
minute resolution and calculates the target using smoothstep:

```text
s(t) = 3t² - 2t³
```

The caller supplies local time. The scheduling module performs no clock
access, timezone conversion, file I/O or hardware operations. Target
percentages use integer arithmetic and round to the nearest integer, ties up.

## PowerDevil backend

`powerdevil.py` implements a synchronous one-shot adapter around the KDE
session bus.

- Calls use `busctl` with an argument array, captured output, no shell and
  bounded timeouts.
- Calls use the user session bus and disable implicit D-Bus service activation.
- JSON output is parsed with strict type and shape validation.
- Display names are discovered dynamically through
  `org.kde.ScreenBrightness.DisplaysDBusNames`.
- The current display metadata and logical brightness are read together for
  controller evaluation.
- The current D-Bus display object name is process-local and is never persisted.
- Brightness percentages are converted to the display's native logical range
  with integer rounding.
- The setter uses PowerDevil's contextual brightness method with indicator
  suppression and skips redundant requests.
- An optional expected-current check narrows the race between observation and
  the setter request.

A successful D-Bus reply confirms that PowerDevil accepted the request; it
does not prove physical hardware convergence. PowerDevil's logical brightness
may not reflect every external monitor-button adjustment. There is no direct
DDC/CI or non-silent setter fallback.

## One-shot controller

The controller exposes `run_once()` and the command-line entry point:

```sh
python3 -m scheduled_brightness.controller --dry-run
```

A normal invocation:

1. Acquires a non-blocking exclusive runtime lock.
2. Discovers displays and requires exactly one configured selector match.
3. Reads current logical brightness and the display-specific native maximum.
4. Calculates the target for one captured local-time snapshot.
5. Reconciles pending state and applies manual-override policy.
6. Calls the setter only when a change is required.
7. Persists state atomically and exits.

Lock contention skips the invocation. Missing or ambiguous displays, invalid
configuration/state, unavailable PowerDevil, D-Bus errors and timeouts fail
without an unintended setter call. The service does not restart-loop; a later
timer event provides another attempt.

### Manual override

The controller records the last successfully requested scheduler value. If a
later observed logical brightness differs, automation pauses for two hours.
A distinct observed value during the hold renews the pause. At expiry, the
current schedule is applied.

This is best-effort detection, not event monitoring. A one-shot process cannot
observe a manual change that occurs and is reversed between timer ticks. A
physical monitor control may not update PowerDevil's logical value, and a
manual change that results in the same observed value is indistinguishable.

### Runtime state and recovery

State is stored under
`$XDG_RUNTIME_DIR/scheduled-brightness`:

- Directory mode `0700`; lock and state files mode `0600`.
- One state file per stable display selector, named by a SHA-256 digest.
- Strict JSON schema/version validation.
- Symlinks, unsafe ownership/modes, duplicate keys and corrupt state fail closed.
- Atomic replacement, file and directory fsync, and a non-blocking file lock.
- Pending write intent is persisted before a setter call.

On the next invocation, a pending write is reconciled against the observed
brightness. A match to the target means the write completed; a match to the
previous value permits a retry using the current schedule; a third value is
treated as an external change. Runtime state is volatile and is lost when the
user runtime directory is removed at logout or reboot.

### Dry-run

`--dry-run` validates configuration, discovers the selected display, reads
logical brightness and calculates the target. It does not call the setter,
create runtime state or write state. It still requires access to the user's
PowerDevil session.

## systemd user units

The source unit definitions live in `systemd/user/`.

### Service

`scheduled-brightness.service` is `Type=oneshot`, has no restart policy and
has a bounded start timeout. It invokes the installed controller with
`/usr/bin/python3 -P -S`, a fixed `PATH=/usr/bin` and an explicit
`PYTHONPATH`.

The installer precompiles the allowlisted Python modules. The service reads
the application tree under `ProtectHome=read-only` and writes runtime state
only to its managed runtime directory.

Sandboxing includes `NoNewPrivileges`, an empty capability bounding set,
`ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp`,
`PrivateDevices`, `RestrictAddressFamilies=AF_UNIX`, kernel/hostname/clock
protection, `RestrictSUIDSGID`, `RestrictRealtime`, native syscall
architecture, `MemoryDenyWriteExecute`, process visibility restrictions and
a restrictive umask. AF_UNIX is required for the user session bus.

### Timer

The timer evaluates once per minute. It also uses:

| Directive | Effect |
|---|---|
| `OnStartupSec=0` | Immediate evaluation when the timer starts |
| `AccuracySec=5s` | Bounds calendar timer coalescing |
| `Persistent=true` | One catch-up evaluation after missed calendar events |
| `OnClockChange=true` | Re-evaluate after realtime clock jumps |
| `OnTimezoneChange=true` | Re-evaluate after local timezone changes |
| `WakeSystem=false` | Do not wake a suspended machine |

Missed minute events are not replayed individually. A single invocation
calculates the target for the current local time. Enabling the timer starts it
immediately because of `OnStartupSec=0`. The file-deployment stage never
enables or starts the timer. Interactive post-install onboarding may offer
activation after a read-only preview and explicit `enable` confirmation. The
installer does not enable user lingering.

## Installation and removal

The standard-library deployment manager installs an explicit allowlist of
runtime modules, two systemd unit files and one command launcher into
per-user paths. It does not copy tests, documentation, Git metadata or the
example configuration.

An installation manifest records the project version, source revision,
managed paths, SHA-256 hashes and file modes. Before writing, the installer
checks ownership, permissions, symlinks, existing manifest entries and
systemd unit origins. Files are staged and atomically replaced; the manifest
is written last. Failed verification or reload triggers rollback.

The uninstaller removes only unchanged manifest-owned files. It preserves
configuration and unrelated files. Active/enabled units block normal removal;
an explicit deactivation option is required to stop and disable them.

The file-deployment stage leaves the timer disabled/inactive and does not
create configuration, change brightness or enable lingering. Optional guided
onboarding can create configuration and offers activation only after the
read-only preview and explicit confirmation. See
[installation and removal](INSTALLATION.md) for the commands and confirmation
boundaries.

## Resource use

A ten-minute measurement of the installed production timer on the reference
CachyOS system measured **0.094664% average gross service-cgroup CPU**. The
measurement included service sandbox setup and waited child processes across
ten one-minute evaluations. The display already matched its target, so the
brightness setter was not called.

This is one reference-system no-op measurement, not a universal CPU guarantee
or a measurement of every transition workload.

## Verification boundaries

Automated tests mock PowerDevil and systemd calls. They verify parsing,
scheduling, state recovery, setter arguments, deployment rollback, shell
entrypoints and management-command safety. CI runs the suite on Python 3.11
through 3.14 and statically verifies the systemd user units.

Native integration has been exercised on a reference CachyOS/KDE Plasma
Wayland system. It does not establish compatibility with every distribution,
Plasma release, PowerDevil version or display. In particular, physical
brightness convergence and manual override detection can vary by hardware.
