"""Secure, atomic runtime state for the one-shot controller."""

from __future__ import annotations

from collections.abc import Iterator
from collections import namedtuple
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import json
import math
import os
import stat

from ._records import ValidatedRecord
from .config import DisplaySelector


STATE_VERSION = 1
STATE_DIRECTORY_NAME = "scheduled-brightness"
STATE_FILE_MODE = 0o600
STATE_DIRECTORY_MODE = 0o700
MAX_STATE_BYTES = 16 * 1024


class StateError(RuntimeError):
    """Runtime state is missing required security or integrity properties."""


_RuntimeState = namedtuple(
    "_RuntimeState",
    ("selector", "maximum", "last_requested", "override_value", "override_until", "pending_previous", "pending_target"),
    module=__name__,
)


class RuntimeState(ValidatedRecord, _RuntimeState):
    """State for one stable display selector; never stores a D-Bus object path."""

    __slots__ = ()
    __match_args__ = _RuntimeState._fields
    __annotations__ = {
        "selector": DisplaySelector,
        "maximum": int,
        "last_requested": int | None,
        "override_value": int | None,
        "override_until": float | None,
        "pending_previous": int | None,
        "pending_target": int | None,
    }

    def __new__(
        cls,
        selector: DisplaySelector,
        maximum: int,
        last_requested: int | None = None,
        override_value: int | None = None,
        override_until: float | None = None,
        pending_previous: int | None = None,
        pending_target: int | None = None,
    ) -> RuntimeState:
        if not isinstance(selector, DisplaySelector):
            raise StateError("runtime state display selector is invalid")
        if type(maximum) is not int or maximum <= 0:
            raise StateError("runtime state maximum must be a positive integer")
        if last_requested is not None and (
            type(last_requested) is not int or not 1 <= last_requested <= maximum
        ):
            raise StateError("last requested brightness is outside the native range")
        if (override_value is None) != (override_until is None):
            raise StateError("manual override value and expiry must be stored together")
        if override_value is not None:
            if type(override_value) is not int or not 0 <= override_value <= maximum:
                raise StateError("manual override brightness is outside the native range")
            try:
                expiry = float(override_until)
            except (OverflowError, TypeError, ValueError) as exc:
                raise StateError("manual override expiry must be a finite timestamp") from exc
            if (
                isinstance(override_until, bool)
                or not isinstance(override_until, (int, float))
                or not math.isfinite(expiry)
                or expiry < 0
            ):
                raise StateError("manual override expiry must be a finite timestamp")
        if (pending_previous is None) != (pending_target is None):
            raise StateError("pending write previous value and target must be stored together")
        if pending_previous is not None:
            if (
                type(pending_previous) is not int
                or not 0 <= pending_previous <= maximum
                or type(pending_target) is not int
                or not 1 <= pending_target <= maximum
                or pending_previous == pending_target
            ):
                raise StateError("pending write values are invalid")
            if override_value is not None:
                raise StateError("pending write and manual override cannot coexist")
        return super().__new__(
            cls, selector, maximum, last_requested, override_value, override_until,
            pending_previous, pending_target,
        )

    def _replace(self, **changes):
        if any(name not in self._fields for name in changes):
            unknown = sorted(name for name in changes if name not in self._fields)
            raise ValueError(f"Got unexpected field names: {unknown!r}")
        return type(self)(*(changes.get(name, getattr(self, name)) for name in self._fields))

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and tuple.__eq__(self, other)

    __hash__ = tuple.__hash__

    def to_mapping(self) -> dict[str, object]:
        override = None
        if self.override_value is not None:
            override = {
                "value": self.override_value,
                "until": self.override_until,
            }
        pending = None
        if self.pending_previous is not None:
            pending = {
                "previous": self.pending_previous,
                "target": self.pending_target,
            }
        return {
            "version": STATE_VERSION,
            "display": {
                "label": self.selector.label,
                "is_internal": self.selector.is_internal,
            },
            "maximum": self.maximum,
            "last_requested": self.last_requested,
            "override": override,
            "pending": pending,
        }

    @classmethod
    def from_mapping(cls, raw: object) -> RuntimeState:
        if type(raw) is not dict or set(raw) != {
            "version", "display", "maximum", "last_requested", "override", "pending"
        }:
            raise StateError("runtime state has an unexpected schema")
        if type(raw["version"]) is not int or raw["version"] != STATE_VERSION:
            raise StateError("runtime state version is unsupported")

        display = raw["display"]
        if type(display) is not dict or set(display) != {"label", "is_internal"}:
            raise StateError("runtime state display identity is invalid")
        try:
            selector = DisplaySelector(
                label=display["label"],
                is_internal=display["is_internal"],
            )
        except (TypeError, ValueError) as exc:
            raise StateError("runtime state display identity is invalid") from exc

        override = raw["override"]
        if override is None:
            override_value = None
            override_until = None
        else:
            if type(override) is not dict or set(override) != {"value", "until"}:
                raise StateError("runtime state override is invalid")
            override_value = override["value"]
            override_until = override["until"]

        pending = raw["pending"]
        if pending is None:
            pending_previous = None
            pending_target = None
        else:
            if type(pending) is not dict or set(pending) != {"previous", "target"}:
                raise StateError("runtime state pending write is invalid")
            pending_previous = pending["previous"]
            pending_target = pending["target"]

        try:
            return cls(
                selector=selector,
                maximum=raw["maximum"],
                last_requested=raw["last_requested"],
                override_value=override_value,
                override_until=override_until,
                pending_previous=pending_previous,
                pending_target=pending_target,
            )
        except (TypeError, ValueError) as exc:
            raise StateError("runtime state contains invalid values") from exc


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise StateError("runtime state contains duplicate JSON keys")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise StateError(f"runtime state contains invalid JSON constant {value}")


class StateStore:
    """Per-user runtime state with a process-wide non-blocking lock."""

    def __init__(self, runtime_directory: str | os.PathLike[str]) -> None:
        self.runtime_directory = os.fspath(runtime_directory)
        if not isinstance(self.runtime_directory, str) or not os.path.isabs(self.runtime_directory):
            raise StateError("XDG_RUNTIME_DIR must be an absolute path")
        self.directory = os.path.join(self.runtime_directory, STATE_DIRECTORY_NAME)
        self.lock_path = os.path.join(self.directory, "controller.lock")

    @classmethod
    def from_environment(cls, environ: dict[str, str] | None = None) -> StateStore:
        source = os.environ if environ is None else environ
        runtime_directory = source.get("XDG_RUNTIME_DIR")
        if not runtime_directory:
            raise StateError("XDG_RUNTIME_DIR is not set")
        return cls(runtime_directory)

    def _ensure_directory(self) -> None:
        uid = os.getuid()
        try:
            root_info = os.lstat(self.runtime_directory)
        except OSError as exc:
            raise StateError("XDG_RUNTIME_DIR is unavailable") from exc
        if (
            not stat.S_ISDIR(root_info.st_mode)
            or root_info.st_uid != uid
            or stat.S_IMODE(root_info.st_mode) != STATE_DIRECTORY_MODE
        ):
            raise StateError("XDG_RUNTIME_DIR must be a user-owned directory with mode 0700")

        try:
            try:
                os.mkdir(self.directory, STATE_DIRECTORY_MODE)
            except FileExistsError:
                pass
            directory_info = os.lstat(self.directory)
            if not stat.S_ISDIR(directory_info.st_mode) or directory_info.st_uid != uid:
                raise StateError("runtime state path is not a user-owned directory")
            if stat.S_IMODE(directory_info.st_mode) != STATE_DIRECTORY_MODE:
                os.chmod(self.directory, STATE_DIRECTORY_MODE, follow_symlinks=False)
                directory_info = os.lstat(self.directory)
            if (
                not stat.S_ISDIR(directory_info.st_mode)
                or directory_info.st_uid != uid
                or stat.S_IMODE(directory_info.st_mode) != STATE_DIRECTORY_MODE
            ):
                raise StateError("runtime state directory must have mode 0700")
        except StateError:
            raise
        except OSError as exc:
            raise StateError("could not create or secure runtime state directory") from exc

    @contextmanager
    def locked(self) -> Iterator[bool]:
        """Yield False on lock contention; otherwise hold the exclusive lock."""
        self._ensure_directory()
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(self.lock_path, flags, STATE_FILE_MODE)
        except OSError as exc:
            raise StateError("could not open runtime lock file safely") from exc

        acquired = False
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != STATE_FILE_MODE
            ):
                raise StateError("runtime lock file must be user-owned, regular and mode 0600")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EAGAIN):
                    yield False
                    return
                raise StateError("could not acquire runtime lock") from exc
            yield True
        finally:
            if acquired:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    @staticmethod
    def _state_filename(selector: DisplaySelector) -> str:
        identity = f"{selector.label}\0{int(selector.is_internal)}".encode("utf-8")
        digest = hashlib.sha256(identity).hexdigest()
        return f"state-{digest}.json"

    def load(self, selector: DisplaySelector, maximum: int) -> RuntimeState | None:
        self._ensure_directory()
        return self._load_locked(selector, maximum)

    def _load_locked(self, selector: DisplaySelector, maximum: int) -> RuntimeState | None:
        """Load state after the caller has acquired the lock and validated paths."""
        path = os.path.join(self.directory, self._state_filename(selector))
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StateError("could not open runtime state file safely") from exc

        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != STATE_FILE_MODE
                or info.st_size > MAX_STATE_BYTES
            ):
                raise StateError("runtime state file has unsafe ownership, mode or size")
            with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
                descriptor = -1
                content = stream.read(MAX_STATE_BYTES + 1)
            if len(content.encode("utf-8")) > MAX_STATE_BYTES:
                raise StateError("runtime state file is too large")
            try:
                raw = json.loads(
                    content,
                    object_pairs_hook=_unique_object,
                    parse_constant=_reject_constant,
                )
            except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
                raise StateError("runtime state file is not valid JSON") from exc
            state = RuntimeState.from_mapping(raw)
        except StateError:
            raise
        except (OSError, UnicodeError, ValueError) as exc:
            raise StateError("could not read runtime state file") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)

        if state.selector != selector:
            raise StateError("runtime state display identity does not match its filename")
        if state.maximum != maximum:
            raise StateError("display maximum changed since runtime state was recorded")
        return state

    def _create_temporary_file(self, path: str) -> tuple[int, str]:
        """Create a private same-directory temporary file without tempfile imports."""
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        for _ in range(8):
            name = f".{os.path.basename(path)}.{os.urandom(16).hex()}.tmp"
            temporary_path = os.path.join(self.directory, name)
            try:
                descriptor = os.open(temporary_path, flags, STATE_FILE_MODE)
            except FileExistsError:
                continue
            return descriptor, str(temporary_path)
        raise StateError("could not allocate a unique temporary runtime state file")

    def save(self, state: RuntimeState) -> None:
        self._ensure_directory()
        self._save_locked(state)

    def _save_locked(self, state: RuntimeState) -> None:
        """Save state after the caller has acquired the lock and validated paths."""
        path = os.path.join(self.directory, self._state_filename(state.selector))
        payload = json.dumps(
            state.to_mapping(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ) + "\n"
        descriptor = -1
        temporary_path: str | None = None
        try:
            descriptor, temporary_path = self._create_temporary_file(path)
            os.fchmod(descriptor, STATE_FILE_MODE)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                descriptor = -1
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, path)
            temporary_path = None
            directory_flags = (
                os.O_RDONLY
                | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_CLOEXEC", 0)
            )
            directory_fd = os.open(self.directory, directory_flags)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except (OSError, TypeError, ValueError) as exc:
            raise StateError("could not atomically persist runtime state") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            if temporary_path is not None:
                try:
                    os.unlink(temporary_path)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
