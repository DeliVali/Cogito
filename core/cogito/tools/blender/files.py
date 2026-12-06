"""The project's .blend around a call that changes it.

A call's script runs with the project folder writable, so nothing here trusts a name
inside it that the script could have reached first. Before the call the file as it was is
put out of the script's reach, in Cogito's cache; the driver saves the changed scene under
a name made for this call; after the call the scene is swapped in and the file as it was
becomes `NAME.blend1`, or, when the call failed, whatever it left is removed and the file
is put back if the script changed it by itself.

Found by a review that ran the tool against a script written to break these rules
(2026-12-01): a symlink planted at the backup's temporary name made the core overwrite a
file outside the project, and a script that saved the file itself left a failed call with
a changed file.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import stat
from pathlib import Path


def stamp(path: Path) -> tuple[int, int, int] | None:
    """What tells one state of a file from another, without following a link."""
    try:
        status = os.lstat(path)
    except OSError:
        return None
    return status.st_mtime_ns, status.st_size, status.st_ino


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


class Change:
    """One call that may change the file at ``path``."""

    def __init__(self, path: Path, cache: Path) -> None:
        self.path = path
        self.existed = path.is_file()
        self._before = stamp(path)
        self._backup_before = stamp(backup_of(path))
        self.created = make_parents(path.parent)
        #: Where the driver saves the changed scene: beside the file, so paths inside it
        #: that are relative to the file stay right; ending in .blend, which Blender
        #: insists on; and under a name no earlier call or script could know.
        self.scratch = path.with_name(f".{path.stem}.{secrets.token_hex(6)}.cogito-tmp.blend")
        #: The file as it was, where the script cannot reach it.
        self._kept: Path | None = None
        if self.existed:
            held = cache / "held"
            held.mkdir(parents=True, exist_ok=True)
            kept = held / f"{secrets.token_hex(8)}.blend"
            try:
                # A second name for the same bytes: nothing is copied.
                os.link(path, kept)
            except OSError:
                shutil.copy2(path, kept)
            self._kept = kept

    def abandon(self) -> str:
        """The call failed: remove what it left and put the file back if the script
        changed it by itself. Returns a sentence when something could not be put back."""
        note = ""
        with contextlib.suppress(OSError):
            os.unlink(self.scratch)
        if self.existed and self._kept is not None:
            if stamp(self.path) != self._before:
                # The script saved or replaced the file itself.
                try:
                    place(self._kept, self.path)
                except OSError as exc:
                    note = (
                        f"The script changed {self.path} itself and it could not be put "
                        f"back ({exc}); the file as it was is {self._kept}."
                    )
                    self._kept = None
            if self._kept is not None:
                with contextlib.suppress(OSError):
                    os.unlink(self._kept)
        elif not self.existed and stamp(self.path) is not None:
            # A file the failed call made by itself: nothing was to be written.
            with contextlib.suppress(OSError):
                os.unlink(self.path)
        backup = backup_of(self.path)
        if stamp(backup) != self._backup_before:
            if self._backup_before is None:
                with contextlib.suppress(OSError):
                    os.unlink(backup)
            elif not note:
                note = f"The script replaced {backup.name}, which could not be put back."
        remove_empty(self.created)
        return note

    def commit(self) -> bool:
        """Put the saved scene in the file's place; the file as it was becomes
        `NAME.blend1`. Returns whether there was a file before. Raises `OSError` when the
        driver saved nothing usable or the swap cannot be made, the file left as it was."""
        try:
            saved = os.lstat(self.scratch)
        except OSError:
            self.abandon()
            raise FileNotFoundError("the scene was not saved") from None
        if not stat.S_ISREG(saved.st_mode) or saved.st_size == 0:
            self.abandon()
            raise OSError("what was saved is not a file")
        try:
            if self.existed and self._kept is not None:
                place(self._kept, backup_of(self.path))
                self._kept = None
            os.replace(self.scratch, self.path)
        except OSError:
            self.abandon()
            raise
        return self.existed
