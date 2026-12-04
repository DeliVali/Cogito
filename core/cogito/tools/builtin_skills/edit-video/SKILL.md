---
name: edit-video
description: Use when the person asks to edit a video with OpenShot — cut or trim a clip or a recording, join clips, remove the silences or a part, add a title, text, music, a fade or a transition, speed it up or slow it down, make a vertical short or reel, or export an mp4. En español, con OpenShot — edita o editar un video, recorta o corta un clip o una grabación, une o junta clips, quita los silencios o una parte, ponle un título, texto, música, un fundido o una transición, acelera o pon en cámara lenta, haz un short o un reel vertical, exporta o renderiza el video.
---

# Editing video with `video`

You cannot watch or hear. `study` measures a file (where ffmpeg is installed), `look`
shows frames with their times, and `read` gives the timeline as text. Work so that those
three tell you when something is wrong, and ask the person early.

## 1. Know the footage before cutting

For each file the person gave: `study` it (its length, where the picture cuts, where it
is silent), then `look` at it with `source` to see what is in it. To see a part closer,
give `start` and `end`; for one moment, `at`. If the tool has no `study` action, ffmpeg is
not installed: `look` at the file and ask the person for the seconds of the parts and the
silences to cut. Say in a few lines what you will make: which part of which file, in what
order, how long. For a vague request ("make it shorter"), choose a plan, say it in one
line, and go.

## 2. Start the project in one edit

One `edit` with `file.import` for each file (give each an `as`),
`project.profile.set` with `from_file` the main file and `create_custom: true`, and a
`clip.add` for each part, on track 1, one after the other: a clip's `position` is where
the one before it ends (its position plus its `end` minus its `start`). Then read what
the edit returns: every clip's id and seconds. From then on use those ids.

## 3. Change one thing per call

Each `edit` is one undo step, and `undo` takes it back whole.

- Take parts out: `{"method": "cut", "ranges": [[10, 17], [30, 32]]}` in timeline
  seconds; what came after moves earlier. For the silences `study` found in a clip's
  file: `{"method": "cut", "clip": ID, "ranges": [...], "margin": 0.15}`, with the
  seconds as `study` (or the person) gave them. To keep only some parts: `keep` instead
  of `ranges`.
- A title: `text.add` on a track above the picture, with `position`, `duration` and
  `place`. Read its id from the result and fade it with `clip.fade`.
- A fade from black or to black: `clip.fade` with `fade_in` or `fade_out`. A crossfade:
  put the second clip on the track above, starting before the first one ends, and give
  it a `fade_in` as long as the overlap.
- Music: `clip.add` the audio file on a track of its own with `volume` 0.2 to 0.3 under
  speech, and `clip.fade` with `property: "volume"` at its end. To mute a clip's own
  sound: `clip.set` with `volume: 0`.
- Speed: `clip.speed` with `mode: "forward"` and `factor` 2 for twice as fast, 0.5 for
  half; the clip gets shorter or longer, so read the timeline after.
- A vertical short: `project.profile.set` with a 1080x1920 profile (`help` with
  `profiles vertical`), then `clip.set` each clip with `scale: 0` to fill the frame, or
  `scale_x`, `scale_y`, `location_x` and `location_y` to frame it yourself.
- Looks and effects: `clip.look` for the editor's presets (`help looks`), or
  `effect.add` and `effect.set` (`help effects`, then `help` with `effect NAME`).

When OpenShot refuses a step it says which one and why, and nothing is applied: fix that
step and send them all again. `help` with a command's name says how it is written.

## 4. Look at milestones, then hand it over

`look` after the rough cut and before exporting, not after every edit. Check the frame
on each side of a cut with `at`. Then `export`, say in a few lines what the video is
(its length, what is in it, where the file is), and ask the person to watch it and say
what to change. `open` shows them the project in OpenShot.

## 5. Working in the person's OpenShot

Once the project is open in OpenShot, your edits happen in that window: the person
watches each change and can undo it with Ctrl+Z. They edit there too, so `read` before
you change something; an edit to a project that changed since you read it is refused and
shows you the timeline as it is.

## What this is good at

Cutting, joining, trimming, titles, fades, music, speed, simple looks and exports, on
footage whose parts can be told by time, by a picture cut or by silence. It cannot tell
what is said or which take is better: ask the person for the seconds, or show them
frames and let them choose.
