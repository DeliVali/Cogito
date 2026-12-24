"""The voice engine's own process: run by its venv's Python (`config/voice.py`), never
imported by the core, and with nothing of Cogito's in it.

One JSON object per line in, one out. ``{"op": "say", "text", "speaker", "speed", "lang",
"out"}`` writes a WAV and answers ``{"ok": true, "rate", "seconds"}``; ``{"op": "hear",
"wav"}`` answers ``{"ok": true, "text"}``. A model is loaded at its first use and stays until
the process ends, which the core does after a while without work.
"""

import array
import json
import sys
import wave

SPEAK, LISTEN, THREADS = sys.argv[1], sys.argv[2], int(sys.argv[3])
#: Supertonic's own default, 8 steps: 5 is faster and a little rougher.
STEPS = 8
_held = {}


def _speaker():
    import sherpa_onnx as s

    parts = {
        name: f"{SPEAK}/{name}.int8.onnx"
        for name in ("duration_predictor", "text_encoder", "vector_estimator", "vocoder")
    }
    model = s.OfflineTtsSupertonicModelConfig(
        **parts, tts_json=f"{SPEAK}/tts.json", unicode_indexer=f"{SPEAK}/unicode_indexer.bin",
        voice_style=f"{SPEAK}/voice.bin",
    )
    return s.OfflineTts(s.OfflineTtsConfig(
        model=s.OfflineTtsModelConfig(supertonic=model, num_threads=THREADS, provider="cpu")
    ))


def _listener():
    import sherpa_onnx as s

    return s.OfflineRecognizer.from_transducer(
        **{name: f"{LISTEN}/{name}.int8.onnx" for name in ("encoder", "decoder", "joiner")},
        tokens=f"{LISTEN}/tokens.txt", model_type="nemo_transducer", num_threads=THREADS,
    )


def _get(name, make):
    if name not in _held:
        _held[name] = make()
    return _held[name]


def say(asked):
    import sherpa_onnx as s

    how = s.GenerationConfig()
    how.sid, how.speed, how.num_steps = asked["speaker"], asked["speed"], STEPS
    how.extra["lang"] = asked["lang"]
    made = _get("speak", _speaker).generate(asked["text"], how)
    if not len(made.samples):
        raise ValueError("nothing in that text can be said")
    samples = array.array("h", (int(max(-1.0, min(1.0, x)) * 32767) for x in made.samples))
    if sys.byteorder == "big":
        samples.byteswap()
    with wave.open(asked["out"], "wb") as file:
        file.setparams((1, 2, made.sample_rate, 0, "NONE", ""))
        file.writeframes(samples.tobytes())
    return {"rate": made.sample_rate, "seconds": len(samples) / made.sample_rate}


def hear(asked):
    with wave.open(asked["wav"]) as file:
        if file.getnchannels() != 1 or file.getsampwidth() != 2:
            raise ValueError("one channel of 16 bits is expected")
        rate = file.getframerate()
        samples = array.array("h", file.readframes(file.getnframes()))
    if sys.byteorder == "big":
        samples.byteswap()
    listener = _get("listen", _listener)
    stream = listener.create_stream()
    stream.accept_waveform(rate, [x / 32768 for x in samples])
    listener.decode_stream(stream)
    return {"text": stream.result.text.strip()}


def main():
    for line in sys.stdin:
        try:
            asked = json.loads(line)
            answer = {"ok": True, **{"say": say, "hear": hear}[asked["op"]](asked)}
        except Exception as exc:  # told to the core, which decides
            answer = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()
