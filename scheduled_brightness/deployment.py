"""Safe per-user installation and removal for Scheduled Brightness.

The deployment commands only install files and reload systemd's user-unit
catalogue. They never enable or start the timer. Actual deployment is a
separate user-authorized operation.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import importlib.util
import json
import math
import os
import py_compile
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from typing import Iterator, Mapping


PROJECT_NAME = "scheduled-brightness"
MANIFEST_NAME = "install-manifest.json"
MANIFEST_SCHEMA_VERSION = 1
MANIFEST_MAX_BYTES = 64 * 1024
FILE_MAX_BYTES = 2 * 1024 * 1024
DIRECTORY_MODE = 0o755
PRIVATE_DIRECTORY_MODE = 0o700
FILE_MODE = 0o644
COMMAND_MODE = 0o755
MANIFEST_MODE = 0o600
SYSTEMCTL = "/usr/bin/systemctl"
SYSTEMD_ANALYZE = "/usr/bin/systemd-analyze"
GIT = "/usr/bin/git"

PACKAGE_FILES = (
    "__init__.py",
    "__main__.py",
    "_records.py",
    "admin.py",
    "cli.py",
    "config.py",
    "curve.py",
    "controller.py",
    "deployment.py",
    "powerdevil.py",
    "setup.py",
    "state.py",
)
UNIT_FILES = (
    "scheduled-brightness.service",
    "scheduled-brightness.timer",
)
COMMAND_FILES = ("scheduled-brightness",)
APPLICATION_PATHS = frozenset(
    f"scheduled_brightness/{name}" for name in PACKAGE_FILES
)
UNIT_PATHS = frozenset(UNIT_FILES)
COMMAND_PATHS = frozenset(COMMAND_FILES)
RUNTIME_SOURCE_FILES = PACKAGE_FILES
ENABLED_STATES = frozenset(
    {"enabled", "enabled-runtime", "linked", "linked-runtime", "alias"}
)
DISABLED_STATES = frozenset({"disabled", "static", "not-found"})
ACTIVE_STATES = frozenset({"active", "activating", "reloading", "deactivating"})
INACTIVE_STATES = frozenset({"inactive", "failed", "not-found", "dead"})
_SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)


class DeploymentError(RuntimeError):
    """An installation operation cannot safely continue."""


class _ConcurrentActivationError(DeploymentError):
    """An external actor activated a unit during installation; preserve files."""


@dataclass(frozen=True, slots=True)
class InstallPaths:
    """Resolved per-user paths; configuration is recorded but never modified."""

    home: Path
    application_root: Path
    unit_directory: Path
    bin_directory: Path
    manifest_directory: Path
    manifest_file: Path
    config_file: Path

    def __post_init__(self) -> None:
        for value in (
            self.home,
            self.application_root,
            self.unit_directory,
            self.bin_directory,
            self.manifest_directory,
            self.manifest_file,
            self.config_file,
        ):
            if not isinstance(value, Path) or not value.is_absolute():
                raise DeploymentError("all installation paths must be absolute")
        if self.manifest_file != self.manifest_directory / MANIFEST_NAME:
            raise DeploymentError("manifest file must be inside its managed directory")

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str] | None = None,
    ) -> InstallPaths:
        source = os.environ if environ is None else environ
        try:
            home_value = source.get("HOME")
            home_candidate = Path(home_value) if home_value else Path.home()
            if not home_candidate.is_absolute():
                home_candidate = Path.home()
            home = home_candidate.resolve(strict=True)
        except OSError as exc:
            raise DeploymentError("the current user's home directory is unavailable") from exc

        config_value = source.get("XDG_CONFIG_HOME")
        config_home = Path(config_value) if config_value else home / ".config"
        if not config_home.is_absolute():
            config_home = home / ".config"

        state_value = source.get("XDG_STATE_HOME")
        state_home = Path(state_value) if state_value else home / ".local" / "state"
        if not state_home.is_absolute():
            state_home = home / ".local" / "state"

        return cls(
            home=home,
            application_root=home / ".local" / "lib" / PROJECT_NAME,
            unit_directory=config_home / "systemd" / "user",
            bin_directory=home / ".local" / "bin",
            manifest_directory=state_home / PROJECT_NAME,
            manifest_file=state_home / PROJECT_NAME / MANIFEST_NAME,
            config_file=config_home / PROJECT_NAME / "config.toml",
        )

    @classmethod
    def under_home(
        cls,
        home: Path,
        *,
        config_home: Path | None = None,
        state_home: Path | None = None,
    ) -> InstallPaths:
        """Construct explicit paths for tests and controlled callers."""
        home = Path(home).absolute()
        config_root = home / ".config" if config_home is None else Path(config_home).absolute()
        state_root = (
            home / ".local" / "state"
            if state_home is None
            else Path(state_home).absolute()
        )
        manifest_directory = state_root / PROJECT_NAME
        return cls(
            home=home,
            application_root=home / ".local" / "lib" / PROJECT_NAME,
            unit_directory=config_root / "systemd" / "user",
            bin_directory=home / ".local" / "bin",
            manifest_directory=manifest_directory,
            manifest_file=manifest_directory / MANIFEST_NAME,
            config_file=config_root / PROJECT_NAME / "config.toml",
        )


@dataclass(frozen=True, slots=True)
class FileEntry:
    area: str
    path: str
    sha256: str
    mode: int = FILE_MODE

    @property
    def key(self) -> tuple[str, str]:
        return self.area, self.path

    def to_mapping(self) -> dict[str, object]:
        return {
            "area": self.area,
            "path": self.path,
            "sha256": self.sha256,
            "mode": self.mode,
        }

    @classmethod
    def from_mapping(cls, raw: object) -> FileEntry:
        if type(raw) is not dict or set(raw) != {"area", "path", "sha256", "mode"}:
            raise DeploymentError("installation manifest contains an invalid file entry")
        area = raw["area"]
        path = raw["path"]
        digest = raw["sha256"]
        mode = raw["mode"]
        if type(area) is not str or type(path) is not str:
            raise DeploymentError("installation manifest file identity is invalid")
        if (area, path) not in {
            *(("application", value) for value in APPLICATION_PATHS),
            *(("unit", value) for value in UNIT_PATHS),
            *(("command", value) for value in COMMAND_PATHS),
        }:
            raise DeploymentError("installation manifest contains an unmanaged path")
        if type(digest) is not str or _SHA256.fullmatch(digest) is None:
            raise DeploymentError("installation manifest contains an invalid SHA-256 digest")
        expected_mode = {
            "application": FILE_MODE,
            "unit": FILE_MODE,
            "command": COMMAND_MODE,
        }[area]
        if type(mode) is not int or mode != expected_mode:
            raise DeploymentError("installation manifest contains an unexpected file mode")
        return cls(area=area, path=path, sha256=digest, mode=mode)


@dataclass(frozen=True, slots=True)
class Manifest:
    project: str
    schema_version: int
    version: str
    source_revision: str
    files: tuple[FileEntry, ...]

    def to_bytes(self) -> bytes:
        value = {
            "project": self.project,
            "schema_version": self.schema_version,
            "version": self.version,
            "source_revision": self.source_revision,
            "files": [entry.to_mapping() for entry in self.files],
        }
        return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
            "utf-8"
        )

    @classmethod
    def from_bytes(cls, content: bytes) -> Manifest:
        try:
            raw = json.loads(
                content.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except DeploymentError:
            raise
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise DeploymentError("installation manifest is not valid UTF-8 JSON") from exc

        if type(raw) is not dict or set(raw) != {
            "project",
            "schema_version",
            "version",
            "source_revision",
            "files",
        }:
            raise DeploymentError("installation manifest has an unexpected schema")
        if raw["project"] != PROJECT_NAME:
            raise DeploymentError("installation manifest belongs to another project")
        if type(raw["schema_version"]) is not int or raw["schema_version"] != MANIFEST_SCHEMA_VERSION:
            raise DeploymentError("installation manifest version is unsupported")
        version = raw["version"]
        revision = raw["source_revision"]
        if (
            type(version) is not str
            or not version
            or len(version) > 128
            or any(ord(character) < 32 for character in version)
        ):
            raise DeploymentError("installation manifest version is invalid")
        if type(revision) is not str or not (
            revision == "unknown" or re.fullmatch(r"[0-9a-f]{40}", revision)
        ):
            raise DeploymentError("installation manifest source revision is invalid")
        files_raw = raw["files"]
        if type(files_raw) is not list or len(files_raw) > (
            len(APPLICATION_PATHS) + len(UNIT_PATHS) + len(COMMAND_PATHS)
        ):
            raise DeploymentError("installation manifest file list is invalid")
        files = tuple(FileEntry.from_mapping(item) for item in files_raw)
        keys = [entry.key for entry in files]
        if len(keys) != len(set(keys)):
            raise DeploymentError("installation manifest contains duplicate file entries")
        return cls(
            project=PROJECT_NAME,
            schema_version=MANIFEST_SCHEMA_VERSION,
            version=version,
            source_revision=revision,
            files=files,
        )


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DeploymentError("installation manifest contains duplicate JSON keys")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise DeploymentError(f"installation manifest contains invalid JSON constant {value}")


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _safe_directory(
    path: Path,
    *,
    uid: int,
    create: bool,
    final_mode: int,
    created: list[Path] | None = None,
) -> bool:
    """Validate every path component without following symlinks.

    Missing paths are allowed in preview mode. Newly created ancestors use
    0755; the requested final directory uses final_mode.
    """
    path = Path(os.path.abspath(path))
    if not path.is_absolute():
        raise DeploymentError("installation directory path is not absolute")
    current = Path(path.anchor)
    for component in path.parts[1:]:
        current = current / component
        is_final = current == path
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            if not create:
                return False
            mode = final_mode if is_final else DIRECTORY_MODE
            try:
                os.mkdir(current, mode)
            except FileExistsError:
                pass
            except OSError as exc:
                raise DeploymentError(f"could not create installation directory: {current}") from exc
            else:
                if created is not None:
                    created.append(current)
                try:
                    os.chmod(current, mode, follow_symlinks=False)
                except OSError as exc:
                    raise DeploymentError(f"could not set installation directory permissions: {current}") from exc
            try:
                info = os.lstat(current)
            except OSError as exc:
                raise DeploymentError(f"could not inspect installation directory: {current}") from exc
        except OSError as exc:
            raise DeploymentError(f"could not inspect installation path: {current}") from exc

        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise DeploymentError(f"installation path contains a symlink or non-directory: {current}")
        if is_final:
            if info.st_uid != uid:
                raise DeploymentError(f"installation directory is not owned by the current user: {current}")
            actual_mode = stat.S_IMODE(info.st_mode)
            if final_mode == PRIVATE_DIRECTORY_MODE:
                if actual_mode != PRIVATE_DIRECTORY_MODE:
                    raise DeploymentError(f"private installation directory must have mode 0700: {current}")
            elif actual_mode & 0o022 or actual_mode & 0o700 != 0o700:
                raise DeploymentError(f"installation directory has unsafe permissions: {current}")
        else:
            if info.st_uid not in {0, uid}:
                raise DeploymentError(f"installation path has an untrusted parent owner: {current}")
            if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
                raise DeploymentError(f"installation path has a writable parent: {current}")
    return True


def _read_regular_file(
    path: Path,
    *,
    uid: int,
    expected_mode: int | None = None,
    maximum: int = FILE_MAX_BYTES,
) -> tuple[bytes, int] | None:
    try:
        initial = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DeploymentError(f"could not inspect managed file: {path}") from exc

    if stat.S_ISLNK(initial.st_mode) or not stat.S_ISREG(initial.st_mode):
        raise DeploymentError(f"managed path is not a regular file: {path}")
    if initial.st_uid != uid:
        raise DeploymentError(f"managed file is not owned by the current user: {path}")
    mode = stat.S_IMODE(initial.st_mode)
    if expected_mode is not None and mode != expected_mode:
        raise DeploymentError(f"managed file permissions changed: {path}")
    if initial.st_size > maximum:
        raise DeploymentError(f"managed file is unexpectedly large: {path}")

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise DeploymentError(f"could not open managed file safely: {path}") from exc
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_uid != uid
            or opened.st_dev != initial.st_dev
            or opened.st_ino != initial.st_ino
            or stat.S_IMODE(opened.st_mode) != mode
        ):
            raise DeploymentError(f"managed file changed during inspection: {path}")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            content = stream.read(maximum + 1)
        if len(content) > maximum:
            raise DeploymentError(f"managed file is unexpectedly large: {path}")
        return content, mode
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _fsync_directory(path: Path) -> None:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _atomic_write(path: Path, content: bytes, mode: int) -> None:
    descriptor = -1
    temporary: str | None = None
    try:
        descriptor, temporary = tempfile.mkstemp(
            prefix=".scheduled-brightness-",
            suffix=".tmp",
            dir=path.parent,
        )
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        _fsync_directory(path.parent)
    except OSError as exc:
        raise DeploymentError(f"could not atomically write managed file: {path}") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            except OSError:
                pass


def _atomic_unlink(path: Path) -> None:
    try:
        os.unlink(path)
        _fsync_directory(path.parent)
    except OSError as exc:
        raise DeploymentError(f"could not remove managed file: {path}") from exc


@dataclass(frozen=True, slots=True)
class UnitStatus:
    active: str
    enabled: str
    fragment_path: str | None = None

    @property
    def is_active(self) -> bool:
        return self.active in ACTIVE_STATES

    @property
    def is_enabled(self) -> bool:
        return self.enabled in ENABLED_STATES


class SystemdManager:
    """Small, injectable systemd user-manager adapter."""

    def __init__(self, runner=None, *, timeout_seconds: float = 10.0) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(float(timeout_seconds))
            or timeout_seconds <= 0
        ):
            raise ValueError("systemd command timeout must be a finite positive number")
        self._runner = subprocess.run if runner is None else runner
        self._timeout = float(timeout_seconds)

    def _run(
        self,
        command: list[str],
        *,
        allowed_returncodes: frozenset[int] = frozenset({0}),
    ) -> tuple[str, int]:
        try:
            result = self._runner(
                command,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise DeploymentError(f"required systemd executable is unavailable: {command[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise DeploymentError(f"systemd command timed out: {' '.join(command)}") from exc
        except OSError as exc:
            raise DeploymentError(f"could not execute systemd command: {command[0]}") from exc
        if result.returncode not in allowed_returncodes:
            detail = (result.stderr or result.stdout or "").strip()[:400]
            raise DeploymentError(
                f"systemd command failed ({result.returncode}): {detail or command[0]}"
            )
        return (result.stdout or "").strip(), result.returncode

    def _query(self, verb: str, unit: str) -> str:
        output, _ = self._run(
            [SYSTEMCTL, "--user", verb, unit],
            allowed_returncodes=frozenset({0, 1, 2, 3, 4}),
        )
        state = output.splitlines()[-1].strip() if output else ""
        if not state:
            raise DeploymentError(f"systemd returned no {verb} state for {unit}")
        return state

    def inspect(self) -> dict[str, UnitStatus]:
        result: dict[str, UnitStatus] = {}
        for unit in UNIT_FILES:
            fragment, _ = self._run(
                [SYSTEMCTL, "--user", "show", unit, "--property=FragmentPath", "--value"],
                allowed_returncodes=frozenset({0, 1, 2, 3, 4}),
            )
            result[unit] = UnitStatus(
                active=self._query("is-active", unit),
                enabled=self._query("is-enabled", unit),
                fragment_path=fragment or None,
            )
        return result

    @staticmethod
    def validate_states(states: Mapping[str, UnitStatus]) -> None:
        for unit, status in states.items():
            if status.active not in ACTIVE_STATES | INACTIVE_STATES:
                raise DeploymentError(f"{unit} has an unrecognized active state: {status.active}")
            if status.enabled not in ENABLED_STATES | DISABLED_STATES:
                raise DeploymentError(f"{unit} has an unrecognized enablement state: {status.enabled}")

    @classmethod
    def assert_inactive_states(cls, states: Mapping[str, UnitStatus]) -> None:
        cls.validate_states(states)
        for unit, status in states.items():
            if status.is_active:
                raise DeploymentError(f"{unit} is active; refusing to change its installation")
            if status.active not in INACTIVE_STATES:
                raise DeploymentError(f"{unit} has an unrecognized active state: {status.active}")
            if status.is_enabled:
                raise DeploymentError(f"{unit} is enabled; refusing to change its installation")
            if status.enabled not in DISABLED_STATES:
                raise DeploymentError(f"{unit} has an unrecognized enablement state: {status.enabled}")

    def assert_inactive(self) -> dict[str, UnitStatus]:
        states = self.inspect()
        self.assert_inactive_states(states)
        return states

    def verify(self, unit_paths: tuple[Path, ...]) -> None:
        self._run(
            [SYSTEMD_ANALYZE, "--user", "verify", *(str(path) for path in unit_paths)]
        )

    def daemon_reload(self) -> None:
        self._run([SYSTEMCTL, "--user", "daemon-reload"])

    def enable_timer(self) -> None:
        """Enable the timer and start it, causing an immediate evaluation."""
        states = self.inspect()
        self.validate_states(states)
        timer = states[UNIT_FILES[1]]
        if timer.is_enabled and timer.is_active:
            return
        self._run(
            [SYSTEMCTL, "--user", "enable", "--now", UNIT_FILES[1]]
        )
        states = self.inspect()
        self.validate_states(states)
        timer = states[UNIT_FILES[1]]
        if not timer.is_enabled or not timer.is_active:
            raise DeploymentError(
                "systemd did not leave the scheduled-brightness timer enabled and active"
            )

    def disable_timer(self) -> None:
        """Disable and stop only the timer; an already-running oneshot may finish."""
        states = self.inspect()
        self.validate_states(states)
        timer = states[UNIT_FILES[1]]
        if timer.is_active or timer.is_enabled:
            self._run(
                [SYSTEMCTL, "--user", "disable", "--now", UNIT_FILES[1]]
            )
        states = self.inspect()
        self.validate_states(states)
        timer = states[UNIT_FILES[1]]
        if timer.is_active or timer.is_enabled:
            raise DeploymentError(
                "systemd did not leave the scheduled-brightness timer disabled and inactive"
            )

    def deactivate(self) -> None:
        states = self.inspect()
        self.validate_states(states)
        for unit in (UNIT_FILES[1], UNIT_FILES[0]):
            status = states[unit]
            if status.is_active:
                self._run([SYSTEMCTL, "--user", "stop", unit])
            if status.is_enabled:
                self._run([SYSTEMCTL, "--user", "disable", unit])
        self.assert_inactive()


@dataclass(frozen=True, slots=True)
class _FileSnapshot:
    path: Path
    previous: bytes | None
    previous_mode: int | None
    applied_digest: str | None
    applied_mode: int | None


class DeploymentManager:
    """Transactional file deployment with manifest-owned rollback/removal."""

    def __init__(
        self,
        paths: InstallPaths,
        source_root: Path,
        *,
        systemd: SystemdManager | None = None,
        uid: int | None = None,
        source_revision: str | None = None,
    ) -> None:
        self.paths = paths
        self.source_root = Path(source_root).resolve()
        self.systemd = SystemdManager() if systemd is None else systemd
        self.uid = os.getuid() if uid is None else uid
        self.source_revision = source_revision

    def _ensure_layout(self, *, create: bool, created: list[Path]) -> bool:
        _safe_directory(
            self.paths.home,
            uid=self.uid,
            create=False,
            final_mode=DIRECTORY_MODE,
        )
        available = True
        for path, mode in (
            (self.paths.application_root, DIRECTORY_MODE),
            (self.paths.application_root / "scheduled_brightness", DIRECTORY_MODE),
            (self.paths.unit_directory, DIRECTORY_MODE),
            (self.paths.bin_directory, DIRECTORY_MODE),
            (self.paths.manifest_directory, PRIVATE_DIRECTORY_MODE),
        ):
            if not _safe_directory(
                path,
                uid=self.uid,
                create=create,
                final_mode=mode,
                created=created,
            ):
                available = False
        return available

    @contextmanager
    def _operation_lock(self, *, create: bool, created: list[Path]) -> Iterator[None]:
        if create:
            _safe_directory(
                self.paths.manifest_directory,
                uid=self.uid,
                create=True,
                final_mode=PRIVATE_DIRECTORY_MODE,
                created=created,
            )
        else:
            exists = _safe_directory(
                self.paths.manifest_directory,
                uid=self.uid,
                create=False,
                final_mode=PRIVATE_DIRECTORY_MODE,
            )
            if not exists:
                yield
                return

        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(self.paths.manifest_directory, flags)
        except OSError as exc:
            raise DeploymentError("could not open the private installation manifest directory") from exc
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise DeploymentError("another installation operation is already running") from exc
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    def _source_revision(self) -> str:
        if self.source_revision is not None:
            return self.source_revision
        try:
            result = subprocess.run(
                [GIT, "-C", str(self.source_root), "rev-parse", "--verify", "HEAD"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            status = subprocess.run(
                [GIT, "-C", str(self.source_root), "status", "--porcelain", "--untracked-files=all"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            return "unknown"
        revision = result.stdout.strip()
        if (
            result.returncode == 0
            and status.returncode == 0
            and not status.stdout.strip()
            and re.fullmatch(r"[0-9a-f]{40}", revision)
        ):
            return revision
        return "unknown"

    def _missing_directories(self) -> tuple[Path, ...]:
        missing: set[Path] = set()
        targets = (
            self.paths.application_root,
            self.paths.application_root / "scheduled_brightness",
            self.paths.unit_directory,
            self.paths.bin_directory,
            self.paths.manifest_directory,
        )
        for target in targets:
            current = target
            while not os.path.lexists(current):
                missing.add(current)
                parent = current.parent
                if parent == current:
                    break
                current = parent
        return tuple(sorted(missing, key=lambda path: (len(path.parts), str(path))))

    def _build_manifest(self) -> tuple[Manifest, dict[tuple[str, str], bytes]]:
        metadata_path = self.source_root / "pyproject.toml"
        metadata = _read_regular_file(metadata_path, uid=self.uid, maximum=64 * 1024)
        if metadata is None:
            raise DeploymentError("source project metadata is missing")
        try:
            project = tomllib.loads(metadata[0].decode("utf-8"))["project"]
        except (UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
            raise DeploymentError("source project metadata is invalid") from exc
        if type(project) is not dict or project.get("name") != PROJECT_NAME or type(project.get("version")) is not str:
            raise DeploymentError("source project identity or version is invalid")
        version = project["version"]
        if not version or len(version) > 128:
            raise DeploymentError("source project version is invalid")

        entries: list[FileEntry] = []
        contents: dict[tuple[str, str], bytes] = {}
        for area, relative, source, mode in (
            *(
                (
                    "application",
                    f"scheduled_brightness/{name}",
                    self.source_root / "scheduled_brightness" / name,
                    FILE_MODE,
                )
                for name in PACKAGE_FILES
            ),
            *(
                ("unit", name, self.source_root / "systemd" / "user" / name, FILE_MODE)
                for name in UNIT_FILES
            ),
            *(
                ("command", name, self.source_root / "bin" / name, COMMAND_MODE)
                for name in COMMAND_FILES
            ),
        ):
            value = _read_regular_file(source, uid=self.uid)
            if value is None:
                raise DeploymentError(f"required installation source is missing: {source}")
            content, _ = value
            entry = FileEntry(area=area, path=relative, sha256=_digest(content), mode=mode)
            entries.append(entry)
            contents[entry.key] = content

        manifest = Manifest(
            project=PROJECT_NAME,
            schema_version=MANIFEST_SCHEMA_VERSION,
            version=version,
            source_revision=self._source_revision(),
            files=tuple(sorted(entries, key=lambda item: item.key)),
        )
        return manifest, contents

    def _precompile_runtime_bytecode(self, created_directories: list[Path]) -> None:
        """Compile managed runtime modules before the read-only service starts."""
        package_directory = self.paths.application_root / "scheduled_brightness"
        cache_directory = package_directory / "__pycache__"
        _safe_directory(
            cache_directory,
            uid=self.uid,
            create=True,
            final_mode=DIRECTORY_MODE,
            created=created_directories,
        )

        runtime_sources: list[tuple[str, Path, bytes, Path, tuple[bytes, int] | None]] = []
        for filename in RUNTIME_SOURCE_FILES:
            source = package_directory / filename
            source_data = _read_regular_file(source, uid=self.uid)
            if source_data is None:
                raise DeploymentError(f"runtime source file is missing: {source}")
            cache_path = Path(importlib.util.cache_from_source(str(source), optimization=""))
            if cache_path.parent != cache_directory:
                raise DeploymentError("Python bytecode cache path escaped the application package")
            previous_cache = _read_regular_file(cache_path, uid=self.uid, maximum=FILE_MAX_BYTES)
            runtime_sources.append((filename, source, source_data[0], cache_path, previous_cache))

        previous_umask = os.umask(0o077)
        try:
            try:
                for filename, source, source_bytes, cache_path, _previous_cache in runtime_sources:
                    try:
                        py_compile.compile(
                            str(source),
                            doraise=True,
                            optimize=0,
                            invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP,
                        )
                    except (OSError, py_compile.PyCompileError) as exc:
                        raise DeploymentError(f"could not precompile runtime module: {filename}") from exc
                    compiled = _read_regular_file(cache_path, uid=self.uid, maximum=FILE_MAX_BYTES)
                    source_after = _read_regular_file(source, uid=self.uid)
                    source_info = source.stat()
                    if (
                        compiled is None
                        or compiled[1] & 0o022
                        or source_after is None
                        or source_after[0] != source_bytes
                    ):
                        raise DeploymentError(
                            f"compiled runtime module is missing, unsafe, or stale: {cache_path}"
                        )
                    if (
                        compiled[0][:4] != importlib.util.MAGIC_NUMBER
                        or int.from_bytes(compiled[0][4:8], "little") != 0
                        or int.from_bytes(compiled[0][8:12], "little")
                        != int(source_info.st_mtime) & 0xFFFFFFFF
                        or int.from_bytes(compiled[0][12:16], "little")
                        != source_info.st_size & 0xFFFFFFFF
                    ):
                        raise DeploymentError(
                            f"compiled runtime module failed bytecode validation: {cache_path}"
                        )

                _safe_directory(
                    cache_directory,
                    uid=self.uid,
                    create=False,
                    final_mode=DIRECTORY_MODE,
                )
            except BaseException as exc:
                rollback_errors: list[str] = []
                for _filename, _source, _source_bytes, cache_path, previous_cache in runtime_sources:
                    try:
                        current_cache = _read_regular_file(
                            cache_path,
                            uid=self.uid,
                            maximum=FILE_MAX_BYTES,
                        )
                        if previous_cache is None:
                            if current_cache is not None:
                                os.unlink(cache_path)
                        elif current_cache != previous_cache:
                            _atomic_write(cache_path, previous_cache[0], previous_cache[1])
                    except (DeploymentError, OSError) as rollback_error:
                        rollback_errors.append(f"{cache_path}: {rollback_error}")
                if rollback_errors:
                    raise DeploymentError(
                        "runtime bytecode compilation failed and cache rollback was incomplete: "
                        + "; ".join(rollback_errors)
                    ) from exc
                raise
        finally:
            os.umask(previous_umask)

    def _remove_runtime_bytecode_cache(self) -> None:
        """Remove only known installer-generated bytecode, preserving unknown cache data."""
        package_directory = self.paths.application_root / "scheduled_brightness"
        cache_directory = package_directory / "__pycache__"
        try:
            if not _safe_directory(
                cache_directory,
                uid=self.uid,
                create=False,
                final_mode=DIRECTORY_MODE,
            ):
                return
        except DeploymentError:
            return

        for filename in RUNTIME_SOURCE_FILES:
            source = package_directory / filename
            cache_path = Path(importlib.util.cache_from_source(str(source), optimization=""))
            if cache_path.parent != cache_directory:
                continue
            try:
                info = os.lstat(cache_path)
            except (FileNotFoundError, OSError):
                continue
            if stat.S_ISREG(info.st_mode) and info.st_uid == self.uid:
                try:
                    os.unlink(cache_path)
                except OSError:
                    pass

        try:
            os.rmdir(cache_directory)
        except OSError:
            pass

    def _validate_unit_origins(
        self,
        states: Mapping[str, UnitStatus],
        *,
        require_present: bool = False,
    ) -> None:
        for unit, status in states.items():
            if status.fragment_path is None:
                if require_present:
                    raise DeploymentError(f"{unit} was not resolved from the installed user-unit directory")
                continue
            expected = os.path.abspath(self.paths.unit_directory / unit)
            actual = os.path.abspath(status.fragment_path)
            if actual != expected:
                raise DeploymentError(
                    f"{unit} is loaded from an unmanaged unit path: {status.fragment_path}"
                )

    def _target(self, entry: FileEntry) -> Path:
        if entry.area == "application" and entry.path in APPLICATION_PATHS:
            return self.paths.application_root / Path(*PurePosixPath(entry.path).parts)
        if entry.area == "unit" and entry.path in UNIT_PATHS:
            return self.paths.unit_directory / entry.path
        if entry.area == "command" and entry.path in COMMAND_PATHS:
            return self.paths.bin_directory / entry.path
        raise DeploymentError("manifest entry does not map to an approved installation path")

    def _load_manifest(self) -> tuple[Manifest, bytes] | None:
        if not _safe_directory(
            self.paths.manifest_directory,
            uid=self.uid,
            create=False,
            final_mode=PRIVATE_DIRECTORY_MODE,
        ):
            return None
        value = _read_regular_file(
            self.paths.manifest_file,
            uid=self.uid,
            expected_mode=MANIFEST_MODE,
            maximum=MANIFEST_MAX_BYTES,
        )
        if value is None:
            return None
        content, _ = value
        return Manifest.from_bytes(content), content

    def _inspect_managed_file(
        self,
        path: Path,
        *,
        expected_digest: str | None = None,
        expected_mode: int | None = None,
    ) -> tuple[bytes, int] | None:
        value = _read_regular_file(
            path,
            uid=self.uid,
            expected_mode=expected_mode,
        )
        if value is not None and expected_digest is not None:
            if _digest(value[0]) != expected_digest:
                raise DeploymentError(f"managed file was modified outside the installer: {path}")
        return value

    def _install_plan(
        self,
        desired: Manifest,
        contents: dict[tuple[str, str], bytes],
        previous: Manifest | None,
    ) -> tuple[list[tuple[str, FileEntry, bytes | None]], bool]:
        previous_by_key = {} if previous is None else {
            entry.key: entry for entry in previous.files
        }
        desired_by_key = {entry.key: entry for entry in desired.files}
        plan: list[tuple[str, FileEntry, bytes | None]] = []
        unit_changed = False

        for entry in desired.files:
            target = self._target(entry)
            old_entry = previous_by_key.get(entry.key)
            current = self._inspect_managed_file(
                target,
                expected_digest=None if old_entry is None else old_entry.sha256,
                expected_mode=None if old_entry is None else old_entry.mode,
            )
            if current is not None and old_entry is None:
                raise DeploymentError(f"unmanaged destination already exists: {target}")
            if current is None:
                action = "create"
            elif _digest(current[0]) != entry.sha256 or current[1] != entry.mode:
                action = "replace"
            else:
                continue
            plan.append((action, entry, contents[entry.key]))
            unit_changed = unit_changed or entry.area == "unit"

        for entry in (() if previous is None else previous.files):
            if entry.key in desired_by_key:
                continue
            target = self._target(entry)
            current = self._inspect_managed_file(
                target,
                expected_digest=entry.sha256,
                expected_mode=entry.mode,
            )
            if current is not None:
                plan.append(("remove", entry, None))
                unit_changed = unit_changed or entry.area == "unit"
        return plan, unit_changed

    def _snapshot(
        self,
        path: Path,
        applied: bytes | None,
        mode: int | None,
        *,
        expected_previous_digest: str | None = None,
        expected_previous_mode: int | None = None,
        expect_absent: bool = False,
    ) -> _FileSnapshot:
        previous = self._inspect_managed_file(
            path,
            expected_digest=expected_previous_digest,
            expected_mode=expected_previous_mode,
        )
        if expect_absent and previous is not None:
            raise DeploymentError(f"unmanaged file appeared during deployment: {path}")
        return _FileSnapshot(
            path=path,
            previous=None if previous is None else previous[0],
            previous_mode=None if previous is None else previous[1],
            applied_digest=None if applied is None else _digest(applied),
            applied_mode=mode,
        )

    def _rollback(self, changes: list[_FileSnapshot]) -> list[str]:
        errors: list[str] = []
        for change in reversed(changes):
            try:
                current = self._inspect_managed_file(change.path)
                if change.applied_digest is None:
                    if current is None:
                        if change.previous is not None:
                            _atomic_write(change.path, change.previous, change.previous_mode or FILE_MODE)
                    elif (
                        change.previous is not None
                        and _digest(current[0]) == _digest(change.previous)
                        and current[1] == change.previous_mode
                    ):
                        continue
                    else:
                        raise DeploymentError(f"file changed during rollback: {change.path}")
                elif current is None:
                    if change.previous is not None:
                        _atomic_write(change.path, change.previous, change.previous_mode or FILE_MODE)
                elif (
                    _digest(current[0]) == change.applied_digest
                    and current[1] == change.applied_mode
                ):
                    if change.previous is None:
                        _atomic_unlink(change.path)
                    else:
                        _atomic_write(change.path, change.previous, change.previous_mode or FILE_MODE)
                elif (
                    change.previous is not None
                    and _digest(current[0]) == _digest(change.previous)
                    and current[1] == change.previous_mode
                ):
                    continue
                else:
                    raise DeploymentError(f"file changed during rollback: {change.path}")
            except (DeploymentError, OSError) as exc:
                errors.append(str(exc))
        return errors

    @staticmethod
    def _cleanup_created_directories(created: list[Path]) -> None:
        for path in reversed(created):
            try:
                os.rmdir(path)
            except (FileNotFoundError, OSError):
                pass

    def verify_installed(self) -> Manifest:
        """Verify every file recorded by the installation manifest without writing."""
        created: list[Path] = []
        if not self._ensure_layout(create=False, created=created):
            raise DeploymentError("one or more managed installation directories are missing")
        with self._operation_lock(create=False, created=created):
            loaded = self._load_manifest()
            if loaded is None:
                raise DeploymentError("installation manifest is missing")
            manifest, _ = loaded
            expected_keys = {
                *(("application", path) for path in APPLICATION_PATHS),
                *(("unit", path) for path in UNIT_PATHS),
                *(("command", path) for path in COMMAND_PATHS),
            }
            if {entry.key for entry in manifest.files} != expected_keys:
                raise DeploymentError(
                    "installation manifest does not contain the complete managed file set"
                )
            for entry in manifest.files:
                target = self._target(entry)
                current = self._inspect_managed_file(
                    target,
                    expected_digest=entry.sha256,
                    expected_mode=entry.mode,
                )
                if current is None:
                    raise DeploymentError(f"managed installation file is missing: {target}")
            return manifest

    def install(self, *, dry_run: bool = False) -> tuple[str, ...]:
        if type(dry_run) is not bool:
            raise ValueError("dry_run must be a boolean")
        created: list[Path] = []
        changes: list[_FileSnapshot] = []
        unit_changed = False
        succeeded = False
        try:
            self._ensure_layout(create=not dry_run, created=created)
            with self._operation_lock(create=not dry_run, created=created):
                states = self.systemd.assert_inactive()
                self._validate_unit_origins(states)
                desired, contents = self._build_manifest()
                loaded = self._load_manifest()
                previous = None if loaded is None else loaded[0]
                old_manifest_bytes = None if loaded is None else loaded[1]
                plan, unit_changed = self._install_plan(desired, contents, previous)
                new_manifest_bytes = desired.to_bytes()
                manifest_changed = old_manifest_bytes != new_manifest_bytes

                directory_actions = tuple(
                    f"create directory {path}"
                    for path in (self._missing_directories() if dry_run else created)
                )
                actions = directory_actions + tuple(
                    f"{action} {entry.area}:{entry.path}"
                    for action, entry, _ in plan
                )
                if manifest_changed:
                    actions += ("write manifest",)
                if not actions:
                    actions = ("already up to date",)

                if dry_run:
                    source_units = tuple(
                        self.source_root / "systemd" / "user" / name
                        for name in UNIT_FILES
                    )
                    self.systemd.verify(source_units)
                    succeeded = True
                    return actions

                previous_by_key = {} if previous is None else {
                    entry.key: entry for entry in previous.files
                }
                for action, entry, content in plan:
                    target = self._target(entry)
                    old_entry = entry if action == "remove" else previous_by_key.get(entry.key)
                    snapshot = self._snapshot(
                        target,
                        None if action == "remove" else content,
                        None if action == "remove" else entry.mode,
                        expected_previous_digest=None if old_entry is None else old_entry.sha256,
                        expected_previous_mode=None if old_entry is None else old_entry.mode,
                        expect_absent=old_entry is None,
                    )
                    changes.append(snapshot)
                    if action == "remove":
                        _atomic_unlink(target)
                    else:
                        assert content is not None
                        _atomic_write(target, content, entry.mode)

                if manifest_changed:
                    manifest_snapshot = self._snapshot(
                        self.paths.manifest_file,
                        new_manifest_bytes,
                        MANIFEST_MODE,
                        expected_previous_digest=None if old_manifest_bytes is None else _digest(old_manifest_bytes),
                        expected_previous_mode=None if old_manifest_bytes is None else MANIFEST_MODE,
                        expect_absent=old_manifest_bytes is None,
                    )
                    changes.append(manifest_snapshot)
                    _atomic_write(
                        self.paths.manifest_file,
                        new_manifest_bytes,
                        MANIFEST_MODE,
                    )

                installed_units = tuple(
                    self.paths.unit_directory / name for name in UNIT_FILES
                )
                self.systemd.verify(installed_units)
                if unit_changed:
                    self.systemd.daemon_reload()

                states = self.systemd.inspect()
                self.systemd.validate_states(states)
                if any(status.is_active or status.is_enabled for status in states.values()):
                    raise _ConcurrentActivationError(
                        "systemd reports an active or enabled unit after installation; "
                        "files were left in place and no unit was started or enabled "
                        "by the installer"
                    )
                self.systemd.assert_inactive_states(states)
                self._validate_unit_origins(states, require_present=True)
                self._precompile_runtime_bytecode(created)

                succeeded = True
                return actions
        except _ConcurrentActivationError:
            raise
        except Exception as exc:
            if changes:
                rollback_errors = self._rollback(changes)
                if unit_changed:
                    try:
                        self.systemd.daemon_reload()
                    except DeploymentError as reload_error:
                        rollback_errors.append(str(reload_error))
                if rollback_errors:
                    raise DeploymentError(
                        f"{exc}; rollback was incomplete: {'; '.join(rollback_errors)}"
                    ) from exc
            raise
        finally:
            if not succeeded:
                self._cleanup_created_directories(created)

    def uninstall(
        self,
        *,
        dry_run: bool = False,
        deactivate: bool = False,
    ) -> tuple[str, ...]:
        if type(dry_run) is not bool or type(deactivate) is not bool:
            raise ValueError("dry_run and deactivate must be booleans")
        created: list[Path] = []
        try:
            self._ensure_layout(create=False, created=created)
            with self._operation_lock(create=False, created=created):
                loaded = self._load_manifest()
                if loaded is None:
                    return ("not installed by this installer",)
                manifest, _ = loaded

                plan: list[tuple[FileEntry, Path]] = []
                unit_files_managed = any(entry.area == "unit" for entry in manifest.files)
                for entry in manifest.files:
                    target = self._target(entry)
                    current = self._inspect_managed_file(
                        target,
                        expected_digest=entry.sha256,
                        expected_mode=entry.mode,
                    )
                    if current is not None:
                        plan.append((entry, target))

                states = self.systemd.inspect()
                self.systemd.validate_states(states)
                self._validate_unit_origins(states)
                active_or_enabled = any(
                    status.is_active or status.is_enabled
                    for status in states.values()
                )
                if active_or_enabled and not deactivate and not dry_run:
                    self.systemd.assert_inactive()
                if active_or_enabled and not deactivate and dry_run:
                    raise DeploymentError(
                        "uninstallation preview blocked: a scheduled-brightness unit is "
                        "active or enabled; use --deactivate only when removal is intended"
                    )

                if not active_or_enabled:
                    self.systemd.assert_inactive()

                actions = tuple(
                    f"remove {entry.area}:{entry.path}" for entry, _ in plan
                )
                if active_or_enabled and deactivate:
                    actions = ("stop/disable active or enabled scheduled-brightness units",) + actions
                actions += ("remove installation manifest",)
                if dry_run:
                    return actions

                if deactivate:
                    self.systemd.deactivate()
                else:
                    self.systemd.assert_inactive()

                changes: list[_FileSnapshot] = []
                try:
                    for entry, target in plan:
                        snapshot = self._snapshot(
                            target,
                            None,
                            None,
                            expected_previous_digest=entry.sha256,
                            expected_previous_mode=entry.mode,
                        )
                        changes.append(snapshot)
                        _atomic_unlink(target)

                    manifest_snapshot = self._snapshot(
                        self.paths.manifest_file,
                        None,
                        None,
                        expected_previous_digest=_digest(loaded[1]),
                        expected_previous_mode=MANIFEST_MODE,
                    )
                    changes.append(manifest_snapshot)
                    _atomic_unlink(self.paths.manifest_file)

                    if unit_files_managed:
                        self.systemd.daemon_reload()
                        states = self.systemd.assert_inactive()
                        self._validate_unit_origins(states)
                except Exception as exc:
                    rollback_errors = self._rollback(changes)
                    if unit_files_managed:
                        try:
                            self.systemd.daemon_reload()
                        except DeploymentError as reload_error:
                            rollback_errors.append(str(reload_error))
                    if rollback_errors:
                        raise DeploymentError(
                            f"{exc}; rollback was incomplete: {'; '.join(rollback_errors)}"
                        ) from exc
                    raise

                self._remove_runtime_bytecode_cache()
                for directory in (
                    self.paths.application_root / "scheduled_brightness",
                    self.paths.application_root,
                ):
                    try:
                        os.rmdir(directory)
                    except (FileNotFoundError, OSError):
                        pass
                return actions
        finally:
            self._cleanup_created_directories(created)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Install or remove Scheduled Brightness for the current user."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    install_parser = subparsers.add_parser("install", help="install files without enabling the timer")
    install_parser.add_argument("--dry-run", action="store_true", help="show changes without writing files")
    uninstall_parser = subparsers.add_parser("uninstall", help="remove files owned by the installation manifest")
    uninstall_parser.add_argument("--dry-run", action="store_true", help="show changes without writing files")
    uninstall_parser.add_argument(
        "--deactivate",
        action="store_true",
        help="explicitly stop/disable scheduled-brightness units before removal",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        paths = InstallPaths.from_environment()
        manager = DeploymentManager(
            paths,
            Path(__file__).resolve().parent.parent,
        )
        if args.command == "install":
            actions = manager.install(dry_run=args.dry_run)
        else:
            actions = manager.uninstall(
                dry_run=args.dry_run,
                deactivate=args.deactivate,
            )
        for action in actions:
            print(action)
        return 0
    except (DeploymentError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
