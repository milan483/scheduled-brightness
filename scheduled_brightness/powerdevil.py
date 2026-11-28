"""PowerDevil D-Bus access for KDE display brightness.

This module is deliberately one-shot and has no import-time D-Bus activity.
All writes are explicit method calls; callers own scheduling and policy.
"""

from __future__ import annotations

import json
import math
import os
import select
import signal
import time
from collections import namedtuple
from collections.abc import Callable

from ._records import ValidatedRecord


_POSIX_SPAWN_CLOSEFROM = getattr(os, "POSIX_SPAWN_CLOSEFROM", None)

SERVICE_NAME = "org.kde.Solid.PowerManagement"
MANAGER_PATH = "/org/kde/ScreenBrightness"
MANAGER_INTERFACE = "org.kde.ScreenBrightness"
DISPLAY_ROOT = "/org/kde/ScreenBrightness"
DISPLAY_INTERFACE = "org.kde.ScreenBrightness.Display"
PROPERTIES_INTERFACE = "org.freedesktop.DBus.Properties"

SUPPRESS_INDICATOR = 1
SOURCE_CONTEXT = "scheduled-brightness"
DEFAULT_TIMEOUT_SECONDS = 3.0

def _valid_display_name(value: object) -> bool:
    return isinstance(value, str) and bool(value) and all(
        "A" <= character <= "Z"
        or "a" <= character <= "z"
        or "0" <= character <= "9"
        or character == "_"
        for character in value
    )


class PowerDevilError(RuntimeError):
    """Base class for PowerDevil backend failures."""


class BackendUnavailable(PowerDevilError):
    """The busctl executable, user bus, or PowerDevil service is unavailable."""


class DisplayUnavailable(PowerDevilError):
    """A discovered display object is no longer available."""


class DBusCallError(PowerDevilError):
    """PowerDevil rejected a D-Bus request."""


class ProtocolError(PowerDevilError):
    """PowerDevil returned data that does not match its documented interface."""


class BackendTimeout(PowerDevilError):
    """A PowerDevil D-Bus operation exceeded its configured timeout."""


class BrightnessChanged(PowerDevilError):
    """Brightness changed after the controller's observation."""

    def __init__(self, current: BrightnessState) -> None:
        self.current = current
        super().__init__("display brightness changed before the setter request")


_DisplayInfo = namedtuple("_DisplayInfo", ("dbus_name", "label", "is_internal"), module=__name__)


class DisplayInfo(ValidatedRecord, _DisplayInfo):
    """Process-local identity and descriptive metadata for a PowerDevil display."""

    __slots__ = ()
    __match_args__ = _DisplayInfo._fields
    __annotations__ = {"dbus_name": str, "label": str, "is_internal": bool}

    def __new__(cls, dbus_name: str, label: str, is_internal: bool) -> DisplayInfo:
        if not _valid_display_name(dbus_name):
            raise ValueError("display D-Bus name must be one valid object-path component")
        if not isinstance(label, str):
            raise ValueError("display label must be a string")
        if type(is_internal) is not bool:
            raise ValueError("display internal flag must be a boolean")
        return super().__new__(cls, dbus_name, label, is_internal)

    @property
    def object_path(self) -> str:
        """Return the child object path derived from the current D-Bus display name."""
        return f"{DISPLAY_ROOT}/{self.dbus_name}"

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and tuple.__eq__(self, other)

    __hash__ = tuple.__hash__


_BrightnessState = namedtuple("_BrightnessState", ("value", "maximum"), module=__name__)


class BrightnessState(ValidatedRecord, _BrightnessState):
    """PowerDevil's logical brightness value and its display-specific maximum."""

    __slots__ = ()
    __match_args__ = _BrightnessState._fields
    __annotations__ = {"value": int, "maximum": int}

    def __new__(cls, value: int, maximum: int) -> BrightnessState:
        if type(value) is not int or type(maximum) is not int:
            raise ValueError("brightness values must be integers")
        if maximum <= 0:
            raise ValueError("maximum brightness must be positive")
        if not 0 <= value <= maximum:
            raise ValueError("brightness must be within the display's native range")
        return super().__new__(cls, value, maximum)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and tuple.__eq__(self, other)

    __hash__ = tuple.__hash__


_DisplaySnapshot = namedtuple("_DisplaySnapshot", ("display", "brightness"), module=__name__)


class DisplaySnapshot(ValidatedRecord, _DisplaySnapshot):
    """Display identity and brightness from one PowerDevil property snapshot."""

    __slots__ = ()
    __match_args__ = _DisplaySnapshot._fields
    __annotations__ = {"display": DisplayInfo, "brightness": BrightnessState}

    def __new__(cls, display: DisplayInfo, brightness: BrightnessState) -> DisplaySnapshot:
        if not isinstance(display, DisplayInfo):
            raise ValueError("snapshot display must be a DisplayInfo instance")
        if not isinstance(brightness, BrightnessState):
            raise ValueError("snapshot brightness must be a BrightnessState instance")
        return super().__new__(cls, display, brightness)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and tuple.__eq__(self, other)

    __hash__ = tuple.__hash__


class CommandTimeout(TimeoutError):
    """A spawned command exceeded its bounded execution time."""


_CommandResult = namedtuple(
    "_CommandResult", ("args", "returncode", "stdout", "stderr"), module=__name__
)


class CommandResult(_CommandResult):
    __slots__ = ()


CommandRunner = Callable[..., CommandResult]


def _run_process(
    command: list[str],
    *,
    capture_output: bool,
    text: bool,
    timeout: float,
    check: bool,
) -> CommandResult:
    """Run one argv vector without a shell, with bounded text capture and timeout."""
    if capture_output is not True or text is not True or check is not False:
        raise ValueError("PowerDevil commands require captured text output without check mode")

    if _POSIX_SPAWN_CLOSEFROM is None:
        # Python versions without a close-from spawn action use subprocess's
        # close_fds/restore_signals implementation rather than approximating it.
        import subprocess

        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=check,
            )
        except subprocess.TimeoutExpired as exc:
            raise CommandTimeout from exc
        return CommandResult(result.args, result.returncode, result.stdout, result.stderr)

    stdout_read, stdout_write = os.pipe2(os.O_CLOEXEC)
    try:
        stderr_read, stderr_write = os.pipe2(os.O_CLOEXEC)
    except BaseException:
        os.close(stdout_read)
        os.close(stdout_write)
        raise

    stdout_buffer = bytearray()
    stderr_buffer = bytearray()
    read_fds = {stdout_read: stdout_buffer, stderr_read: stderr_buffer}
    pid: int | None = None
    reaped = False
    status = 0
    try:
        os.set_blocking(stdout_read, False)
        os.set_blocking(stderr_read, False)
        actions = [
            (os.POSIX_SPAWN_DUP2, stdout_write, 1),
            (os.POSIX_SPAWN_DUP2, stderr_write, 2),
        ]
        actions.append((_POSIX_SPAWN_CLOSEFROM, 3))
        restored_signals = tuple(
            getattr(signal, name)
            for name in ("SIGPIPE", "SIGXFZ", "SIGXFSZ")
            if hasattr(signal, name)
        )
        pid = os.posix_spawnp(
            command[0],
            command,
            os.environ,
            file_actions=actions,
            setsigdef=restored_signals,
        )
    except BaseException:
        os.close(stdout_read)
        os.close(stderr_read)
        raise
    finally:
        os.close(stdout_write)
        os.close(stderr_write)

    poller = select.poll()
    poller.register(stdout_read, select.POLLIN | select.POLLHUP | select.POLLERR)
    poller.register(stderr_read, select.POLLIN | select.POLLHUP | select.POLLERR)
    deadline = time.monotonic() + timeout

    try:
        while read_fds:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CommandTimeout
            events = poller.poll(max(1, int(remaining * 1000)))
            if not events:
                continue
            for descriptor, _event in events:
                while True:
                    try:
                        chunk = os.read(descriptor, 65536)
                    except BlockingIOError:
                        break
                    except InterruptedError:
                        continue
                    if not chunk:
                        poller.unregister(descriptor)
                        os.close(descriptor)
                        read_fds.pop(descriptor)
                        break
                    read_fds[descriptor].extend(chunk)

        while True:
            try:
                waited, status = os.waitpid(pid, os.WNOHANG)
            except InterruptedError:
                continue
            if waited == pid:
                reaped = True
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CommandTimeout
            time.sleep(min(0.005, remaining))

        returncode = os.waitstatus_to_exitcode(status)
        return CommandResult(
            command,
            returncode,
            bytes(stdout_buffer).decode("utf-8"),
            bytes(stderr_buffer).decode("utf-8"),
        )
    except CommandTimeout:
        if pid is not None and not reaped:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            while True:
                try:
                    os.waitpid(pid, 0)
                    reaped = True
                    break
                except InterruptedError:
                    continue
        raise
    except BaseException:
        if pid is not None and not reaped:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            while True:
                try:
                    os.waitpid(pid, 0)
                    reaped = True
                    break
                except InterruptedError:
                    continue
        raise
    finally:
        for descriptor in tuple(read_fds):
            try:
                os.close(descriptor)
            except OSError:
                pass


def percent_to_native(percent: int, maximum: int) -> int:
    """Convert an integer percentage to a native value, rounding ties upward.

    The configuration layer has a minimum of 1 percent. PowerDevil's native
    API permits zero, but this project does not request zero brightness.
    """
    if type(percent) is not int or not 1 <= percent <= 100:
        raise ValueError("brightness percentage must be an integer from 1 to 100")
    if type(maximum) is not int or maximum <= 0:
        raise ValueError("maximum brightness must be a positive integer")

    rounded = (percent * maximum + 50) // 100
    return min(max(rounded, 1), maximum)


class PowerDevilBackend:
    """Small synchronous adapter around the session's PowerDevil D-Bus API."""

    def __init__(
        self,
        *,
        executable: str = "busctl",
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        runner: CommandRunner | None = None,
    ) -> None:
        if not isinstance(executable, str) or not executable.strip():
            raise ValueError("busctl executable must be a non-empty string")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
        ):
            raise ValueError("timeout must be a finite positive number")
        try:
            timeout = float(timeout_seconds)
        except (OverflowError, ValueError) as exc:
            raise ValueError("timeout must be a finite positive number") from exc
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")

        self._executable = executable
        self._timeout_seconds = timeout
        self._runner = runner if runner is not None else _run_process

    def _base_command(self) -> list[str]:
        return [
            self._executable,
            "--user",
            "--no-pager",
            "--auto-start=no",
            "--json=short",
        ]

    def _properties_command(self, object_path: str, interface: str) -> list[str]:
        return self._base_command() + [
            "call",
            SERVICE_NAME,
            object_path,
            PROPERTIES_INTERFACE,
            "GetAll",
            "s",
            interface,
        ]

    def _run_command(self, command: list[str], *, display_call: bool = False) -> str:
        try:
            result = self._runner(
                command,
                capture_output=True,
                text=True,
                timeout=self._timeout_seconds,
                check=False,
            )
        except FileNotFoundError as exc:
            raise BackendUnavailable("the busctl executable was not found") from exc
        except CommandTimeout as exc:
            raise BackendTimeout(
                f"PowerDevil D-Bus operation timed out after "
                f"{self._timeout_seconds:g} seconds"
            ) from exc
        except OSError as exc:
            raise BackendUnavailable("unable to execute busctl") from exc

        if result.returncode != 0:
            detail = (result.stderr or "").strip()
            if (
                "org.freedesktop.DBus.Error.ServiceUnknown" in detail
                or "org.freedesktop.DBus.Error.NameHasNoOwner" in detail
                or "org.freedesktop.DBus.Error.NoServer" in detail
                or "org.freedesktop.DBus.Error.Disconnected" in detail
                or "failed to connect to bus" in detail.lower()
                or "no medium found" in detail.lower()
            ):
                raise BackendUnavailable("the user session bus or PowerDevil service is unavailable")
            if display_call and "org.freedesktop.DBus.Error.UnknownObject" in detail:
                raise DisplayUnavailable(
                    "the PowerDevil display is no longer available"
                )
            if detail:
                detail = detail[:400]
                raise DBusCallError(f"PowerDevil D-Bus request failed: {detail}")
            raise DBusCallError(
                f"PowerDevil D-Bus request failed with exit status {result.returncode}"
            )

        return result.stdout

    @staticmethod
    def _parse_property_map(output: str) -> dict[str, object]:
        lines = output.splitlines()
        if len(lines) != 1 or not lines[0].strip():
            raise ProtocolError("unexpected number of values in busctl JSON output")

        try:
            record = json.loads(lines[0])
        except json.JSONDecodeError as exc:
            raise ProtocolError("busctl returned malformed JSON") from exc

        if (
            not isinstance(record, dict)
            or set(record) != {"type", "data"}
            or record["type"] != "a{sv}"
            or type(record["data"]) is not list
            or len(record["data"]) != 1
            or type(record["data"][0]) is not dict
        ):
            raise ProtocolError("busctl returned an unexpected D-Bus property map")

        return record["data"][0]

    @staticmethod
    def _parse_property(
        properties: dict[str, object],
        name: str,
        expected_type: str,
    ) -> object:
        record = properties.get(name)
        if (
            not isinstance(record, dict)
            or set(record) != {"type", "data"}
            or record["type"] != expected_type
        ):
            raise ProtocolError(
                f"PowerDevil property {name} has an unexpected D-Bus type"
            )

        value = record["data"]
        if expected_type == "as":
            valid = type(value) is list and all(type(item) is str for item in value)
        elif expected_type == "s":
            valid = type(value) is str
        elif expected_type == "b":
            valid = type(value) is bool
        elif expected_type == "i":
            valid = type(value) is int
        else:
            raise ValueError(f"unsupported expected D-Bus type: {expected_type}")

        if not valid:
            raise ProtocolError(f"PowerDevil property {name} has an invalid JSON value")
        return value

    @staticmethod
    def _validate_display(display: DisplayInfo) -> None:
        if not isinstance(display, DisplayInfo):
            raise TypeError("display must be a DisplayInfo instance")

    def _discover_display_names(self) -> tuple[str, ...]:
        output = self._run_command(
            self._properties_command(MANAGER_PATH, MANAGER_INTERFACE)
        )
        properties = self._parse_property_map(output)
        names = self._parse_property(properties, "DisplaysDBusNames", "as")
        if type(names) is not list or any(type(name) is not str for name in names):
            raise ProtocolError("PowerDevil returned invalid display names")

        if len(names) != len(set(names)):
            raise ProtocolError("PowerDevil returned duplicate display names")
        if any(not _valid_display_name(name) for name in names):
            raise ProtocolError("PowerDevil returned an invalid display name")
        return tuple(names)

    def _read_display_properties(self, dbus_name: str) -> dict[str, object]:
        object_path = f"{DISPLAY_ROOT}/{dbus_name}"
        output = self._run_command(
            self._properties_command(object_path, DISPLAY_INTERFACE),
            display_call=True,
        )
        return self._parse_property_map(output)

    @staticmethod
    def _display_info(
        dbus_name: str,
        properties: dict[str, object],
    ) -> DisplayInfo:
        label = PowerDevilBackend._parse_property(properties, "Label", "s")
        is_internal = PowerDevilBackend._parse_property(properties, "IsInternal", "b")
        if not isinstance(label, str) or type(is_internal) is not bool:
            raise ProtocolError("PowerDevil returned invalid display metadata")
        return DisplayInfo(dbus_name, label, is_internal)

    @staticmethod
    def _brightness_state(properties: dict[str, object]) -> BrightnessState:
        value = PowerDevilBackend._parse_property(properties, "Brightness", "i")
        maximum = PowerDevilBackend._parse_property(properties, "MaxBrightness", "i")
        if type(value) is not int or type(maximum) is not int:
            raise ProtocolError("PowerDevil returned invalid brightness values")
        try:
            return BrightnessState(value, maximum)
        except ValueError as exc:
            raise ProtocolError(
                "PowerDevil returned an invalid brightness range"
            ) from exc

    def discover_displays(self) -> tuple[DisplayInfo, ...]:
        """Discover current display identities without persisting D-Bus names."""
        return tuple(
            self._display_info(name, self._read_display_properties(name))
            for name in self._discover_display_names()
        )

    def discover_display_snapshots(self) -> tuple[DisplaySnapshot, ...]:
        """Discover displays and read metadata/brightness in one child call each."""
        snapshots: list[DisplaySnapshot] = []
        for name in self._discover_display_names():
            properties = self._read_display_properties(name)
            snapshots.append(
                DisplaySnapshot(
                    self._display_info(name, properties),
                    self._brightness_state(properties),
                )
            )
        return tuple(snapshots)

    def read_brightness(self, display: DisplayInfo) -> BrightnessState:
        """Read PowerDevil's logical brightness and the current native maximum."""
        self._validate_display(display)
        return self._brightness_state(
            self._read_display_properties(display.dbus_name)
        )

    def set_brightness(
        self,
        display: DisplayInfo,
        value: int,
        *,
        expected_current: int | None = None,
    ) -> bool:
        """Request a silent native brightness value.

        When expected_current is supplied, abort if a fresh read differs from
        the controller's earlier observation. This narrows the race in which
        an external brightness change could otherwise be overwritten.

        Returns True when a D-Bus setter request was sent, or False when the
        freshly read logical value already equals the requested value. A
        successful D-Bus reply does not prove physical hardware convergence.
        """
        self._validate_display(display)
        if type(value) is not int or value < 1:
            raise ValueError("requested native brightness must be a positive integer")
        if expected_current is not None and (
            type(expected_current) is not int or expected_current < 0
        ):
            raise ValueError("expected current brightness must be a non-negative integer")

        current = self.read_brightness(display)
        if value > current.maximum:
            raise ValueError("requested native brightness exceeds the display maximum")
        if expected_current is not None and expected_current > current.maximum:
            raise ValueError("expected current brightness exceeds the display maximum")
        if expected_current is not None and current.value != expected_current:
            raise BrightnessChanged(current)
        if value == current.value:
            return False

        command = self._base_command() + [
            "call",
            SERVICE_NAME,
            display.object_path,
            DISPLAY_INTERFACE,
            "SetBrightnessWithContext",
            "ius",
            str(value),
            str(SUPPRESS_INDICATOR),
            SOURCE_CONTEXT,
        ]
        self._run_command(command, display_call=True)
        return True
