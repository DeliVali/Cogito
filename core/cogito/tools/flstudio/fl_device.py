# name=Cogito
"""Cogito's side of the live link, run by FL Studio itself.

This file is not part of Cogito's own program: `live.install_script` copies it into FL
Studio's settings (`Settings/Hardware/Cogito/device_Cogito.py`), where FL Studio loads it
as a MIDI controller script in its own Python. It answers requests Cogito leaves as files
in the `link` folder beside it:

    link/in-ID.json    {"id": ID, "ops": [{"op": "state"}, ...]}
    link/out-ID.json   {"id": ID, "results": [{"ok": ...} or {"error": "..."}]}

What FL Studio 2026.2's Python gave a script on 2026-12-02 (Python 3.12.1, tried in a Wine
prefix) decides the shape of this file:

- A socket cannot be created, and a thread never runs between FL Studio's calls, so there
  is no server here.
- A script opens files only inside its own folder, named as FL Studio names that folder
  (on its `C:` drive): the same folder through another drive is refused, and so is every
  other place. Removing and renaming a file are refused everywhere. So a reply is written
  in place, Cogito removes both files, and this script remembers what it answered.
- FL Studio calls nothing by itself while it sits idle. A MIDI message to the device this
  script is set on calls `OnMidiMsg`: Cogito writes a request, then sends controller 119.
- The working directory is this folder while the script loads and FL Studio's own folder
  later, so the folder is read once, here.

Only the operations below exist. Nothing here runs text as code.
"""

import json
import os
import time

import arrangement
import channels
import general
import midi
import mixer
import patterns
import playlist
import plugins
import transport
import ui

#: Which copy of this file FL Studio loaded: Cogito writes it when it installs the file,
#: and reads it back to tell a copy an older Cogito left running.
BUILD = "@@BUILD@@"
#: The folder requests and replies go through: FL Studio loads a script from inside the
#: script's own folder, the one place it lets the script open files.
LINK = os.path.join(os.getcwd(), "link")
#: The controller number that says a request is waiting.
TRIGGER = 119
_MAX_REQUESTS = 8
_MAX_LISTED = 200
#: A request older than this was left by a call that gave up: it is not run.
_STALE_SECONDS = 30.0
#: The requests answered, newest last: this script cannot remove one, so it remembers.
_answered = []
_REMEMBERED = 200


# -- FL Studio's callbacks -------------------------------------------------------------


def OnInit():
    _write("hello.json", _about())


def OnDeInit():
    _write("hello.json", {"build": BUILD, "closed": time.time()})


def OnProjectLoad(status):
    _write("hello.json", _about())


def OnMidiMsg(event):
    if getattr(event, "midiId", None) != midi.MIDI_CONTROLCHANGE or event.data1 != TRIGGER:
        return
    event.handled = True
    _serve()


# -- requests --------------------------------------------------------------------------


def _write(name, value):
    # In one write: Cogito reads again when it finds half of it.
    text = json.dumps(value)
    try:
        with open(os.path.join(LINK, name), "w", encoding="utf-8") as handle:
            handle.write(text)
    except Exception as exc:
        # FL Studio shows this in View > Script output.
        print(f"Cogito link: {name} could not be written: {exc!r}")


def _about():
    return {
        "build": BUILD, "program": ui.getVersion(), "api": general.getVersion(),
        "title": general.getProjectTitle(), "time": time.time(),
    }


def _serve():
    try:
        names = sorted(n for n in os.listdir(LINK) if n.startswith("in-") and n.endswith(".json"))
    except Exception:
        return
    waiting = [name for name in names if name[3:-5] not in _answered]
    for name in waiting[:_MAX_REQUESTS]:
        identifier = name[3:-5]
        path = os.path.join(LINK, name)
        try:
            if time.time() - os.path.getmtime(path) > _STALE_SECONDS:
                continue
            with open(path, encoding="utf-8") as handle:
                request = json.load(handle)
        except Exception:
            continue
        _answered.append(identifier)
        del _answered[:-_REMEMBERED]
        ops = request.get("ops") if isinstance(request, dict) else None
        results = []
        for op in ops if isinstance(ops, list) else []:
            result = _run(op)
            results.append(result)
            if "error" in result:
                # What follows was written for a project in which this had worked.
                break
        _write(f"out-{identifier}.json", {"id": identifier, "results": results})


def _run(op):
    try:
        if not isinstance(op, dict):
            return {"error": f"an operation is an object, not {op!r}"}
        name = op.get("op")
        handler = _OPS.get(name) if isinstance(name, str) else None
        if handler is None:
            return {"error": f"unknown operation {name!r}"}
        return {"ok": handler(op)}
    except _Refused as exc:
        return {"error": str(exc)}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


class _Refused(Exception):
    """What is wrong with a request, worded for the model."""


# -- finding things --------------------------------------------------------------------
#
# The model counts as FL Studio shows: channels and patterns from 1, mixer tracks from 0
# (the master), effect slots from 1, steps from 0.


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _channel(op, key="channel"):
    asked = op.get(key)
    count = channels.channelCount()
    if _whole(asked):
        if 1 <= asked <= count:
            return asked - 1
        raise _Refused(f"there is no channel {asked}; the rack has {count}")
    wanted = str(asked or "").strip().lower()
    for index in range(count):
        if channels.getChannelName(index).strip().lower() == wanted:
            return index
    if wanted.isdigit() and 1 <= int(wanted) <= count:
        return int(wanted) - 1
    names = ", ".join(channels.getChannelName(i) for i in range(min(count, 40)))
    raise _Refused("there is no channel `{}`. Channels: {}".format(asked, names or "none"))


def _used_patterns():
    found = []
    for number in range(1, patterns.patternMax() + 1):
        if not patterns.isPatternDefault(number):
            found.append(number)
            if len(found) >= min(_MAX_LISTED, patterns.patternCount()):
                break
    return found


def _pattern(op, key="pattern"):
    asked = op.get(key)
    if asked in (None, ""):
        return patterns.patternNumber()
    if _whole(asked):
        if 1 <= asked <= patterns.patternMax():
            return asked
        raise _Refused(f"patterns are numbered from 1 to {patterns.patternMax()}")
    wanted = str(asked).strip().lower()
    used = _used_patterns()
    for number in used:
        if patterns.getPatternName(number).strip().lower() == wanted:
            return number
    if wanted.isdigit() and 1 <= int(wanted) <= patterns.patternMax():
        return int(wanted)
    names = ", ".join(patterns.getPatternName(n) for n in used[:40])
    raise _Refused("there is no pattern `{}`. Patterns: {}".format(asked, names or "none"))


def _tracks():
    # The last one is FL Studio's "current" track, which follows the selection.
    return max(1, mixer.trackCount() - 1)


def _track(op, key="track"):
    asked = op.get(key)
    count = _tracks()
    if _whole(asked):
        if 0 <= asked < count:
            return asked
        raise _Refused(f"mixer tracks are numbered from 0 (the master) to {count - 1}")
    wanted = str(asked if asked is not None else "").strip().lower()
    if wanted == "master":
        return 0
    if wanted.isdigit() and int(wanted) < count:
        return int(wanted)
    for index in range(count):
        if mixer.getTrackName(index).strip().lower() == wanted:
            return index
    raise _Refused(
        f"there is no mixer track `{asked}`: give its number (0 is the master, 1 the first "
        "insert) or its name"
    )


def _plugin(op):
    """Where a plugin is: a channel's own, or one of a mixer track's ten effect slots."""
    if op.get("channel") not in (None, ""):
        index, slot = _channel(op), -1
        if not plugins.isValid(index, slot):
            raise _Refused(
                f"channel `{channels.getChannelName(index)}` plays a sample, not a plugin: "
                "it has no parameters to list or set"
            )
        return index, slot
    index, slot = _track(op), _slot(op.get("slot", 1))
    if not plugins.isValid(index, slot):
        raise _Refused(f"mixer track {index} has no effect in slot {slot + 1}")
    return index, slot


def _slot(asked):
    if not _whole(asked) or not 1 <= asked <= _SLOTS:
        raise _Refused(f"effect slots are numbered from 1 to {_SLOTS}")
    return asked - 1


def _unit(value, low=0.0, high=1.0):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise _Refused(f"{value!r} is not a number") from None
    if not low <= number <= high:
        raise _Refused(f"{value} is outside {low:g} to {high:g}")
    return number


def _color(value):
    if not _whole(value) or not 0 <= value <= 0xFFFFFF:
        raise _Refused("a colour is a number from 0 to 0xFFFFFF (0xRRGGBB)")
    return value


def _finite(value, digits=1):
    """A figure of FL Studio's, or None for the minus infinity it gives a closed fader."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return round(number, digits)


def _trial():
    return str(ui.getVersion()).strip().lower().startswith("trial")


# -- reading ---------------------------------------------------------------------------

_SLOTS = 10
_MAX_MARKERS = 100
_KINDS = {
    midi.CT_Sampler: "sampler", midi.CT_GenPlug: "plugin", midi.CT_Layer: "layer",
    midi.CT_AudioClip: "audio clip", midi.CT_AutoClip: "automation clip",
}


def _plugin_name(index, slot=-1):
    try:
        return plugins.getPluginName(index, slot) if plugins.isValid(index, slot) else ""
    except Exception:
        return ""


def _ping(op):
    about = _about()
    about["changed"] = general.getChangedFlag()
    return about


def _channel_row(index):
    return {
        "number": index + 1, "name": channels.getChannelName(index),
        "kind": _KINDS.get(channels.getChannelType(index), "channel"),
        "plugin": _plugin_name(index),
        "volume": round(channels.getChannelVolume(index), 4),
        "db": _finite(channels.getChannelVolume(index, 1)),
        "pan": round(channels.getChannelPan(index), 3),
        "muted": bool(channels.isChannelMuted(index)),
        "solo": bool(channels.isChannelSolo(index)),
        "mixer": channels.getTargetFxTrack(index),
    }


def _effects(index):
    return [
        {"slot": slot + 1, "name": _plugin_name(index, slot)}
        for slot in range(_SLOTS) if plugins.isValid(index, slot)
    ]


def _track_row(index):
    return {
        "track": index, "name": mixer.getTrackName(index),
        "volume": round(mixer.getTrackVolume(index), 4),
        "db": _finite(mixer.getTrackVolume(index, 1)),
        "pan": round(mixer.getTrackPan(index), 3),
        "muted": bool(mixer.isTrackMuted(index)), "solo": bool(mixer.isTrackSolo(index)),
        "effects": _effects(index),
    }


def _plain(row):
    """A mixer track nobody has touched: FL Studio has over a hundred of them."""
    return (
        row["name"] == f"Insert {row['track']}" and abs(row["volume"] - 0.8) < 0.001
        and row["pan"] == 0 and not row["muted"] and not row["effects"]
    )


def _markers():
    names = []
    for index in range(_MAX_MARKERS):
        name = arrangement.getMarkerName(index)
        if not name:
            break
        names.append(name)
    return names


def _state(op):
    """The open project. `channels` and `tracks`, when given, name the only ones wanted."""
    count = channels.channelCount()
    wanted = op.get("channels")
    if isinstance(wanted, list):
        shown = [n - 1 for n in wanted if _whole(n) and 1 <= n <= count]
    else:
        shown = list(range(min(count, _MAX_LISTED)))
    rack = [_channel_row(index) for index in shown]
    wanted = op.get("tracks")
    if isinstance(wanted, list):
        tracks = [_track_row(n) for n in wanted if _whole(n) and 0 <= n < _tracks()]
    else:
        routed = set(channels.getTargetFxTrack(index) for index in range(count))
        tracks = []
        for index in range(_tracks()):
            row = _track_row(index)
            if index == 0 or index in routed or not _plain(row):
                tracks.append(row)
            if len(tracks) >= _MAX_LISTED:
                break
    return {
        "program": ui.getVersion(), "trial": _trial(), "title": general.getProjectTitle(),
        "changed": bool(general.getChangedFlag()), "undo": general.getUndoLevelHint(),
        "tempo": mixer.getCurrentTempo() / 1000.0,
        "ppq": general.getRecPPQ(), "bar": general.getRecPPB(),
        "swing": round(channels.getSwing(), 3),
        "playing": bool(transport.isPlaying()), "recording": bool(transport.isRecording()),
        "song_mode": bool(transport.getLoopMode()), "position": transport.getSongPosHint(),
        "length_bars": transport.getSongLength(midi.SONGLENGTH_BARS),
        "pattern": patterns.patternNumber(),
        "patterns": [
            {"number": number, "name": patterns.getPatternName(number),
             "length": patterns.getPatternLength(number)}
            for number in _used_patterns()
        ],
        "channel_count": count, "channels": rack,
        "track_count": _tracks(), "mixer": tracks, "markers": _markers(),
    }


def _track_get(op):
    """One mixer track in full: its equalizer, its effects' mix, where it sends."""
    index = _track(op)
    row = _track_row(index)
    for effect in row["effects"]:
        effect["mix"] = round(mixer.getPluginMixLevel(index, effect["slot"] - 1), 3)
    row["effects_on"] = bool(mixer.isTrackSlotsEnabled(index))
    row["separation"] = round(mixer.getTrackStereoSep(index), 3)
    row["eq"] = [
        {"band": band + 1, "gain_db": _finite(mixer.getEqGain(index, band, 1), 2),
         "freq_hz": _finite(mixer.getEqFrequency(index, band, 1), 0),
         "width": round(mixer.getEqBandwidth(index, band), 3)}
        for band in range(mixer.getEqBandCount())
    ]
    row["sends"] = [
        {"to": dest, "name": mixer.getTrackName(dest),
         "level": round(mixer.getRouteToLevel(index, dest), 4)}
        for dest in range(_tracks())
        if dest != index and mixer.getRouteSendActive(index, dest)
    ]
    return row


def _steps_get(op):
    channel = _channel(op)
    pattern = _pattern(op)
    before = patterns.patternNumber()
    if pattern != before:
        patterns.jumpToPattern(pattern)
    try:
        length = patterns.getPatternLength(pattern)
        # At least the pattern's length: a count asks for steps written past it.
        count = max(16, min(max(int(op.get("count") or 0), length or 16), _MAX_STEPS))
        cells = []
        for step in range(count):
            if channels.getGridBit(channel, step):
                cells.append([
                    step, channels.getCurrentStepParam(channel, step, midi.pPitch),
                    channels.getCurrentStepParam(channel, step, midi.pVelocity),
                ])
    finally:
        if pattern != before:
            patterns.jumpToPattern(before)
    return {
        "channel": channels.getChannelName(channel), "number": channel + 1,
        "pattern": pattern, "name": patterns.getPatternName(pattern),
        "length": length, "count": count, "cells": cells,
    }


def _params_get(op):
    index, slot = _plugin(op)
    words = [word for word in str(op.get("query") or "").lower().split() if word]
    limit = max(1, min(int(op.get("limit") or 40), 200))
    total = plugins.getParamCount(index, slot)
    found = []
    named = 0
    for param in range(total):
        name = plugins.getParamName(param, index, slot)
        if not name:
            continue
        named += 1
        if words and not all(word in name.lower() for word in words):
            continue
        if len(found) < limit:
            found.append({
                "index": param, "name": name,
                "value": round(plugins.getParamValue(param, index, slot), 4),
                "shown": plugins.getParamValueString(param, index, slot),
            })
    return {"plugin": plugins.getPluginName(index, slot), "named": named, "params": found}


# -- changing --------------------------------------------------------------------------
#
# Values come as FL Studio's own: a fader from 0 to 1, a pan from -1 to 1. Cogito turns
# decibels and hertz into them. Some changes show only once this call has returned (a
# mixer track's mute, the transport), so Cogito reads the result in a second request.

_MAX_STEPS = 512


def _safe():
    if not general.safeToEdit():
        raise _Refused("FL Studio is busy and says nothing may be edited right now")


def _tempo(op):
    _safe()
    # The range is `units.TEMPO_RANGE`; this file cannot import it, a lab test compares them.
    bpm = _unit(op.get("bpm"), 10.0, 522.0)
    mixer.setCurrentTempo(int(round(bpm * 1000)))
    return {}


def _signature(op):
    _safe()
    numerator, denominator = op.get("numerator"), op.get("denominator")
    # The rule is `units.valid_signature`; repeated here and compared by a lab test.
    if not _whole(numerator) or not 1 <= numerator <= 16 or denominator not in (2, 4, 8, 16):
        raise _Refused("a time signature is 1 to 16 over 2, 4, 8 or 16")
    general.setNumerator(numerator)
    general.setDenominator(denominator)
    return {}


def _swing(op):
    _safe()
    channels.setSwing(_unit(op.get("amount")))
    return {}


def _set_channel(op):
    _safe()
    index = _channel(op)
    if "volume" in op:
        channels.setChannelVolume(index, _unit(op["volume"]))
    if "pan" in op:
        channels.setChannelPan(index, _unit(op["pan"], -1.0))
    if "mute" in op:
        channels.muteChannel(index, 1 if op["mute"] else 0)
    if "solo" in op:
        channels.soloChannel(index, 1 if op["solo"] else 0)
    if "route" in op:
        channels.setTargetFxTrack(index, _track(op, "route"))
    if "color" in op:
        channels.setChannelColor(index, _color(op["color"]))
    if op.get("select"):
        channels.selectOneChannel(index)
    if op.get("name"):
        channels.setChannelName(index, str(op["name"])[:80])
    return {"channel": index + 1}


def _set_mixer(op):
    _safe()
    index = _track(op)
    if "volume" in op:
        mixer.setTrackVolume(index, _unit(op["volume"]))
    if "pan" in op:
        mixer.setTrackPan(index, _unit(op["pan"], -1.0))
    if "mute" in op:
        mixer.muteTrack(index, 1 if op["mute"] else 0)
    if "solo" in op:
        mixer.soloTrack(index, 1 if op["solo"] else 0)
    if "separation" in op:
        mixer.setTrackStereoSep(index, _unit(op["separation"], -1.0))
    if "effects_on" in op:
        mixer.enableTrackSlots(index, 1 if op["effects_on"] else 0)
    if "color" in op:
        mixer.setTrackColor(index, _color(op["color"]))
    if op.get("name"):
        mixer.setTrackName(index, str(op["name"])[:80])
    for band in op.get("eq") or []:
        number = band.get("band")
        if not _whole(number) or not 1 <= number <= mixer.getEqBandCount():
            raise _Refused(f"a mixer track has equalizer bands 1 to {mixer.getEqBandCount()}")
        if "gain" in band:
            mixer.setEqGain(index, number - 1, _unit(band["gain"]))
        if "freq" in band:
            mixer.setEqFrequency(index, number - 1, _unit(band["freq"]))
        if "width" in band:
            mixer.setEqBandwidth(index, number - 1, _unit(band["width"]))
    for effect in op.get("effects") or []:
        slot = _slot(effect.get("slot"))
        if not plugins.isValid(index, slot):
            raise _Refused(f"mixer track {index} has no effect in slot {slot + 1}")
        if "mix" in effect:
            mixer.setPluginMixLevel(index, slot, _unit(effect["mix"]))
    sends = op.get("sends") or []
    for send in sends:
        dest = _track(send, "to")
        if dest == index:
            raise _Refused("a mixer track cannot send to itself")
        if "on" in send or not mixer.getRouteSendActive(index, dest):
            mixer.setRouteTo(index, dest, 1 if send.get("on", True) else 0)
        if "level" in send and send.get("on", True):
            mixer.setRouteToLevel(index, dest, _unit(send["level"]))
    if sends:
        mixer.afterRoutingChanged()
    return {"track": index}


def _set_pattern(op):
    _safe()
    if str(op.get("pattern", "")).strip().lower() == "new":
        # It selects the first pattern nothing is in, without asking for a name.
        patterns.findFirstNextEmptyPat(midi.FFNEP_DontPromptName)
        number = patterns.patternNumber()
    else:
        number = _pattern(op)
    if op.get("clone"):
        # The copy goes right after the pattern and is selected; later ones move down.
        patterns.clonePattern(number)
        number = patterns.patternNumber()
    if op.get("name"):
        patterns.setPatternName(number, str(op["name"])[:80])
    if "length" in op:
        length = op["length"]
        if not _whole(length) or not 0 <= length <= _MAX_STEPS:
            raise _Refused(f"a pattern's length is 0 (as long as its notes) to {_MAX_STEPS} steps")
        patterns.setPatternLength(number, length)
    if "color" in op:
        patterns.setPatternColor(number, _color(op["color"]))
    if op.get("select"):
        patterns.jumpToPattern(number)
    return {"pattern": number}


def _steps_set(op):
    _safe()
    channel = _channel(op)
    pattern = _pattern(op)
    wanted = {}
    for cell in op.get("cells") or []:
        step = cell[0] if isinstance(cell, list) and cell else None
        if not _whole(step) or not 0 <= step < _MAX_STEPS:
            raise _Refused(f"steps are numbered from 0 to {_MAX_STEPS - 1}")
        wanted[step] = cell
    count = op.get("count") or 16
    if not _whole(count) or not 1 <= count <= _MAX_STEPS:
        raise _Refused(f"`count` is 1 to {_MAX_STEPS} steps")
    count = max(count, max(wanted) + 1 if wanted else 0)
    # FL Studio keeps no undo step for the step sequencer by itself.
    general.saveUndo("Cogito: steps", midi.UF_SS)
    if pattern != patterns.patternNumber():
        patterns.jumpToPattern(pattern)
    for step in range(count):
        on = step in wanted
        if bool(channels.getGridBit(channel, step)) != on:
            channels.setGridBit(channel, step, 1 if on else 0)
        if not on:
            continue
        cell = wanted[step]
        if len(cell) > 1 and cell[1] is not None:
            channels.setStepParameterByIndex(channel, pattern, step, midi.pPitch, int(cell[1]))
        if len(cell) > 2 and cell[2] is not None:
            channels.setStepParameterByIndex(channel, pattern, step, midi.pVelocity, int(cell[2]))
    return {"channel": channel + 1, "pattern": pattern}


def _set_param(op):
    _safe()
    index, slot = _plugin(op)
    asked = op.get("param")
    total = plugins.getParamCount(index, slot)
    param = None
    if _whole(asked):
        param = asked if 0 <= asked < total else None
    else:
        wanted = str(asked or "").strip().lower()
        for candidate in range(total):
            if plugins.getParamName(candidate, index, slot).strip().lower() == wanted:
                param = candidate
                break
    if param is None:
        raise _Refused(f"this plugin has no parameter `{asked}`; list them first")
    plugins.setParamValue(_unit(op.get("value")), param, index, slot)
    return {
        "plugin": plugins.getPluginName(index, slot),
        "param": plugins.getParamName(param, index, slot),
        "value": round(plugins.getParamValue(param, index, slot), 4),
        "shown": plugins.getParamValueString(param, index, slot),
    }


def _set_playlist(op):
    _safe()
    index = op.get("playlist")
    if not _whole(index) or not 1 <= index <= playlist.trackCount():
        raise _Refused(f"playlist tracks are numbered from 1 to {playlist.trackCount()}")
    if "mute" in op:
        playlist.muteTrack(index, 1 if op["mute"] else 0)
    if "solo" in op:
        playlist.soloTrack(index, 1 if op["solo"] else 0)
    if "color" in op:
        playlist.setTrackColor(index, _color(op["color"]))
    if op.get("name"):
        playlist.setTrackName(index, str(op["name"])[:80])
    return {
        "playlist": index, "name": playlist.getTrackName(index),
        "muted": bool(playlist.isTrackMuted(index)), "solo": bool(playlist.isTrackSolo(index)),
    }


def _bar_ticks(op):
    bar = op.get("bar")
    if not _whole(bar) or not 1 <= bar <= 9999:
        raise _Refused("bars count from 1")
    return (bar - 1) * general.getRecPPB()


def _marker(op):
    _safe()
    name = str(op.get("name") or "").strip()[:80]
    if not name:
        raise _Refused("a marker needs a name")
    arrangement.addAutoTimeMarker(_bar_ticks(op), name)
    return {"markers": _markers()}


def _transport(op):
    what = str(op.get("do") or "").strip().lower()
    if what == "play":
        if not transport.isPlaying():
            transport.start()
    elif what == "stop":
        transport.stop()
    elif what == "record":
        transport.record()
    elif what in ("song", "pattern"):
        if bool(transport.getLoopMode()) != (what == "song"):
            transport.setLoopMode()
    elif what:
        raise _Refused("the transport does play, stop, record, song or pattern")
    if op.get("bar") is not None:
        transport.setSongPos(_bar_ticks(op), midi.SONGLENGTH_ABSTICKS)
    return {}


def _undo(op):
    general.undoUp()
    return {}


def _redo(op):
    general.undoDown()
    return {}


def _save(op):
    if _trial():
        # Tried on 2026-12-02: the trial opens its purchase window, then saves a file it
        # will not open again until FL Studio is registered.
        raise _Refused(
            "this FL Studio is a trial, and a project it saves does not open again until "
            "FL Studio is registered, so it is not saved from here. The person saves it "
            "themselves if they want that"
        )
    transport.globalTransport(midi.FPT_Save, 1)
    return {}


def _hint(op):
    ui.setHintMsg(str(op.get("text") or "")[:120])
    return {}


_OPS = {
    "ping": _ping, "state": _state, "track_get": _track_get, "steps_get": _steps_get,
    "params_get": _params_get,
    "tempo": _tempo, "signature": _signature, "swing": _swing, "channel": _set_channel,
    "mixer": _set_mixer, "pattern": _set_pattern, "steps_set": _steps_set,
    "param": _set_param, "playlist": _set_playlist, "marker": _marker,
    "transport": _transport, "undo": _undo, "redo": _redo, "save": _save, "hint": _hint,
}
