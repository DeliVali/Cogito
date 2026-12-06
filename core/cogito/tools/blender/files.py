"""The project's .blend around a call that changes it.

A call's script runs with the project folder writable, so nothing here trusts a name
inside it that the script could have reached first. Before the call the file as it was is
copied out of the script's reach, in Cogito's cache; the driver saves the changed scene
under a name made for this call; after the call the scene is swapped in and the file as it
was becomes `NAME.blend1`, or, when the call failed, whatever it left is removed and the
file is put back if the script changed it by itself.

Found by a review that ran the tool against a script written to break these rules
(2026-12-01): a symlink planted at the backup's temporary name made the core overwrite a
file outside the project, and a script that saved the file itself left a failed call with
a changed file. A second review (2026-12-03) found four more, now handled:

- The file's folder is opened once, and every later step acts through that folder, not
  its name: a script that swaps the folder for a link during the call cannot send the
  core's writes and removals somewhere else. A folder swapped that way is left alone.
- The file as it was is a copy (a reflink where the file system has them), never a hard
  link: a write in place, through any name of the file, would change a hard link too.
- A save the person makes in their own Blender during the call is not thrown away. In a
  confined call the script cannot write the file, so a change can only be theirs and the
  file is left as it is. Unconfined, the cause cannot be told, so the changed file is kept
  in Cogito's cache and the result says where.
- Blender's own temporary file (`NAME@`) is removed with the scratch, and a scratch left
  by a core that died is swept on a later call.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import shutil
import stat
import sys
import time
from pathlib import Path

#: A scratch older than this was left by a call that ended long ago (a core that died):
#: no call runs longer than `program.MAX_SECONDS`.
_STALE_SECONDS = 2 * 3600.0
#: FICLONE, which makes a copy that shares the blocks until either side is written.
_FICLONE = 0x40049409


def stamp(path: Path) -> tuple[int, int] | None:
    """What tells one state of a file from another, without following a link: its time
    and size. Not its inode: a file the tool put back is a copy with the same bytes and
    time, and is the file that was read."""
    try:
        status = os.lstat(path)
    except OSError:
        return None
    return status.st_mtime_ns, status.st_size


def backup_of(path: Path) -> Path:
    """`NAME.blend1`, the name Blender itself gives the file before the last save."""
    return path.with_name(path.name + "1")


def _write_new(source: Path, destination: Path) -> None:
    """Copy ``source`` to ``destination`` through a file made new for it beside the
    destination, never through a name that was already there."""
    scratch = destination.with_name(f".{secrets.token_hex(8)}.cogito-tmp")
    descriptor = os.open(
        scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644
    )
    try:
        with os.fdopen(descriptor, "wb") as target, open(source, "rb") as origin:
            shutil.copyfileobj(origin, target, 1 << 20)
        os.replace(scratch, destination)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(scratch)
        raise


def place(source: Path, destination: Path) -> None:
    """Move ``source`` to ``destination``. A rename replaces whatever is there, a link
    included, without following it; across file systems it is copied through a new file."""
    try:
        os.replace(source, destination)
    except OSError:
        _write_new(source, destination)
        with contextlib.suppress(OSError):
            os.unlink(source)


def make_parents(folder: Path) -> list[Path]:
    """Create ``folder`` and return the folders that did not exist, deepest last."""
    missing = []
    current = folder
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    folder.mkdir(parents=True, exist_ok=True)
    return missing[::-1]


def remove_empty(created: list[Path]) -> None:
    """Remove the folders a failed call made, where nothing was left in them."""
    for folder in reversed(created):
        try:
            folder.rmdir()
        except OSError:
            return


def _copy_descriptors(source: int, target: int) -> None:
    """Copy one open file into another: a reflink where the file system has one, else
    the bytes."""
    if sys.platform.startswith("linux"):
        try:
            import fcntl

            fcntl.ioctl(target, _FICLONE, source)
            return
        except (OSError, ImportError):
            pass
    os.lseek(source, 0, os.SEEK_SET)
    while chunk := os.read(source, 1 << 20):
        view = memoryview(chunk)
        while view:
            view = view[os.write(target, view):]


def _same_as(origin: int, target: int) -> None:
    """Give an open copy the original's mode and modification time, where open files
    take them (POSIX)."""
    if os.name != "posix":
        return
    status = os.fstat(origin)
    os.fchmod(target, stat.S_IMODE(status.st_mode))
    os.utime(target, ns=(status.st_atime_ns, status.st_mtime_ns))


class Conflict(OSError):
    """The file was saved by another program during the call and was left as it is."""


class _Folder:
    """The file's folder, opened once: every step names a file inside it, so a folder
    swapped for a link during the call still means the folder that was opened. Where a
    system cannot open a folder (Windows), names go through the path, and a swap is
    still seen by `moved`."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.fd: int | None = None
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        if os.name == "posix" and os.open in os.supports_dir_fd:
            self.fd = os.open(path, flags)
            status = os.fstat(self.fd)
        else:
            status = os.stat(path)
        self._id = (status.st_dev, status.st_ino)

    def _at(self, name: str) -> tuple[str, dict]:
        if self.fd is None:
            return str(self.path / name), {}
        return name, {"dir_fd": self.fd}

    def moved(self) -> bool:
        """Whether the folder's name now leads somewhere else than the folder opened."""
        try:
            status = os.stat(self.path)
        except OSError:
            return True
        return (status.st_dev, status.st_ino) != self._id

    def stamp(self, name: str) -> tuple[int, int, int] | None:
        where, options = self._at(name)
        try:
            status = os.stat(where, follow_symlinks=False, **options)
        except OSError:
            return None
        return status.st_mtime_ns, status.st_size, status.st_ino

    def is_file(self, name: str) -> bool:
        where, options = self._at(name)
        try:
            return stat.S_ISREG(os.stat(where, follow_symlinks=False, **options).st_mode)
        except OSError:
            return False

    def open(self, name: str, flags: int, mode: int = 0o644) -> int:
        where, options = self._at(name)
        return os.open(where, flags | getattr(os, "O_NOFOLLOW", 0), mode, **options)

    def unlink(self, name: str) -> None:
        where, options = self._at(name)
        with contextlib.suppress(OSError):
            os.unlink(where, **options)

    def rename(self, name: str, new: str) -> None:
        """A rename inside the folder."""
        if self.fd is None:
            os.replace(self.path / name, self.path / new)
        else:
            os.replace(name, new, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def bring(self, source: Path, name: str) -> None:
        """Move ``source``, from outside, to ``name``: a rename, or across file systems a
        copy through a file made new beside it."""
        try:
            if self.fd is None:
                os.replace(source, self.path / name)
            else:
                os.replace(source, name, dst_dir_fd=self.fd)
            return
        except OSError:
            pass
        scratch = f".{secrets.token_hex(8)}.cogito-tmp"
        target = self.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        try:
            origin = os.open(source, os.O_RDONLY)
            try:
                _copy_descriptors(origin, target)
                _same_as(origin, target)
            finally:
                os.close(origin)
            os.close(target)
            target = -1
            self.rename(scratch, name)
        except OSError:
            if target >= 0:
                os.close(target)
            self.unlink(scratch)
            raise
        with contextlib.suppress(OSError):
            os.unlink(source)

    def take(self, name: str, destination: Path) -> None:
        """Move ``name`` out to ``destination``, a new name outside: a rename, or a copy
        and then the removal of ``name``."""
        try:
            if self.fd is None:
                os.replace(self.path / name, destination)
            else:
                os.replace(name, destination, src_dir_fd=self.fd)
            return
        except OSError:
            pass
        origin = self.open(name, os.O_RDONLY)
        try:
            _copy_out(origin, destination)
        finally:
            os.close(origin)
        self.unlink(name)

    def names(self) -> list[str]:
        fd = self.fd if self.fd is not None and os.listdir in os.supports_fd else None
        try:
            return os.listdir(fd if fd is not None else self.path)
        except OSError:
            return []

    def close(self) -> None:
        if self.fd is not None:
            with contextlib.suppress(OSError):
                os.close(self.fd)
            self.fd = None


def _copy_out(origin: int, destination: Path, *, same: bool = False) -> None:
    """Copy an open file to ``destination``, a file made new for it; ``same`` keeps the
    original's mode and modification time, so a copy put back reads as the file it was."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    target = os.open(destination, flags, 0o600)
    try:
        _copy_descriptors(origin, target)
        if same:
            _same_as(origin, target)
    except OSError:
        os.close(target)
        with contextlib.suppress(OSError):
            os.unlink(destination)
        raise
    os.close(target)


class Change:
    """One call that may change the file at ``path``.

    ``confined`` says whether the call's script could not write the file itself (the file
    bound read-only in a sandbox): then a change during the call can only be someone
    else's. It is set by the caller once it knows, before `commit` or `abandon`; left
    False, every change is taken as possibly the script's, and kept rather than lost.
    """

    def __init__(self, path: Path, cache: Path, *, confined: bool = False) -> None:
        self.path = path
        self.confined = confined
        #: A sentence for the result after `commit`, when something was kept aside.
        self.note = ""
        self._done = False
        self._cache = cache
        self.created = make_parents(path.parent)
        self._folder = _Folder(path.parent)
        self._name = path.name
        self._backup = backup_of(path).name
        self.existed = self._folder.is_file(self._name)
        self._before = self._folder.stamp(self._name)
        self._backup_before = self._folder.stamp(self._backup)
        self._sweep()
        #: Where the driver saves the changed scene: beside the file, so paths inside it
        #: that are relative to the file stay right; ending in .blend, which Blender
        #: insists on; and under a name no earlier call or script could know.
        self.scratch = path.with_name(f".{path.stem}.{secrets.token_hex(6)}.cogito-tmp.blend")
        #: The file as it was, where the script cannot reach it.
        self._kept: Path | None = None
        if self.existed:
            kept = self._held(".blend")
            try:
                origin = self._folder.open(self._name, os.O_RDONLY)
                try:
                    _copy_out(origin, kept, same=True)
                finally:
                    os.close(origin)
            except OSError:
                self._folder.close()
                raise
            self._kept = kept

    # -- helpers ---------------------------------------------------------------------------

    def _held(self, suffix: str) -> Path:
        held = self._cache / "held"
        held.mkdir(parents=True, exist_ok=True)
        return held / f"{secrets.token_hex(8)}{suffix}"

    def _sweep(self) -> None:
        """Remove the scratch files (and Blender's `@` files) of calls on this file that
        ended long ago, left by a core that died."""
        pattern = re.compile(
            rf"\.{re.escape(self.path.stem)}\.[0-9a-f]{{12}}\.cogito-tmp\.blend@?"
        )
        now = time.time()
        for name in self._folder.names():
            if not pattern.fullmatch(name):
                continue
            stamped = self._folder.stamp(name)
            if stamped is not None and now - stamped[0] / 1e9 > _STALE_SECONDS:
                self._folder.unlink(name)

    def _drop_scratch(self) -> None:
        self._folder.unlink(self.scratch.name)
        self._folder.unlink(self.scratch.name + "@")

    def _drop_kept(self) -> None:
        if self._kept is not None:
            with contextlib.suppress(OSError):
                os.unlink(self._kept)
            self._kept = None

    def _aside(self, name: str) -> Path:
        """Move ``name`` out of the folder into Cogito's cache, and return where."""
        aside = self._held(f"-{name}")
        self._folder.take(name, aside)
        return aside

    def _moved_note(self) -> str:
        kept = f" The file as it was is {self._kept}." if self._kept is not None else ""
        self._kept = None
        return (
            f"The folder {self.path.parent} was moved or replaced by a link during the "
            f"call, so nothing in it was touched.{kept}"
        )

    def __enter__(self) -> Change:
        return self

    def __exit__(self, kind, value, trace) -> None:
        """Leaving a `with` block by an exception abandons the call."""
        if kind is not None:
            self.abandon()

    # -- the end of the call ---------------------------------------------------------------

    def abandon(self) -> str:
        """The call failed: remove what it left and put the file back if the script
        changed it by itself. Returns a sentence when something could not be put back or
        was kept aside."""
        if self._done:
            return ""
        self._done = True
        try:
            return self._abandon()
        finally:
            self._folder.close()

    def _abandon(self) -> str:
        if self._folder.moved():
            # Nothing is done through a folder that is not where it was.
            return self._moved_note()
        self._drop_scratch()
        note = ""
        now = self._folder.stamp(self._name)
        changed = now != self._before
        theirs = changed and self.confined
        if self.existed and self._kept is not None:
            if theirs:
                # The script could not write the file: another program saved it.
                note = (
                    f"{self._name} was saved by another program during the call and was "
                    "left as it is."
                )
                self._drop_kept()
            elif changed:
                # The script, or another program, changed it: that version is kept.
                try:
                    aside = self._aside(self._name) if now is not None else None
                    self._folder.bring(self._kept, self._name)
                    self._kept = None
                    if aside is not None:
                        note = (
                            f"{self._name} changed during the call (by the script or by "
                            f"another program); that version is kept at {aside}, and the "
                            "file as it was is back."
                        )
                except OSError as exc:
                    note = (
                        f"The script changed {self.path} itself and it could not be put "
                        f"back ({exc}); the file as it was is {self._kept}."
                    )
                    self._kept = None
            self._drop_kept()
        elif not self.existed and now is not None:
            if theirs:
                note = f"{self._name} was made by another program during the call and was left."
            else:
                # A file the failed call made: nothing was to be written. It is kept, in
                # case it was not the script's.
                with contextlib.suppress(OSError):
                    aside = self._aside(self._name)
                    note = f"A {self._name} made during the call is kept at {aside}."
        backup = self._folder.stamp(self._backup)
        if backup != self._backup_before and not theirs:
            if self._backup_before is None:
                self._folder.unlink(self._backup)
            elif not note:
                note = f"The script replaced {self._backup}, which could not be put back."
        remove_empty(self.created)
        return note

    def commit(self) -> bool:
        """Put the saved scene in the file's place; the file as it was becomes
        `NAME.blend1`. Returns whether there was a file before. Raises `OSError` when the
        driver saved nothing usable or the swap cannot be made, the file left as it was,
        and `Conflict` when another program saved the file during a confined call."""
        if self._done:
            raise OSError("the call was already ended")
        self._done = True
        try:
            return self._commit()
        finally:
            self._folder.close()

    def _commit(self) -> bool:
        if self._folder.moved():
            note = self._moved_note()
            raise OSError(note)
        saved = self._folder.stamp(self.scratch.name)
        if saved is None:
            self._abandon()
            raise FileNotFoundError("the scene was not saved") from None
        if not self._folder.is_file(self.scratch.name) or saved[1] == 0:
            self._abandon()
            raise OSError("what was saved is not a file")
        now = self._folder.stamp(self._name)
        if now != self._before:
            if self.confined:
                # Another program saved the file: it is left, and the scene this call made
                # is kept beside it under a name of its own.
                side = f"{self.path.stem}.cogito-{secrets.token_hex(3)}.blend"
                try:
                    self._folder.rename(self.scratch.name, side)
                    where = f"the scene this call made is {self.path.with_name(side)}"
                except OSError:
                    self._drop_scratch()
                    where = "the scene this call made could not be kept"
                self._folder.unlink(self.scratch.name + "@")
                self._drop_kept()
                raise Conflict(
                    f"{self._name} was saved by another program during the call, so it was "
                    f"left as it is; {where}"
                )
            if now is not None:
                try:
                    aside = self._aside(self._name)
                    self.note = (
                        f"{self._name} changed during the call (by the script or by another "
                        f"program); that version is kept at {aside}."
                    )
                except OSError:
                    self._abandon()
                    raise
        try:
            if self.existed and self._kept is not None:
                self._folder.bring(self._kept, self._backup)
                self._drop_kept()
            self._folder.rename(self.scratch.name, self._name)
        except OSError:
            self._abandon()
            raise
        self._folder.unlink(self.scratch.name + "@")
        return self.existed
