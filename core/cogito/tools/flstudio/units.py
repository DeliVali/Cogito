"""FL Studio's knobs in the units a person mixes in, and back.

A script sets a knob as a number from 0 to 1. What each number means was measured on FL
Studio 2026.2 on 2026-12-02, by setting values through the link and reading the figure FL
Studio prints for each (cogito-lab research/2026-12-01-fl-studio, notes/live.md):

- a mixer fader: gain = (20^x - 1) / (20^0.8 - 1), so 0.8 is 0 dB and 1 is +5.6 dB;
- a channel's volume knob: the same law with x scaled by 0.8, so 1 is 0 dB and FL Studio's
  default 0.78 is -5.2 dB;
- an equalizer band's gain: 36 dB across the knob, the middle being 0 dB;
- its frequency: 10 + 159.9 * (101^x - 1) Hz, from 10 Hz to 16 kHz.

Each fits the seven points measured to the digits FL Studio prints. They are used one way
only, to turn what the model asks for into a knob's number: what the tool reports back is
FL Studio's own figure. A send's level has no figure of FL Studio's to read, so it is
given and shown as a percentage of the 0.8 FL Studio starts a send at.
"""

from __future__ import annotations

import math

#: FL Studio's tempo box, in beats a minute. `fl_device.py` runs inside FL Studio and
#: cannot import this, so it repeats the two numbers: a lab test compares them.
TEMPO_RANGE = (10, 522)
#: A time signature's beats a bar, and the note values FL Studio takes under them. Also
#: repeated in `fl_device.py`.
BEATS_PER_BAR = (1, 16)
BEAT_NOTES = (2, 4, 8, 16)


def valid_signature(numerator: int, denominator: int) -> bool:
    """Whether FL Studio takes ``numerator``/``denominator`` as a time signature."""
    return BEATS_PER_BAR[0] <= numerator <= BEATS_PER_BAR[1] and denominator in BEAT_NOTES


#: The fader position that is 0 dB.
UNITY = 0.8
_BASE = 20.0
_SPAN = _BASE**UNITY - 1.0
#: At or under this many decibels a fader is closed.
SILENT_DB = -80.0
#: The top of a mixer fader, and of a channel's volume knob.
MIXER_MAX_DB = 20.0 * math.log10((_BASE - 1.0) / _SPAN)
CHANNEL_MAX_DB = 0.0
EQ_GAIN_DB = 18.0
EQ_LOW_HZ, EQ_HIGH_HZ = 10.0, 16000.0
_EQ_SCALE, _EQ_BASE = 159.9, 101.0


def mixer_fader(db: float) -> float:
    """A mixer fader's position for ``db`` decibels."""
    if db <= SILENT_DB:
        return 0.0
    gain = 10.0 ** (db / 20.0)
    return min(max(math.log(1.0 + gain * _SPAN, _BASE), 0.0), 1.0)


def channel_fader(db: float) -> float:
    """A channel's volume knob for ``db`` decibels."""
    return min(mixer_fader(db) / UNITY, 1.0)


def send_level(percent: float) -> float:
    """A send's level for ``percent`` of the level FL Studio starts a send at."""
    return min(max(percent / 100.0 * UNITY, 0.0), 1.0)


def send_percent(level: float) -> float:
    return level / UNITY * 100.0


def eq_gain(db: float) -> float:
    return min(max(0.5 + db / (2.0 * EQ_GAIN_DB), 0.0), 1.0)


def eq_frequency(hz: float) -> float:
    hz = min(max(hz, EQ_LOW_HZ), EQ_HIGH_HZ)
    return min(max(math.log(1.0 + (hz - EQ_LOW_HZ) / _EQ_SCALE, _EQ_BASE), 0.0), 1.0)
