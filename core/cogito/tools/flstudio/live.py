"""The live link to a running FL Studio: its script installed, enabled, and asked.

FL Studio runs Python scripts for MIDI controllers, and such a script can read and change
the open project: tempo, the channel rack, the mixer, patterns, the step sequencer, plugin
parameters, the transport (`fl_device.py` is ours). It cannot make a channel, write piano
roll notes with a length, or place a playlist clip: those stay with the file (`project`).

How the link works, each part tried against FL Studio 2026.2 in a Wine prefix on
2026-12-01 (cogito-lab research/2026-12-01-fl-studio, notes/live.md):

- The script is a file in FL Studio's settings, `Settings/Hardware/Cogito/device_Cogito.py`.
- FL Studio ties a script to a MIDI input device in its registry
  (`Software\\Image-Line\\FL Studio N\\Devices\\MIDI input\\DEVICE`: `ScriptFolder` is the
  script's name, `Type` is -3, `Enabled` is 1), read when it starts and written when it
  closes. So the script is set while FL Studio is closed.
- A request is a file in the script's `link` folder, and the script is woken by a MIDI
  message to its device: FL Studio's Python has no usable socket or thread, and FL Studio
  calls a script only when something reaches it. FL Studio lets a script open files only
  inside the script's own folder and never remove one, so this side removes both files.
- On Linux the device is an ALSA sequencer port that Wine shows FL Studio (`Midi Through`
  is on most systems), and the message is one event written to `/dev/snd/seq`.

Only FL Studio under Wine is built. On Windows and macOS the same script would need a
loopback MIDI device, which was not tried.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import struct
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cogito.tools import programs

from .install import Install

#: The script's name as FL Studio lists it, which is also its folder's.
SCRIPT_NAME = "Cogito"
_SOURCE = Path(__file__).with_name("fl_device.py")
_BUILD_MARK = "@@BUILD@@"
#: The controller number that tells the script a request is waiting (`fl_device.TRIGGER`).
TRIGGER = 119
#: The scripting API version (`general.getVersion()`) FL Studio 2026.2 reported when every
#: operation of the script was tried. Another one is warned about, never refused.
API_VERSION = 45
#: FL Studio's value for a device run by a script, as it wrote it itself.
_SCRIPTED = "-3"
#: The ALSA port tried first: the kernel's own loopback, present on most systems.
_PREFERRED = "Midi Through Port-0"
_SEQ_DEVICE = "/dev/snd/seq"
_SEQ_CLIENTS = "/proc/asound/seq/clients"
#: Wine writes a registry change to disk later: 28 s after `reg add` with FL Studio
#: running (measured 2026-12-02; its save period is 30 s). For this long the device
#: `assign` set is read from the note `assign` leaves, not from the registry file.
_UNWRITTEN_SECONDS = 120.0
_REMEMBERED = "device.json"
#: How long a request waits for FL Studio, and how often the message is sent again.
CALL_SECONDS = 8.0
_RESEND_SECONDS = 1.0
_POLL_SECONDS = 0.03


class LinkError(Exception):
    """Why FL Studio could not be asked, worded for the model."""


class NotAnswered(LinkError):
    """A request was sent and FL Studio did not answer: the script may have run it. The
    advice to ask again is for a read; a change is read back first."""

    def __init__(self, reason: str, retry: str) -> None:
        super().__init__(" ".join(part for part in (reason, retry) if part))
        self.reason = reason


class Refused(LinkError):
    """The script refused one operation of a request. The ones before it were made and
    the ones after it were not run."""

    def __init__(self, index: int, reason: str, done: list[Any]) -> None:
        super().__init__(f"FL Studio refused operation {index + 1}: {reason}.")
        self.index = index
        self.reason = reason
        #: What each operation before it returned.
        self.done = done


# -- the script ------------------------------------------------------------------------


def api_warning(reported: Any) -> str:
    """A line for the model when FL Studio's scripting API is not the version the
    operations were checked against, or "" when it is (or was not reported). The calls
    still run. The value is FL Studio's text: only a whole number is put in the line."""
    if isinstance(reported, bool) or not isinstance(reported, int) or reported == API_VERSION:
        return ""
    return (
        f"Note: this FL Studio reports API version {reported:d}; the operations were tried "
        f"against API version {API_VERSION} (FL Studio 2026.2). Some may fail or behave "
        "differently: "
        "an error that names a missing attribute means this version lacks that function. "
        "Read back what a change did."
    )


def supported(found: Install) -> str:
    """Why the live link cannot be used with this install, or ""."""
    if found.system != "wine" or found.prefix is None:
        return (
            "The live link is built for FL Studio under Wine on Linux so far. Here, change "
            "the project file with flstudio (write) and open it in FL Studio."
        )
    if found.user_data is None:
        return "FL Studio's own folder (Documents/Image-Line/FL Studio) was not found."
    return ""


def script_folder(found: Install) -> Path:
    assert found.user_data is not None
    return found.user_data / "Settings" / "Hardware" / SCRIPT_NAME


def link_folder(found: Install) -> Path:
    return script_folder(found) / "link"


def build() -> str:
    """Which copy of the script this Cogito ships: a digest of its text."""
    return hashlib.sha256(_SOURCE.read_bytes()).hexdigest()[:12]


def script_text() -> str:
    """The script as it is installed, with its build written in. It finds its own folder:
    FL Studio lets a script open files nowhere else, and only by the name FL Studio
    itself gives that folder."""
    return _SOURCE.read_text(encoding="utf-8").replace(_BUILD_MARK, build())


def script_installed(found: Install) -> bool:
    """Whether this version of the script is the one in FL Studio's settings."""
    path = script_folder(found) / f"device_{SCRIPT_NAME}.py"
    try:
        return path.read_text(encoding="utf-8") == script_text()
    except OSError:
        return False


def install_script(found: Install) -> Path:
    """Put the script where FL Studio loads it. Returns its path."""
    folder = link_folder(found)
    folder.mkdir(parents=True, exist_ok=True)
    path = script_folder(found) / f"device_{SCRIPT_NAME}.py"
    scratch = path.with_name(path.name + ".tmp")
    scratch.write_text(script_text(), encoding="utf-8")
    os.replace(scratch, path)
    return path


# -- FL Studio's device setting ----------------------------------------------------------


def _settings_key(found: Install, tail: str) -> str:
    numbers = programs.version_numbers(found.version)
    major = numbers[0] if numbers else 0
    return f"Software\\Image-Line\\FL Studio {major}\\{tail}"


def _devices_key(found: Install) -> str:
    return _settings_key(found, "Devices\\MIDI input\\")


#: How many entries FL Studio's undo history holds when its setting is not there.
UNDO_CAPACITY = 100


def undo_capacity(found: Install) -> int:
    """How many entries FL Studio's undo history holds, the current one among them: its
    `UndoCapacitySelect` setting, else 100. Once the history is full, each new step drops
    the oldest and the level stays "1/100" (FL Studio 2026.2, 2026-12-02, at 100 and at
    30). FL Studio writes the setting when it closes, so a change made since it started is
    seen only after that."""
    if found.prefix is None:
        return UNDO_CAPACITY
    key = _settings_key(found, "General\\MIDIForm").lower()
    for name, values in programs.wine_registry(found.prefix.path, key, hive="user.reg").items():
        if name.lower() != key:
            continue
        try:
            value = int(values.get("UndoCapacitySelect", ""))
        except ValueError:
            return UNDO_CAPACITY
        return value if value > 0 else UNDO_CAPACITY
    return UNDO_CAPACITY


def devices(found: Install) -> dict[str, dict[str, str]]:
    """The MIDI input devices FL Studio has seen, by name, with what it keeps for each."""
    if found.prefix is None:
        return {}
    key = _devices_key(found)
    found_keys = programs.wine_registry(found.prefix.path, key, hive="user.reg")
    return {name[len(key):]: values for name, values in found_keys.items() if name[len(key):]}


def assigned(found: Install) -> str:
    """The device FL Studio runs the script for, or ""."""
    for name, values in devices(found).items():
        if values.get("ScriptFolder") == SCRIPT_NAME and values.get("Enabled") == "1":
            return name
    return ""


def remembered(found: Install, *, now: Callable[[], float] = time.time) -> str:
    """The device `assign` set a moment ago, while Wine has not written it to disk."""
    try:
        note = json.loads((link_folder(found) / _REMEMBERED).read_text("utf-8"))
        age = now() - float(note["time"])
        device = str(note["device"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return device if 0 <= age <= _UNWRITTEN_SECONDS else ""


def foreign_script(found: Install, device: str) -> str:
    """The name of another controller's script that FL Studio runs for ``device``, or "".
    The person set it, and setting ours would replace it."""
    values = devices(found).get(device, {})
    script = values.get("ScriptFolder", "").strip()
    if script and script != SCRIPT_NAME and values.get("Enabled") == "1":
        return script
    return ""


def device_for(found: Install) -> str:
    """The MIDI input the script is set on: as FL Studio's settings say, or as `assign`
    just set it."""
    return assigned(found) or remembered(found)


def assign(
    found: Install, device: str, *, runner: programs.Runner = programs.run,
    env: Mapping[str, str] | None = None,
) -> None:
    """Have FL Studio run the script for ``device`` from its next start. FL Studio must be
    closed: it writes these settings again when it closes. A device that already runs
    another controller's script is never taken over."""
    if found.prefix is None:
        raise LinkError("This FL Studio has no Wine prefix to set.")
    if other := foreign_script(found, device):
        raise LinkError(
            f"FL Studio runs the script `{other}` for the MIDI input `{device}`, which "
            "is the person's own setting. It was left as it was; the link needs an input "
            "with no script of another controller."
        )
    held = devices(found).get(device, {})
    previous = {name: held[name] for name in ("ScriptFolder", "Type", "Enabled") if name in held}
    _write(
        found, device,
        (("ScriptFolder", SCRIPT_NAME), ("Type", _SCRIPTED), ("Enabled", "1")), runner, env,
    )
    folder = link_folder(found)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / _REMEMBERED).write_text(
        json.dumps({"device": device, "time": time.time(), "previous": previous}),
        encoding="utf-8",
    )


def release(
    found: Install, device: str, *, runner: programs.Runner = programs.run,
    env: Mapping[str, str] | None = None,
) -> None:
    """Stop FL Studio running the script for ``device``, a device that is gone. Only
    when the setting is ours: another controller's script is left as it is. FL Studio
    must be closed, as for `assign`."""
    values = devices(found).get(device, {})
    if values.get("ScriptFolder") == SCRIPT_NAME and values.get("Enabled") == "1":
        _write(found, device, (("Enabled", "0"),), runner, env)


def _write(
    found: Install, device: str, settings: tuple[tuple[str, str], ...],
    runner: programs.Runner, env: Mapping[str, str] | None,
) -> None:
    assert found.prefix is not None
    words, extra = programs.wine_command(found.prefix, env)
    if not words or found.prefix.kind != "wine":
        raise LinkError(
            "FL Studio's settings cannot be written from here in this kind of prefix. The "
            "person sets it once in FL Studio: Options > MIDI settings > Input > "
            f"{device} > Controller type: {SCRIPT_NAME} > Enable."
        )
    key = "HKCU\\" + _devices_key(found) + device
    for name, value in settings:
        ran = runner(
            [*words, "reg", "add", key, "/v", name, "/d", value, "/f"], timeout=60.0,
            env={**extra, "WINEDEBUG": "-all"},
        )
        if ran.status != 0:
            raise LinkError(
                f"FL Studio's setting `{name}` could not be written (wine reg, status "
                f"{ran.status}): {ran.output or '(no output)'}"
            )


# -- the MIDI message --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Port:
    client: int
    port: int
    client_name: str
    name: str

    @property
    def shown(self) -> str:
        """The device's name as Wine gives it to a program."""
        if self.name.startswith(self.client_name):
            return self.name
        return f"{self.client_name} - {self.name}"


def alsa_ports(text: str | None = None) -> list[Port]:
    """The ALSA sequencer's ports, read from the kernel's own list."""
    if text is None:
        try:
            text = Path(_SEQ_CLIENTS).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
    ports: list[Port] = []
    client, client_name = -1, ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Client") and ":" in stripped and '"' in stripped:
            head, _, rest = stripped.partition(":")
            digits = head.removeprefix("Client").strip()
            if digits.isdigit():
                client, client_name = int(digits), rest.split('"')[1]
        elif stripped.startswith("Port") and ":" in stripped and '"' in stripped and client >= 0:
            head, _, rest = stripped.partition(":")
            digits = head.removeprefix("Port").strip()
            flags = rest.rsplit('"', 1)[-1]
            # A port a message can be written to: its capabilities show a W.
            if digits.isdigit() and "W" in flags.split(")")[0].upper():
                ports.append(Port(client, int(digits), client_name, rest.split('"')[1].strip()))
    return ports


def port_for(device: str, ports: list[Port]) -> Port | None:
    return next((port for port in ports if port.shown == device), None)


def choose_device(found: Install, ports: list[Port] | None = None) -> str:
    """The device the script is set on when none is: the kernel's loopback if it is
    there, else the first port FL Studio has seen that can be written to. An input that
    runs another controller's script is never chosen."""
    ports = alsa_ports() if ports is None else ports
    shown = [port.shown for port in ports if port.client_name != "WINE midi driver"]
    if _PREFERRED in shown and not foreign_script(found, _PREFERRED):
        return _PREFERRED
    known = devices(found)
    return next(
        (
            name for name, values in known.items()
            if name in shown and values.get("ScriptFolder", "").strip() in ("", SCRIPT_NAME)
        ),
        "",
    )


def alsa_send(port: Port, value: int = 1, *, device: str = _SEQ_DEVICE) -> None:
    """Write one controller message (controller 119, channel 16) to an ALSA port: an
    event of the sequencer's own 28 bytes, delivered at once (`sound/asequencer.h`)."""
    controller, direct = 10, 253
    data = struct.pack("<B3xIi", 15, TRIGGER, value & 0x7F)
    event = struct.pack(
        "<BBbB8sBBBB12s", controller, 0, 0, direct, b"\0" * 8, 0, 0, port.client, port.port, data
    )
    try:
        handle = os.open(device, os.O_WRONLY)
    except OSError as exc:
        raise LinkError(
            f"The MIDI message could not be sent ({device}: {exc.strerror or exc}). The "
            "person's user needs access to the ALSA sequencer (the `audio` group)."
        ) from None
    try:
        os.write(handle, event)
    except OSError as exc:
        raise LinkError(f"The MIDI message could not be sent: {exc.strerror or exc}.") from None
    finally:
        os.close(handle)


def running(proc: Path = Path("/proc")) -> bool:
    """Whether an FL Studio is running on this machine."""
    try:
        entries = [entry for entry in proc.iterdir() if entry.name.isdigit()]
    except OSError:
        return False
    for entry in entries:
        with contextlib.suppress(OSError):
            # The program itself: the web views it starts name it in their own arguments
            # and outlive it.
            program = (entry / "cmdline").read_bytes().split(b"\0", 1)[0]
            if program.lower().endswith(b"fl64.exe"):
                return True
    return False


# -- who wrote the file last --------------------------------------------------------------


class Writes:
    """The project files `flstudio` changed after FL Studio last loaded them.

    The file and the project open in FL Studio are two writers of one `.flp`: a save in FL
    Studio puts its copy over what `flstudio` wrote. `fl_live` reads this to hold a save
    that could do that, once; `flstudio open` says FL Studio was told to load the file
    again. FL Studio names its open project only by title, so a file counts for a save only
    when that title is the file's name or the title stored in it, or when there is none.
    The record is the process's, but a save is held once for each conversation: the
    warning is said to one conversation, and another has not heard it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        #: Resolved path -> (the conversations a save was already held for, the titles that
        #: name it).
        self._pending: dict[str, tuple[frozenset[str], frozenset[str]]] = {}

    @staticmethod
    def _key(path: Path) -> str:
        with contextlib.suppress(OSError):
            return str(path.resolve())
        return str(path)

    @staticmethod
    def _norm(title: str) -> str:
        return title.strip().casefold()

    def _could_be(self, key: str, title: str) -> bool:
        names = self._pending[key][1]
        return not title or title in names

    def wrote(self, path: Path, titles: tuple[str, ...] = ()) -> None:
        """``titles`` are the ones stored in the file, if it has any."""
        key = self._key(path)
        names = {self._norm(Path(key).stem), *(self._norm(title) for title in titles)} - {""}
        with self._lock:
            self._pending[key] = (frozenset(), frozenset(names))

    def opened(self, path: Path) -> None:
        with self._lock:
            self._pending.pop(self._key(path), None)

    def waiting(self, session: str = "") -> bool:
        """Whether any file written since FL Studio loaded it has no save held for it yet
        in this conversation."""
        with self._lock:
            return any(session not in held for held, _names in self._pending.values())

    def hold(self, title: str = "", session: str = "") -> list[str]:
        """The files written since FL Studio loaded them that no save was held for yet in
        this conversation and that the open project (``title``, "" when unknown) could be,
        and so marked: the same save asked again is the answer and goes through."""
        title = self._norm(title)
        with self._lock:
            fresh = [
                key for key, (held, _names) in self._pending.items()
                if session not in held and self._could_be(key, title)
            ]
            for key in fresh:
                held, names = self._pending[key]
                self._pending[key] = (held | {session}, names)
            return fresh

    def saved(self, title: str = "") -> None:
        """FL Studio saved the project titled ``title`` ("" when unknown): the files it
        could be are settled."""
        title = self._norm(title)
        with self._lock:
            for key in [key for key in self._pending if self._could_be(key, title)]:
                del self._pending[key]

    def clear(self) -> None:
        with self._lock:
            self._pending.clear()


#: What the file tool and the live tool of one process share.
WRITES = Writes()


# -- asking ------------------------------------------------------------------------------


class Link:
    """Requests to the script in a running FL Studio."""

    def __init__(
        self, found: Install, *, send: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
        is_running: Callable[[], bool] = running,
    ) -> None:
        self.found = found
        self._send = send or self._trigger
        self._clock = clock
        self._sleep = sleep
        self._running = is_running

    def _trigger(self) -> None:
        device = device_for(self.found)
        port = port_for(device, alsa_ports()) if device else None
        if port is None:
            raise LinkError(
                "FL Studio's MIDI port for the link was not found on this machine. Call "
                "fl_live with action connect."
            )
        alsa_send(port)

    def hello(self) -> dict[str, Any] | None:
        """What the script wrote when FL Studio loaded it, or None. The script cannot
        remove the file, so it marks it closed when FL Studio lets it go."""
        try:
            value = json.loads((link_folder(self.found) / "hello.json").read_text("utf-8"))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) and "closed" not in value else None

    def call(
        self, ops: list[dict[str, Any]], *, timeout: float = CALL_SECONDS,
        cancel: Any = None,
    ) -> list[Any]:
        """Have the script run ``ops`` in order; what each returned. The first operation
        the script refuses raises `Refused`, and the ones after it were not run."""
        folder = link_folder(self.found)
        if not script_installed(self.found):
            raise LinkError(
                "The link's script is not in FL Studio's settings yet. Call fl_live with "
                "action connect."
            )
        if not self._running():
            # A hello left by an FL Studio that was killed says nothing about the next.
            with contextlib.suppress(OSError):
                (folder / "hello.json").unlink()
            raise LinkError(
                "FL Studio is not running. Open the project with flstudio (action open); "
                "the link starts with it."
            )
        identifier = uuid.uuid4().hex[:12]
        request, reply = folder / f"in-{identifier}.json", folder / f"out-{identifier}.json"
        self._sweep(folder)
        scratch = request.with_name(request.name + ".tmp")
        scratch.write_text(json.dumps({"id": identifier, "ops": ops}), encoding="utf-8")
        os.replace(scratch, request)
        started = self._clock()
        sent = None
        try:
            while self._clock() - started < timeout:
                if cancel is not None and cancel.cancelled:
                    if sent is None:
                        raise LinkError("Stopped before FL Studio answered.")
                    raise NotAnswered("Stopped before FL Studio answered.", "")
                now = self._clock()
                if sent is None or now - sent >= _RESEND_SECONDS:
                    try:
                        self._send()
                    except NotAnswered:
                        raise
                    except LinkError as exc:
                        if sent is None:
                            raise
                        # The first message went out and the script may have run it.
                        raise NotAnswered(str(exc), "") from None
                    sent = now
                if reply.is_file():
                    try:
                        answer = json.loads(reply.read_text("utf-8"))
                    except ValueError:
                        self._sleep(_POLL_SECONDS)
                        continue
                    return self._results(answer)
                self._sleep(_POLL_SECONDS)
        finally:
            for path in (request, reply):
                with contextlib.suppress(OSError):
                    path.unlink()
        raise self._silent(timeout)

    @staticmethod
    def _results(answer: Any) -> list[Any]:
        results = answer.get("results") if isinstance(answer, dict) else None
        if not isinstance(results, list):
            raise LinkError("FL Studio's script answered something this tool cannot read.")
        values: list[Any] = []
        for index, result in enumerate(results):
            if isinstance(result, dict) and "error" in result:
                raise Refused(index, str(result["error"]), values)
            values.append(result.get("ok") if isinstance(result, dict) else None)
        return values

    def _silent(self, timeout: float) -> LinkError:
        if self.hello() is None:
            # The script is not there, so nothing ran it.
            return LinkError(
                "FL Studio is running but has not loaded the link's script. If it was "
                "just opened it may still be starting: call again in a few seconds. It "
                "loads scripts when it starts, once its welcome window is closed: if FL "
                "Studio was already open when the link was set up, ask the person to "
                "close it and open the project again (flstudio, action open)."
            )
        return NotAnswered(
            f"FL Studio did not answer in {timeout:g} s. A window of its own may be "
            "waiting for the person (a question, a save dialog), or it is busy loading.",
            "Ask the person to look at FL Studio, then call again.",
        )

    @staticmethod
    def _sweep(folder: Path) -> None:
        """Drop what calls that gave up left behind."""
        limit = time.time() - 60.0
        with contextlib.suppress(OSError):
            for path in folder.iterdir():
                if path.name.startswith(("in-", "out-")) and path.stat().st_mtime < limit:
                    with contextlib.suppress(OSError):
                        path.unlink()
