"""What the tools that write another program's project file share: `lmms`, `flstudio` and
`aseprite`.

Each writes its project inside the project folder only, never under `.cogito` and through
no link, tells whether the file changed since it last read or wrote it, and says how loud a
render came out. Where the tools say a thing in their own words, the caller passes the words.
`aseprite` takes only the rule on where it writes and the stamp.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cogito.config.paths import PROJECT_DIRNAME
from cogito.tools.base import ToolResult
from cogito.tools.project_files import unwritable_message

#: How a tool opens a file it writes: a new one, never one that was there and never
#: through a link at its name. `O_BINARY` keeps Windows from rewriting line ends.
NEW_FILE = (
    os.O_WRONLY | os.O_CREAT | os.O_EXCL
    | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
)


def outside(path: Path, project_root: Path, *, scope: str, example: str) -> ToolResult | None:
    """A refusal when ``path`` is not a file the tool may use, else None. The file and the
    folder its name is in must both be inside the project: that folder is where the copy of
    the file as it was, the new file and a render are made.

    ``scope`` is the tool's sentence on where it works; ``example`` is the folder it
    suggests instead of `.cogito`, such as `music/`."""
    try:
        resolved = path.resolve()
        folder = path.parent.resolve()
        root = Path(project_root).resolve()
    except ValueError:
        return ToolResult.error(
            f"{path} is not a usable path (it holds a NUL byte). Choose another name.",
            "invalid_arguments",
        )
    except RuntimeError:
        return ToolResult.error(
            f"{path} is a link that leads back to itself, so it names no file. Tell the "
            "person, or choose another name.",
            "linked_file",
        )
    except OSError as exc:
        return ToolResult.error(unwritable_message(path, exc), "unwritable")
    if root not in resolved.parents or root not in (folder, *folder.parents):
        return ToolResult.error(
            f"{path} is outside the project folder ({root}). {scope}", "outside_project"
        )
    if PROJECT_DIRNAME in (*resolved.relative_to(root).parts, *folder.relative_to(root).parts):
        return ToolResult.error(
            f"{path} is inside {PROJECT_DIRNAME}, which holds the session's own record. "
            f"Choose another folder, e.g. `{example}`.",
            "outside_project",
        )
    return None


def unlookable(path: Path) -> ToolResult | None:
    """An answer when ``path`` cannot even be looked at (a link to a name too long, a
    folder on the way this user cannot open, a NUL byte), else None. Without it each
    action would raise on the first look."""
    if "\0" in str(path):
        return ToolResult.error(
            f"{path} is not a usable path (it holds a NUL byte). Choose another name.",
            "invalid_arguments",
        )
    try:
        path.is_file()
    except PermissionError:
        return ToolResult.error(
            f"{path} cannot be read: a folder on its way is closed to this user. Tell the "
            "person, or choose a path in a folder that is open.",
            "unreadable",
        )
    except OSError as exc:
        return ToolResult.error(
            f"{path} cannot be looked at ({exc.strerror or exc}). If it is a link, the "
            "name it leads to is not valid: tell the person, or choose another path.",
            "unreadable",
        )
    return None


def linked(
    path: Path, use: str, undone: str, *, otherwise: str = "", what: str = "a link"
) -> ToolResult:
    """The refusal for a name the tool would write at that is a link. ``what`` is how the
    tool names the link."""
    return ToolResult.error(
        f"{path} is {what}, and {use}. This tool writes through no "
        f"link, so nothing was {undone}. Tell the person: once that link is renamed or "
        f"removed, the same call works{otherwise}.",
        "linked_file",
    )


def is_link(path: Path) -> bool:
    """Whether ``path`` is a link. A name too long to look at is not one: writing at it
    then fails, and the failure says why."""
    try:
        return path.is_symlink()
    except OSError:
        return False


def put(path: Path, data: bytes, *, like: Path | None = None) -> None:
    """Write ``data`` as ``path``: into a file made new beside it, then renamed over it.
    Nothing is written through a name that was already there. A link at ``path`` is
    replaced, not followed, and the new file's name is made for the call, so no link can
    wait at it. open(2): with O_CREAT and O_EXCL no link is followed; rename(2): a link at
    the new name is overwritten, not what it points to.

    The new file takes the mode of ``like`` (by default the file it replaces) when that is
    a file, or a link to one, so a private project stays private; otherwise the mode any
    new file gets.

    The new file's name does not hold ``path``'s, so any name that fits on disk can be
    written. A tool that changes a project also keeps NAME.bak, four bytes longer."""
    mode = _mode_of(path if like is None else like)
    scratch = path.with_name(f".{secrets.token_hex(8)}.cogito-tmp")
    # Made private and then given the mode: a file opened while it was wider would stay
    # readable through that descriptor.
    descriptor = os.open(scratch, NEW_FILE, 0o666 if mode is None else 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            # Best effort: some filesystems (vfat, some FUSE mounts) keep no mode.
            if mode is not None:
                with contextlib.suppress(OSError):
                    if hasattr(os, "fchmod"):
                        os.fchmod(handle.fileno(), mode)
                    else:
                        os.chmod(scratch, mode)
            handle.write(data)
        os.replace(scratch, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(scratch)
        raise


def _mode_of(path: Path) -> int | None:
    """The permission bits of the file at ``path``, or of the file a link there leads to,
    or None. The caller has already checked where the link leads."""
    try:
        status = os.stat(path)
    except (OSError, ValueError):
        return None
    return status.st_mode & 0o777 if stat.S_ISREG(status.st_mode) else None


def unwritten(path: Path, exc: OSError, *, backup: Path | None = None) -> ToolResult:
    """The answer when writing ``path``, or ``backup`` (the file as it was) first, failed.
    A name too long is the backup's only when its own name is over the folder's limit: a
    path too deep fails the same way, and a shorter name would not help it."""
    if (
        backup is not None and exc.errno == errno.ENAMETOOLONG
        and len(os.fsencode(backup.name)) > _name_max(path.parent)
    ):
        return ToolResult.error(
            f"{path} was not changed: the file as it was is kept beside it as {backup.name}, "
            f"and that name ({len(os.fsencode(backup.name))} bytes) is too long for this "
            "folder. Nothing was changed. Tell the person: once the project has a shorter "
            "name, the same call works.",
            "unwritable",
        )
    return ToolResult.error(unwritable_message(path, exc), "unwritable")


def _name_max(folder: Path) -> int:
    """The longest name ``folder`` holds, in bytes; 255 where it cannot be asked."""
    try:
        return os.pathconf(folder, "PC_NAME_MAX")
    except (OSError, ValueError, AttributeError):
        return 255


@dataclass(frozen=True)
class LevelAdvice:
    """What a tool tells the model to do about a render's level, in its own words."""

    #: Follows "It is silent: ".
    silent: str
    #: Follows "It is too loud: N% of it is at full scale and distorts. ".
    loud: str
    #: Follows "It is quiet (its peak is N% of full scale)" and a colon; "" ends it there.
    quiet: str = ""
    #: Follows "Its level touches full scale without distorting much: ". With "", a peak
    #: that touches full scale without distorting is called fine.
    near_full: str = ""


#: How much of a render its level is measured over, in pieces of `_LEVEL_PIECE` seconds.
#: Past it the answer says so.
LEVEL_SECONDS = 3600.0
_LEVEL_PIECE = 120.0


def levels(path: Path, cancel: Any = None, *, advice: LevelAdvice) -> str:
    """How loud a rendered file is, in a sentence, or "" where it cannot be measured
    (no ffmpeg, no numpy). A mix that clips or is silent is a mistake the model cannot
    hear and the notes do not show.

    Each channel is measured on its own, so a stereo mix in antiphase is not silent and
    one clipping side is too loud, and the file is read in pieces up to `LEVEL_SECONDS`."""
    try:
        import numpy as np

        from cogito.tools.songstudy import audio
    except ImportError:
        return ""
    ffmpeg = audio.find()
    if not ffmpeg:
        return ""
    rate, full = 22_050, 31_785  # 0.97 of full scale, rounded up
    peak, clipped, frames, start = 0, None, 0, 0.0
    while start < LEVEL_SECONDS:
        decoded = audio.decode(
            ffmpeg, path, rate, start=start, seconds=_LEVEL_PIECE, cancel=cancel,
            channels=None,
        )
        if decoded.status != 0:
            return ""
        width = decoded.channels
        samples = np.frombuffer(decoded.samples, dtype="<i2")
        samples = samples[: samples.size - samples.size % width].reshape(-1, width)
        if samples.size:
            peak = max(peak, int(samples.max()), -int(samples.min()))
            loud = ((samples >= full) | (samples <= -full)).sum(axis=0)
            clipped = loud if clipped is None else clipped + loud
            frames += samples.shape[0]
        start += _LEVEL_PIECE
        if samples.shape[0] < (_LEVEL_PIECE - 1) * rate:
            break
    else:
        if frames:
            said = _level_said(peak / 32768.0, float(clipped.max()) / frames, advice)
            past = audio.decode(
                ffmpeg, path, rate, start=LEVEL_SECONDS, seconds=1.0, cancel=cancel,
                channels=None,
            )
            if past.status == 0 and past.samples:
                return f"{said} (Measured over its first {clock(LEVEL_SECONDS)} only.)"
            return said
    if not frames:
        return ""
    return _level_said(peak / 32768.0, float(clipped.max()) / frames, advice)


def _level_said(peak: float, clipped: float, advice: LevelAdvice) -> str:
    if peak < 0.01:
        return f"It is silent: {advice.silent}"
    if clipped >= 0.001:
        return f"It is too loud: {clipped:.1%} of it is at full scale and distorts. {advice.loud}"
    if peak >= 0.99 and advice.near_full:
        return f"Its level touches full scale without distorting much: {advice.near_full}"
    if peak < 0.2:
        said = f"It is quiet (its peak is {peak:.0%} of full scale)"
        return f"{said}: {advice.quiet}." if advice.quiet else f"{said}."
    return f"Its level is fine (peak {peak:.0%} of full scale, nothing clips)."


def joined(first: ToolResult, second: ToolResult) -> ToolResult:
    """``first`` with what opening the project said after it."""
    return ToolResult(
        content=f"{first.content}\n{second.content}",
        metadata=first.metadata,
        files_touched=first.files_touched,
    )


def stamp(path: Path) -> tuple[int, int] | None:
    """What a file looked like, to tell whether it changed: its time and size."""
    try:
        status = path.stat()
    except OSError:
        return None
    return status.st_mtime_ns, status.st_size


def clock(seconds: float) -> str:
    """Seconds as minutes and seconds, `3:07`."""
    whole = round(seconds)
    return f"{whole // 60}:{whole % 60:02d}"
