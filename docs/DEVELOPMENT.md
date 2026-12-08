# Development and verification

## Requirements

- Python 3.11 or newer.
- No third-party Python runtime or test dependencies.
- Bash and a POSIX shell for validating the user-facing entrypoints.
- `systemd-analyze` for static unit verification.

The automated suite is designed to run without a KDE session, user systemd
manager, display hardware or elevated privileges. PowerDevil and systemd calls
are mocked in unit tests.

## Local verification

Run from the repository root:

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q scheduled_brightness tests install_online.py
bash -n install.sh uninstall.sh
sh -n bin/scheduled-brightness
systemd-analyze --user verify \
  systemd/user/scheduled-brightness.service \
  systemd/user/scheduled-brightness.timer
systemd-analyze calendar '*-*-* *:*:00'
git diff --check
```

The deployment tests use temporary home/config/state directories and an
injected systemd command runner. They do not install files into the developer's
home directory or alter a live user manager.

## Continuous integration

[The CI workflow](../.github/workflows/ci.yml) runs on pull requests and
pushes to the default branch. It:

- Tests Python 3.11, 3.12, 3.13 and 3.14.
- Runs the standard-library unit suite.
- Compiles Python sources.
- Validates the shell entrypoints.
- Verifies the systemd user units and timer calendar expression.

The workflow has read-only repository contents permission, pinned GitHub
Actions revisions, bounded job timeouts and no secrets or privileged host
access.

Hosted CI cannot certify physical monitor behavior, a live KDE session or
PowerDevil integration. Static unit validation is not runtime activation.

## Project structure

| Path | Responsibility |
|---|---|
| `scheduled_brightness/config.py` | Strict TOML parsing and validated configuration records |
| `scheduled_brightness/curve.py` | Pure local-time interpolation |
| `scheduled_brightness/powerdevil.py` | Bounded PowerDevil D-Bus adapter |
| `scheduled_brightness/controller.py` | One-shot schedule evaluation |
| `scheduled_brightness/state.py` | Locked, atomic runtime state and recovery |
| `scheduled_brightness/deployment.py` | Manifest-based per-user install/uninstall |
| `scheduled_brightness/setup.py` | Interactive display and configuration wizard |
| `scheduled_brightness/onboarding.py` | Source-tree post-install setup, preview and explicit activation flow; intentionally not copied into the managed runtime package |
| `install_online.py` | Standalone, version-pinned release bootstrap; not installed at runtime |
| `scheduled_brightness/admin.py` | Read-only diagnostics and explicit timer controls |
| `scheduled_brightness/cli.py` | Public management command dispatcher |
| `bin/scheduled-brightness` | Installed command launcher |
| `install.sh`, `uninstall.sh` | Guided source-checkout entrypoints |
| `systemd/user/` | One-shot service and timer definitions |
| `tests/` | Standard-library unit and safety tests |

## Design constraints

- Keep schedule calculation and configuration validation pure and independently
  testable.
- Keep the runtime dependency set at zero third-party packages.
- Do not add a resident daemon, network access, software dimming, Night Light
  manipulation or direct DDC/CI writes without an explicit architectural
  decision.
- Use PowerDevil's native API and physical granularity evidence; never infer
  hardware resolution from a logical range.
- Do not persist ephemeral D-Bus object names.
- Keep all child-process calls bounded, argument-vector based and shell-free.
- Keep the service one-shot and sandboxed.
- Preserve disabled-by-default installation. Configuration, preview and
  diagnostics must not activate the timer or call the brightness setter.
- Require explicit confirmation for timer activation, deactivation and
  destructive removal.
- Preserve user configuration and unmanaged files during install, upgrade and
  uninstall.

## Native testing

Native testing requires a KDE Plasma Wayland session with PowerDevil. Start
with the read-only commands:

```sh
scheduled-brightness doctor
scheduled-brightness preview
scheduled-brightness status
```

A normal controller invocation can change hardware brightness. Do not use it
as a test or demonstration unless that change is intended. Enabling the timer
causes an immediate evaluation and requires explicit confirmation.

Native measurements should record the distribution, Plasma and systemd
versions, Python version, display interface and workload. Do not publish
machine-specific display labels, local paths, personal configuration or raw
logs without reviewing them for private information.

## Resource measurement

The reference production timer measured 0.094664% average gross service-cgroup
CPU over a 600-second interval containing ten one-minute no-op evaluations.
The measurement included the service sandbox and waited child processes.
This is one reference-system measurement, not a universal guarantee. See
[architecture](ARCHITECTURE.md) for scope and limitations.

## Release integrity

Create version tags only from the final merged release commit. Sign each new
release tag and verify it before publishing:

```sh
git tag -s vX.Y.Z -m "Scheduled Brightness vX.Y.Z"
git tag -v vX.Y.Z
```

Do not move or delete a published `v*` tag. Repository rules protect matching
release tags against updates and deletion. Build release archives from the
exact tagged commit and publish the SHA-256 digest with the release assets.
Also publish a `.sha256` sidecar beside the archive:

```sh
archive="scheduled-brightness-X.Y.Z.tar.gz"
sha256sum "$archive" > "$archive.sha256"
sha256sum --check "$archive.sha256"
```

Verify the sidecar before upload. The API-rate-limit fallback depends on this
exact filename-and-digest format.

The existing v0.2.0 tag predates this signing procedure and remains unchanged.
Apply signed-tag requirements to subsequent releases.

## Pull requests

Before opening a pull request:

1. Run the complete local verification suite.
2. Add or update automated tests for behavioral changes.
3. Explain user-visible behavior and safety implications.
4. Document compatibility limitations and any native evidence.
5. Confirm that no personal configuration, display identifiers, credentials,
   private workflow references or unrelated local files are included.

See [CONTRIBUTING.md](../CONTRIBUTING.md) for the contributor workflow.
