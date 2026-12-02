"""Notes as the text the model writes, to FL Studio's notes and back.

The text is `lmms`'s (`tools.lmms.score`): `E4:1 [C4 E4 G4]:2 r:1 >0 C2:4`, a beat being
a quarter note and C4 middle C. FL Studio's piano roll calls that key C5: a key here is
its MIDI number, 60 for middle C, which is also the key a sampler plays its sample at as
recorded. So on a sampler channel `x` is a hit of the sample as it is: `x:0.5 r:0.5 x:1`.

Drums are also written as steps, the way FL Studio's step sequencer shows them:
`x...x...x...x...` is sixteen steps of a quarter beat each, `x` a hit, `X` a louder one
and `.` nothing. Steps are stored as FL Studio stores them, with no length, so the
channel rack shows them as its step buttons.
"""

from __future__ import annotations

import re

from cogito.tools.lmms import score

from .project import Note

#: The key a sampler plays its sample at as recorded: middle C.
HIT = 60
_HIT = re.compile(r"(?<![A-Za-z0-9#♯♭])[xX](?=[:\]\s,]|$)")
_STEP_REST = frozenset(".-_")
#: A step is a quarter of a beat.
STEPS_PER_BEAT = 4
#: A step's velocity as FL Studio makes one, and the louder one `X` writes.
VELOCITY = 100
ACCENT = 120
#: Above this a step reads back as `X`.
LOUD = 110
MAX_STEPS = 1024


def parse(text: str, ppq: int, channel: int) -> list[Note]:
    """The notes ``text`` describes, for ``channel``, in a file of ``ppq`` ticks a beat."""
    written = score.parse(_HIT.sub(str(HIT), text), ticks=ppq)
    return [
        Note(note.pos, note.length, note.key + score.MIDI_OFFSET, min(note.volume, 128), channel)
        for note in written
    ]


def grid(text: str) -> list[int | None]:
    """A step grid as one entry a step: a hit's velocity, or None where nothing plays."""
    cells = [cell for cell in text if cell not in " |\t\n"]
    if len(cells) > MAX_STEPS:
        raise score.ScoreError(f"`steps` holds {len(cells)} steps; {MAX_STEPS} at most.")
    hits: list[int | None] = []
    for cell in cells:
        if cell in _STEP_REST:
            hits.append(None)
        elif cell in "xX":
            hits.append(ACCENT if cell == "X" else VELOCITY)
        else:
            raise score.ScoreError(
                f"`steps`: `{cell}` is not a step. Write `x` for a hit, `X` for a louder "
                "one and `.` for none, e.g. `x...x...x...x...`."
            )
    return hits


def steps(text: str, ppq: int, channel: int) -> list[Note]:
    """The hits a step grid describes: one character a step."""
    step = max(1, ppq // STEPS_PER_BEAT)
    return [
        Note(index * step, 0, HIT, velocity, channel)
        for index, velocity in enumerate(grid(text)) if velocity is not None
    ]


def as_steps(notes: list[Note], ppq: int) -> str:
    """``notes`` as a step grid, or "" when they are not steps (a length, a pitch, or a
    place off the grid)."""
    step = max(1, ppq // STEPS_PER_BEAT)
    if not notes or any(n.length or n.key != HIT or n.position % step for n in notes):
        return ""
    last = max(note.position for note in notes) // step
    # Whole bars of sixteen steps, as the step sequencer shows them.
    cells = ["."] * (-(-(last + 1) // 16) * 16)
    for note in notes:
        cells[note.position // step] = "X" if note.velocity > LOUD else "x"
    return "".join(cells)


def write(notes: list[Note], ppq: int, *, sampler: bool = False) -> str:
    """``notes`` as text `parse` reads back."""
    step = max(1, ppq // STEPS_PER_BEAT)
    written = [
        score.Note(
            note.position, note.length or step,
            max(0, min(note.key - score.MIDI_OFFSET, score.KEYS - 1)),
            max(0, min(note.velocity, score.MAX_VOLUME)),
            "x" if sampler and note.key == HIT else "",
        )
        for note in notes
    ]
    return score.write(written, ticks=ppq)
