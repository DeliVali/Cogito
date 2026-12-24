'use strict';

/**
 * The card of what `generate` makes (the canvas's «Archivos generados», chosen by the person
 * on 2026-12-24): pictures, video, a 3D model, sound or speech, with who made it, what it
 * cost and what the key has left. While it is made the card counts the seconds and carries
 * «Detener»; afterwards it says where the file is and offers another version with its price.
 *
 * It holds as little as it can, because a local model wants the machine (figures in
 * CONTRIBUTING.md): files are read from disk by the page (`cogito-file:`) and never copied
 * into it; a video shows its first frame and is loaded when it is played; a sound is loaded
 * when it is played; a 3D model is a picture until it is touched, and one at a time is open.
 * What leaves the screen stops and is let go. Nothing plays by itself (WCAG 1.4.2), a
 * position is moved with the mouse or the keys (W3C's media player guide), and turning a
 * model has a button besides dragging (WCAG 2.5.7).
 */

import { openModel } from './glb.js';

const COPY = {
  making: 'Generando…',
  stop: 'Detener',
  stopping: 'Deteniendo…',
  stopped: 'Generación detenida',
  failed: 'No se generó',
  again: (price) => (price ? `Regenerar, ${price}` : 'Regenerar'),
  another: (name) => `Genera otra versión de ${name}`,
  busy: 'Disponible cuando termine la respuesta',
  left: (amount) => `Disponible: ${amount}`,
  saved: (name) => `Guardado en ${name}`,
  open: (name) => `Abrir ${name}`,
  picture: 'Imagen generada',
  play: (what) => `Reproducir ${what}`,
  pause: (what) => `Pausar ${what}`,
  position: (what) => `Posición del ${what}`,
  what: { video: 'video', audio: 'audio', voice: 'audio' },
  model: 'Modelo 3D. Se gira arrastrando, con las flechas o con «Cambiar vista».',
  view: 'Cambiar vista',
  mesh: 'Ver malla',
  solid: 'Ver sólido',
  unseen: 'Vista previa no disponible',
};
const KINDS = { image: 'Imágenes', video: 'Video', model3d: '3D', audio: 'Audio', voice: 'Voz' };
const ICONS = {
  play: ['M7 4.5l12 7.5-12 7.5z', true],
  pause: ['M7 5h3.6v14H7zM13.4 5H17v14h-3.6z', true],
  again: ['M19 12a7 7 0 1 1-2.2-5.1M19 4v4.5h-4.5'],
  view: ['M20.5 12c0 2-3.8 3.700-8.500 3.700S3.500 14 3.500 12 7.300 8.300 12 8.300M12 3.500v17M9.500 5.800l2.500 2.500-2.500 2.500'],
  mesh: ['M12 3l8 4.500v9L12 21l-8-4.500v-9zM4 7.500l8 4.500 8-4.500M12 12v9'],
};
/** A sound larger than this shows its bar without its shape: reading it whole costs memory. */
const MOST_DRAWN = 15 * 1024 * 1024;
const BARS = 64;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const [shape, solid] = ICONS[name];
  if (solid) svg.setAttribute('class', 'made-solid');
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', shape);
  svg.append(path);
  return svg;
}

function iconButton(name, label, act) {
  const button = el('button', 'made-icon');
  button.type = 'button';
  button.append(icon(name));
  button.title = label;
  button.setAttribute('aria-label', label);
  button.addEventListener('click', act);
  return button;
}

const label = (button, text) => {
  button.title = text;
  button.setAttribute('aria-label', text);
};
const urlOf = (rel) => `cogito-file://project/${rel.split('/').map(encodeURIComponent).join('/')}`;
const clock = (seconds) => {
  const whole = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
};

// -- what is on the screen ---------------------------------------------------------------------

let watcher = null;
const watched = new WeakMap();
/** `enter` and `leave` as `node` comes into the window and goes out of it. */
function whileSeen(node, enter, leave) {
  watcher =
    watcher ||
    new IntersectionObserver((entries) => {
      for (const { target, isIntersecting } of entries) watched.get(target)?.[isIntersecting ? 'enter' : 'leave']();
    });
  watched.set(node, { enter, leave });
  watcher.observe(node);
}

/** The one thing playing or open, as what lets it go. */
let letGo = null;
function takeOver(release) {
  const before = letGo;
  letGo = null;
  if (before && before !== release) before();
  letGo = release;
}
/** Stops whatever a card plays or keeps open: the window went to another session. */
function quietMade() {
  takeOver(null);
}

// -- each kind ----------------------------------------------------------------------------------

function pictures(files, asked, openFile) {
  const one = (rel) => {
    const frame = el('div', 'made-frame');
    const button = el('button', 'made-open');
    button.type = 'button';
    label(button, COPY.open(rel));
    const img = el('img');
    img.loading = 'lazy';
    img.decoding = 'async';
    img.alt = asked || COPY.picture;
    // The frame is square until the picture says its shape, so the thread moves once at most.
    img.addEventListener('load', () => {
      if (files.length === 1) frame.style.aspectRatio = `${img.naturalWidth} / ${img.naturalHeight}`;
    });
    img.src = urlOf(rel);
    button.append(img);
    button.addEventListener('click', () => openFile(rel));
    frame.append(button);
    return frame;
  };
  if (files.length === 1) return one(files[0]);
  const grid = el('div', 'made-grid');
  grid.append(...files.map(one));
  return grid;
}

/** The bar that shows and moves the position of what `player` plays. */
function positionBar(kind) {
  const range = el('input', 'made-range');
  Object.assign(range, { type: 'range', min: '0', max: '1', step: '0.1', value: '0' });
  range.setAttribute('aria-label', COPY.position(COPY.what[kind]));
  const time = el('span', 'made-time', '0:00');
  let length = 0;
  const show = (at) => {
    range.value = String(at);
    range.setAttribute('aria-valuetext', `${clock(at)} de ${clock(length)}`);
    time.textContent = length ? `${clock(at)} / ${clock(length)}` : clock(at);
  };
  return {
    range,
    time,
    show,
    long(seconds) {
      if (!Number.isFinite(seconds) || seconds <= 0) return;
      length = seconds;
      range.max = String(seconds);
      show(Number(range.value));
    },
  };
}

/** Plays `rel` with a media element that exists only while it is used. `bar` keeps the
 * position between two uses. */
function playerOf(kind, rel, bar, { started = () => {}, changed = () => {}, ended = () => {}, moved = () => {} }) {
  let media = null;
  let at = 0;
  const release = () => {
    if (!media) return;
    const old = media;
    media = null;
    old.pause();
    old.removeAttribute('src');
    old.load();
    if (letGo === release) letGo = null;
    changed(false);
    ended(old);
  };
  const play = () => {
    if (media) {
      if (media.paused) media.play().catch(release);
      else media.pause();
      return;
    }
    takeOver(release);
    media = document.createElement(kind === 'video' ? 'video' : 'audio');
    const mine = media;
    media.preload = 'auto';
    media.playsInline = true;
    media.src = urlOf(rel);
    media.addEventListener('loadedmetadata', () => {
      bar.long(mine.duration);
      if (at > 0 && at < mine.duration - 0.2) mine.currentTime = at;
    });
    media.addEventListener('play', () => changed(true));
    media.addEventListener('pause', () => changed(false));
    media.addEventListener('timeupdate', () => {
      if (media !== mine) return;
      at = mine.currentTime;
      bar.show(at);
      moved(at);
    });
    media.addEventListener('ended', () => {
      at = 0;
      bar.show(0);
      moved(0);
      release();
    });
    media.addEventListener('error', release);
    started(media);
    media.play().catch(release);
  };
  bar.range.addEventListener('input', () => {
    at = Number(bar.range.value);
    if (media) media.currentTime = at;
    bar.show(at);
    moved(at);
  });
  return { play, release };
}

function moving(rel) {
  const holder = el('div');
  const frame = el('div', 'made-frame made-frame--video');
  const still = el('canvas');
  const button = el('button', 'made-play');
  button.type = 'button';
  const disc = el('span', 'made-disc');
  disc.append(icon('play'));
  button.append(disc);
  label(button, COPY.play(COPY.what.video));
  frame.append(still, button);
  const bar = positionBar('video');
  const row = el('div', 'made-row');
  row.append(bar.range, bar.time);
  holder.append(frame, row);

  /** The first frame, drawn once; the video is let go right after. */
  let drawn = false;
  const first = () => {
    if (drawn) return;
    drawn = true;
    const video = document.createElement('video');
    video.muted = true;
    video.preload = 'auto';
    const done = () => {
      video.removeAttribute('src');
      video.load();
    };
    video.addEventListener('loadeddata', () => {
      bar.long(video.duration);
      const width = Math.min(1040, video.videoWidth || 520);
      still.width = width;
      still.height = Math.round((width * (video.videoHeight || 9)) / (video.videoWidth || 16));
      still.getContext('2d').drawImage(video, 0, 0, still.width, still.height);
      done();
    });
    video.addEventListener('error', () => {
      if (video.getAttribute('src')) disc.replaceChildren(icon('play'));
    });
    video.src = urlOf(rel);
  };
  const player = playerOf('video', rel, bar, {
    started: (media) => {
      still.hidden = true;
      frame.prepend(media);
    },
    changed: (on) => {
      disc.hidden = on;
      label(button, (on ? COPY.pause : COPY.play)(COPY.what.video));
    },
    ended: (media) => {
      media.remove();
      still.hidden = false;
    },
  });
  button.addEventListener('click', player.play);
  whileSeen(frame, first, player.release);
  return holder;
}

/** The shape of a sound, as the loudest sample of each of `BARS` pieces, and its length. */
async function shapeOf(rel) {
  const answer = await fetch(urlOf(rel));
  if (!answer.ok || Number(answer.headers.get('content-length')) > MOST_DRAWN) return null;
  // At 8 kHz a minute of it takes 2 MB instead of 20; it is dropped as soon as it is measured.
  const sound = await new OfflineAudioContext(1, 1, 8000).decodeAudioData(await answer.arrayBuffer());
  const samples = sound.getChannelData(0);
  const step = Math.max(1, Math.floor(samples.length / BARS));
  const loudest = Array.from({ length: BARS }, (_, bar) => {
    let most = 0;
    for (let i = bar * step; i < (bar + 1) * step && i < samples.length; i += 4) most = Math.max(most, Math.abs(samples[i]));
    return most;
  });
  const top = Math.max(...loudest) || 1;
  return { seconds: sound.duration, bars: loudest.map((value) => value / top) };
}

function heard(rel, kind) {
  const row = el('div', 'made-row');
  const button = iconButton('play', COPY.play(COPY.what[kind]), () => player.play());
  const wave = el('div', 'made-wave');
  const bar = positionBar(kind);
  const canvas = el('canvas');
  wave.append(bar.range, canvas);
  row.append(button, wave, bar.time);
  let bars = new Array(BARS).fill(0.12);
  let painted = -1;
  const paint = (at, again = false) => {
    const until = Math.round((at / (Number(bar.range.max) || 1)) * BARS);
    if (until === painted && !again) return;
    painted = until;
    const scale = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.max(1, Math.round(wave.clientWidth * scale));
    canvas.height = Math.round(32 * scale);
    const pen = canvas.getContext('2d');
    const style = getComputedStyle(wave);
    const [quiet, played] = [style.color, style.getPropertyValue('--accent').trim() || style.color];
    const each = canvas.width / BARS;
    bars.forEach((value, index) => {
      const high = Math.max(2 * scale, value * canvas.height);
      pen.globalAlpha = index < until ? 1 : 0.6;
      pen.fillStyle = index < until ? played : quiet;
      pen.fillRect(index * each, (canvas.height - high) / 2, Math.max(1, each * 0.6), high);
    });
  };
  const player = playerOf(kind, rel, bar, {
    changed: (on) => {
      button.replaceChildren(icon(on ? 'pause' : 'play'));
      label(button, (on ? COPY.pause : COPY.play)(COPY.what[kind]));
    },
    moved: (at) => paint(at),
  });
  let read = false;
  whileSeen(
    row,
    () => {
      paint(Number(bar.range.value), true);
      if (read) return;
      read = true;
      shapeOf(rel).then(
        (shape) => {
          if (!shape) return;
          bars = shape.bars;
          bar.long(shape.seconds);
          paint(0, true);
        },
        () => {},
      );
    },
    player.release,
  );
  return row;
}

function solid(rel, tools) {
  const frame = el('div', 'made-frame made-frame--model3d');
  const still = el('canvas');
  still.tabIndex = 0;
  still.setAttribute('role', 'img');
  still.setAttribute('aria-label', COPY.model);
  frame.append(still);
  let open = null;
  let live = null;
  let lines = false;

  const read = async (canvas) => openModel(canvas, await (await fetch(urlOf(rel))).arrayBuffer());
  const keep = (canvas) => {
    still.width = canvas.width;
    still.height = canvas.height;
    still.getContext('2d').drawImage(canvas, 0, 0);
  };
  const close = () => {
    if (!live) return;
    keep(live);
    open.close();
    live.remove();
    [open, live] = [null, null];
    if (letGo === close) letGo = null;
  };
  /** Opens the model for turning; one at a time holds the graphics card. */
  let opening = null;
  const awake = () => {
    if (open) return Promise.resolve(open);
    opening =
      opening ||
      (async () => {
        const canvas = el('canvas');
        frame.append(canvas);
        try {
          const model = await read(canvas);
          takeOver(close);
          [open, live] = [model, canvas];
          if (lines) model.mesh(true);
          return model;
        } catch (error) {
          canvas.remove();
          throw error;
        } finally {
          opening = null;
        }
      })();
    return opening;
  };
  const act = (what) => awake().then(what, () => {});

  /** The model's picture, drawn once; the graphics card is given back right after. */
  let drawn = false;
  const first = async () => {
    if (drawn) return;
    drawn = true;
    const canvas = el('canvas');
    frame.append(canvas);
    try {
      const model = await read(canvas);
      keep(canvas);
      model.close();
      for (const tool of tools) tool.hidden = false;
    } catch {
      frame.replaceChildren(el('span', 'made-facts', COPY.unseen));
      frame.style.height = '90px';
    }
    canvas.remove();
  };
  let from = null;
  frame.addEventListener('pointerdown', (event) => {
    from = [event.clientX, event.clientY];
    frame.setPointerCapture(event.pointerId);
    act(() => {});
  });
  frame.addEventListener('pointermove', (event) => {
    if (!from || !open) return;
    open.turn((event.clientX - from[0]) * 0.01, (event.clientY - from[1]) * 0.01);
    from = [event.clientX, event.clientY];
  });
  for (const name of ['pointerup', 'pointercancel']) frame.addEventListener(name, () => (from = null));
  still.addEventListener('keydown', (event) => {
    const step = { ArrowLeft: [-0.2, 0], ArrowRight: [0.2, 0], ArrowUp: [0, -0.2], ArrowDown: [0, 0.2] }[event.key];
    if (!step) return;
    event.preventDefault();
    act((model) => model.turn(...step));
  });
  const [view, mesh] = tools;
  view.addEventListener('click', () => act((model) => model.next()));
  mesh.addEventListener('click', () => {
    lines = !lines;
    mesh.setAttribute('aria-pressed', String(lines));
    label(mesh, lines ? COPY.solid : COPY.mesh);
    act((model) => model.mesh(lines));
  });
  whileSeen(frame, first, close);
  return frame;
}

// -- the card -----------------------------------------------------------------------------------

/** What is left on the key, in a few words, or its warning when nothing would stop it. */
function leftOf(allowance) {
  if (!allowance || !allowance.capped || typeof allowance.left !== 'number') return '';
  const amount = allowance.unit === 'USD' ? `US$${allowance.left.toFixed(2)}` : `${Math.round(allowance.left)} créditos`;
  return COPY.left(amount);
}

/**
 * The card for one call. `event`: the core's ``generation`` event with stage ``start``, or a
 * reopened call's ``made`` detail as `{place, model, price, text, files, stage: 'end'}`.
 * `openFile(rel)` shows a picture in the viewer, `reveal(rel)` its folder, `stop(callId)`,
 * `again(callId)`, `ask(text)` for one the core no longer remembers, and `busy()`, whether a turn
 * runs. The node carries `made(event)` for the events that follow.
 */
function buildMadeCard(event, { openFile, reveal, stop, again, ask, busy = () => false }) {
  const { place, call_id: callId } = event;
  const card = el('section', 'made');
  card.setAttribute('aria-label', KINDS[place] || place);
  card.dataset.place = place;
  const body = el('div');
  const foot = el('div', 'made-foot');
  card.append(body, foot);
  let facts = { ...event };
  let ticking = null;
  const estimate = event.price;

  const settle = () => {
    clearInterval(ticking);
    ticking = null;
  };

  function whileMaking() {
    const began = Date.now();
    const frame = el('div', `made-frame made-frame--${place}`);
    if (place === 'model3d') frame.style.height = '160px';
    const said = el('span', 'made-busy');
    const status = el('span');
    status.setAttribute('role', 'status');
    status.textContent = COPY.making;
    const seconds = el('span');
    seconds.setAttribute('aria-hidden', 'true');
    said.append(status, seconds);
    frame.append(said);
    body.replaceChildren(frame);
    ticking = setInterval(() => {
      if (card.isConnected) seconds.textContent = ` ${Math.round((Date.now() - began) / 1000)} s`;
    }, 1000);
    const button = el('button', 'role-button', COPY.stop);
    button.type = 'button';
    button.addEventListener('click', () => {
      button.disabled = true;
      button.textContent = COPY.stopping;
      stop(callId);
    });
    writeFoot([button]);
  }

  function writeFoot(actions, state = '') {
    const words = [facts.model, state || facts.price, leftOf(facts.allowance)].filter(Boolean).join(' · ');
    foot.replaceChildren(el('span', 'made-facts', words), ...actions);
    if (facts.allowance && !facts.allowance.capped && facts.allowance.text) foot.append(el('p', 'made-warning', facts.allowance.text));
  }

  function anotherButton() {
    const price = estimate && estimate !== 'gratis' ? estimate : '';
    const button = iconButton('again', COPY.again(price), async () => {
      if (busy()) {
        label(button, COPY.busy);
        return;
      }
      button.disabled = true;
      const answer = await Promise.resolve(again(callId)).catch(() => null);
      button.disabled = false;
      // Made before the app was opened again: the order is in the conversation, not here.
      if (answer && answer.error && facts.files && facts.files.length) ask(COPY.another(facts.files[0]));
    });
    button.addEventListener('pointerenter', () => label(button, busy() ? COPY.busy : COPY.again(price)));
    return [button];
  }

  function show() {
    settle();
    const { files } = facts;
    const actions = [];
    card.classList.toggle('made--single', place === 'image' && files.length === 1);
    if (place === 'image') body.replaceChildren(pictures(files, facts.text, openFile));
    else if (place === 'video') body.replaceChildren(moving(files[0]));
    else if (place === 'model3d') {
      const tools = [iconButton('view', COPY.view, () => {}), iconButton('mesh', COPY.mesh, () => {})];
      for (const tool of tools) tool.hidden = true;
      tools[1].setAttribute('aria-pressed', 'false');
      actions.push(...tools);
      body.replaceChildren(solid(files[0], tools));
    } else body.replaceChildren(...files.map((rel) => heard(rel, place)));
    writeFoot([...actions, ...anotherButton()]);
    const saved = el('button', 'made-saved', COPY.saved(files.length > 1 ? files[0].replace(/\/[^/]*$/, '') : files[0]));
    saved.type = 'button';
    saved.addEventListener('click', () => reveal(files[0]));
    foot.append(saved);
  }

  card.made = (next) => {
    facts = { ...facts, ...next, text: next.text || facts.text };
    if (next.stage === 'start') whileMaking();
    else if (next.stage === 'end' && facts.files && facts.files.length) show();
    else if (next.stage === 'part') {
      // The ones that are ready, over the count of the ones still being made.
      body.replaceChildren(pictures(next.files, facts.text, openFile), body.lastElementChild);
    } else if (next.stage === 'stopped' || next.stage === 'failed') {
      settle();
      body.replaceChildren();
      writeFoot(anotherButton(), COPY[next.stage]);
    }
  };
  card.made(event);
  return card;
}

export { buildMadeCard, quietMade };
