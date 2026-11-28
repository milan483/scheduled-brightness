# Repository instructions

Scheduled Brightness targets KDE Plasma Wayland and KDE PowerDevil. Read
[architecture](docs/ARCHITECTURE.md), [installation](docs/INSTALLATION.md)
and [development](docs/DEVELOPMENT.md) before changing behavior.

- Keep scheduling and configuration validation pure and independently testable.
- Keep third-party Python runtime dependencies at zero.
- Do not add a resident daemon, network access, software dimming, Night Light
  manipulation or direct DDC/CI writes without an explicit architectural
  decision.
- Never persist ephemeral PowerDevil D-Bus object names.
- Keep child-process calls bounded, argument-vector based and shell-free.
- Preserve the one-shot service, systemd sandbox and disabled-by-default
  installation behavior.
- Configuration, preview and diagnostics must not call the brightness setter.
- Timer activation, deactivation and destructive removal require explicit
  confirmation.
- Preserve user configuration and unmanaged files during deployment changes.
- Add automated tests for every testable behavioral change.
- Run the standard-library test suite, compile check, shell syntax checks and
  systemd unit verification before proposing a change.
- Never use production display settings, local display identifiers, personal
  configuration or a live brightness change as test fixtures.
