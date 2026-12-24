'use strict';

/**
 * The window's speakers and microphone, for the voice tools (`core/cogito/tools/voice.py`):
 * the core sends a `voice_command` on a session's stream and this answers it. `play` a sound
 * and answer when it ends; `record` until the person stops talking; `stop`, on «Detener».
 * What is recorded goes to the core on this computer and is kept nowhere.
 */

/** What a recording is sent as: 16 kHz, one channel, 16 bits. */
const RATE = 16_000;
/** Quiet for this long after the person spoke ends the recording. */
const PAUSE_S = 1.2;
/** How much louder than the room a voice is, and the least that counts as one. */
const ABOVE_ROOM = 3;
const LEAST = 0.008;

/** Sound chunks as a WAV file's bytes. */
function wavOf(chunks) {
  const length = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  const view = new DataView(new ArrayBuffer(44 + length * 2));
  const text = (at, value) => [...value].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  text(0, 'RIFF');
  view.setUint32(4, 36 + length * 2, true);
  text(8, 'WAVEfmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, RATE, true);
  view.setUint32(28, RATE * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, 'data');
  view.setUint32(40, length * 2, true);
  let at = 44;
  for (const chunk of chunks) {
    for (const sample of chunk) {
      view.setInt16(at, Math.max(-1, Math.min(1, sample)) * 0x7fff, true);
      at += 2;
    }
  }
  return new Uint8Array(view.buffer);
}

function base64Of(bytes) {
  let text = '';
  for (let at = 0; at < bytes.length; at += 0x8000) text += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  return btoa(text);
}

/**
 * When a recording ends, told each chunk's loudness: `{spoke, over}`. The room's own noise is
 * learned from what is heard before the person speaks.
 */
function createPauseFinder(chunkSeconds, maxSeconds) {
  let room = null;
  let quiet = 0;
  let spoke = false;
  let seconds = 0;
  return (loudness) => {
    seconds += chunkSeconds;
    const talking = loudness > Math.max(LEAST, (room === null ? 0 : room) * ABOVE_ROOM);
    if (talking) {
      spoke = true;
      quiet = 0;
    } else {
      quiet += chunkSeconds;
      room = room === null ? loudness : room * 0.9 + loudness * 0.1;
    }
    return { spoke, over: seconds >= maxSeconds || (spoke && quiet >= PAUSE_S) };
  };
}

function createVoiceIo({ answer, view = window, say = () => {} }) {
  /** What «Detener» ends: one sound or one recording at a time. */
  let end = null;

  async function play({ audio }) {
    const context = new view.AudioContext();
    try {
      const bytes = Uint8Array.from(atob(audio), (c) => c.charCodeAt(0));
      const buffer = await context.decodeAudioData(bytes.buffer);
      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(context.destination);
      await new Promise((resolve) => {
        source.onended = resolve;
        end = () => source.stop();
        source.start();
      });
    } finally {
      end = null;
      context.close();
    }
    return {};
  }

  async function record({ max_seconds: maxSeconds = 30 }) {
    let stream;
    try {
      stream = await view.navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } });
    } catch (error) {
      throw Object.assign(new Error(error.message), { kind: 'no_microphone' });
    }
    const context = new view.AudioContext({ sampleRate: RATE });
    const chunks = [];
    try {
      const source = context.createMediaStreamSource(stream);
      const taker = context.createScriptProcessor(2048, 1, 1);
      const heard = createPauseFinder(2048 / RATE, maxSeconds);
      let spoke = false;
      say(true);
      await new Promise((resolve) => {
        end = resolve;
        taker.onaudioprocess = (event) => {
          const samples = event.inputBuffer.getChannelData(0).slice();
          chunks.push(samples);
          const now = heard(Math.sqrt(samples.reduce((sum, x) => sum + x * x, 0) / samples.length));
          spoke = now.spoke;
          // Before the person speaks only the last second matters.
          if (!spoke && chunks.length > RATE / 2048) chunks.shift();
          if (now.over) resolve();
        };
        source.connect(taker);
        taker.connect(context.destination);
      });
      return { audio: spoke ? base64Of(wavOf(chunks)) : '' };
    } finally {
      end = null;
      say(false);
      for (const track of stream.getTracks()) track.stop();
      context.close();
    }
  }

  /** Takes a core event; whether it was one of these. */
  return function handle(event) {
    if (!event || event.type !== 'voice_command') return false;
    if (event.op === 'stop') {
      if (end) end();
      return true;
    }
    const act = event.op === 'play' ? play : event.op === 'record' ? record : null;
    Promise.resolve()
      .then(() => {
        if (!act) throw new Error(`unknown operation ${event.op}`);
        return act(event.args || {});
      })
      .then(
        (result) => ({ ok: true, result }),
        (error) => ({ ok: false, kind: error.kind || 'failed', error: String(error.message || 'failed').slice(0, 500) }),
      )
      .then((body) => answer(event.session, event.id, body));
    return true;
  };
}

export { createPauseFinder, createVoiceIo, wavOf };
