# Contributing

Thanks for considering a contribution.

## Before opening an issue

For a runtime or installation problem, run:

```sh
scheduled-brightness doctor
scheduled-brightness status
```

Include the distribution, KDE Plasma version, Python version and relevant
error messages. Review logs before sharing them. Remove usernames, local
paths, display labels, serial numbers and other personal information.

## Development setup

Requirements:

- Python 3.11 or newer.
- No third-party Python test dependencies.
- Bash and a POSIX shell for entrypoint checks.
- `systemd-analyze` for static unit verification.

Run the suite from the repository root:

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q scheduled_brightness tests
bash -n install.sh uninstall.sh
sh -n bin/scheduled-brightness
systemd-analyze --user verify \
  systemd/user/scheduled-brightness.service \
  systemd/user/scheduled-brightness.timer
systemd-analyze calendar '*-*-* *:*:00'
git diff --check
```

The automated suite uses mocked PowerDevil/systemd calls and temporary
filesystem locations. It must not modify a developer's live user manager or
display brightness.

## Contribution guidelines

- Open an issue to discuss significant behavior or architecture changes.
- Keep pull requests focused and explain the user-visible effect.
- Add or update automated tests for behavioral changes.
- Before merge, require a reviewer other than the PR author to independently inspect the full implementation range and affected dependencies. Record the implementation base, reviewed head, reviewer, findings and disposition on the PR. CI success and author self-review do not substitute for independent review; maintainer merge authorization remains separate.
- Preserve disabled-by-default installation and explicit activation.
- Keep network access out of the installed runtime. The optional online
  bootstrap must remain a separate, explicitly invoked, exact-version and
  SHA-256-verified release installer. Any broader network installation,
  privileged operation, package installation or third-party runtime
  dependency requires prior discussion.
- Document known compatibility limitations and native test conditions.
- Do not include private machine configuration, credentials, raw personal
  logs or unrelated local changes.

See [development and verification](docs/DEVELOPMENT.md) and
[architecture](docs/ARCHITECTURE.md) for project constraints.
