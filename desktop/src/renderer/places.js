'use strict';

/**
 * The places in the window: the row under the message that names them, and the panel that gives
 * each one its model (the person's choice of 2026-12-24: «En la barra del mensaje»). The row lights
 * the place at work, in its own hue. The panel has the places at the left and, at the right, what
 * the chosen one does and the models it may take.
 *
 * The Architect's model is the main one, the one the core serves: choosing it switches it
 * (`POST /sessions/{id}/model`), and every place without a model of its own follows it. The panel
 * is also what `/roles` and «Configuración» show.
 */

import { COPY, ROLES, swapsLocal, voiceChoices, workingChoices } from './roles-view.js';
import { formatBytes } from './attachments.js';
import { onConfig } from './live-config.js';
import { escapeControlChars } from './sanitize.js';

const ICONS = {
  architect: 'M5 20L12 4l7 16M8 14h8',
  researcher: 'M10.5 4a6.5 6.5 0 1 1 0 13a6.5 6.5 0 0 1 0-13M15.4 15.4L20 20',
  implementer: 'M9 6l-6 6 6 6M15 6l6 6-6 6',
  verifier: 'M5 12.5l4.5 4.5L19 7',
  media: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  image: 'M4 5h16v14H4zM4.5 16.5l5-5.5 4 4.5 2.5-2.5 3.5 3.5M15.2 9.2h.01',
  video: 'M3.5 6.5H15v11H3.5zM15 10.8l5.5-3.3v9L15 13.2',
  model3d: 'M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9',
  audio: 'M9 18V6l10-2v12M9 18a2.5 2.5 0 1 1-5 0a2.5 2.5 0 0 1 5 0M19 16a2.5 2.5 0 1 1-5 0a2.5 2.5 0 0 1 5 0',
  voice: 'M12 4a3 3 0 0 1 3 3v4a3 3 0 0 1-6 0V7a3 3 0 0 1 3-3M6 11a6 6 0 0 0 12 0M12 17v3.5',
};
/** The row's own places; the last opens the five that make files. */
const SEATS = ['architect', 'researcher', 'implementer', 'verifier', 'media'];
const MEDIA = ['image', 'video', 'model3d', 'audio', 'voice'];
/** Longer lists get a search field, and are drawn up to a point. */
const SEARCH_FROM = 7;
const DRAWN = 80;

function el(documentRef, tag, className, text) {
  const node = documentRef.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = escapeControlChars(String(text));
  return node;
}

function icon(documentRef, name) {
  const svg = documentRef.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'seat-icon');
  const path = documentRef.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', ICONS[name]);
  svg.append(path);
  return svg;
}

/** The row under the message. `onOpen(place)`: one was pressed. Returns `{show, work, model}`. */
function mountSeats(target, { onOpen }, documentRef = document) {
  const buttons = new Map();
  for (const seat of SEATS) {
    const button = el(documentRef, 'button', 'seat');
    button.type = 'button';
    button.dataset.seat = seat;
    button.setAttribute('aria-haspopup', 'dialog');
    button.append(icon(documentRef, seat), el(documentRef, 'span', 'seat-name', seat === 'media' ? COPY.media : ROLES[seat]));
    button.addEventListener('click', () => onOpen(seat === 'media' ? MEDIA[0] : seat));
    buttons.set(seat, button);
    target.append(button);
  }
  return {
    show: (shown) => (target.hidden = !shown),
    /** The place at work, or none. */
    work(role) {
      const at = MEDIA.includes(role) ? 'media' : role;
      for (const [seat, button] of buttons) button.classList.toggle('is-working', seat === at);
    },
    /** The main model's name, and whether it answers. */
    model({ label, down } = {}) {
      const button = buttons.get('architect');
      if (label !== undefined) button.title = escapeControlChars(String(label));
      if (down !== undefined) button.classList.toggle('is-down', down);
    },
  };
}

/** «Quedan US$4.20 de US$5.00 por mes en OpenRouter», or that nothing would stop it. */
function ceilingLine(allowance, open, documentRef = document) {
  const node = el(documentRef, 'p', `places-hint${allowance.capped ? '' : ' places-warning'}`, allowance.text);
  if (!allowance.capped && allowance.page && open) {
    const button = el(documentRef, 'button', 'places-link', COPY.setCeiling);
    button.type = 'button';
    button.addEventListener('click', () => open(`key:${allowance.service}`));
    node.append(' ', button);
  }
  return node;
}

/**
 * The panel, in `target`. It follows the configuration while it is on screen. `at`: the place shown
 * first. `isBusy()`: something works, so the main model stays. `onConnect()`: «Conectar servicio».
 * `onRefused(answer)` and `onSwitched(answer)`: how a switch of the main model ended.
 */
function mountPlaces(target, api, { at = 'architect', isBusy = () => false, onConnect = null, onRefused = () => {}, onSwitched = () => {} } = {}, documentRef = document) {
  const root = el(documentRef, 'div', 'places');
  const list = el(documentRef, 'div', 'places-list');
  const side = el(documentRef, 'div', 'places-side');
  root.append(list, side);
  target.append(root);
  let shown = at;
  let media = {};
  let words = '';
  /** The main model being loaded, and what the last choice had to say. */
  let switching = null;
  let said = '';

  async function choose(place, value) {
    said = '';
    const main = place.place === 'architect';
    if (main) {
      switching = value;
      draw();
    }
    // An Architect with a model of its own would hide the main one from then on.
    const asked = !main ? api.roles.assign(place.place, value) : Promise.resolve(place.chosen ? api.roles.assign('architect', '') : null).then(() => api.switchModel(value));
    const answer = await Promise.resolve(asked).catch((error) => ({ error: error.message }));
    switching = null;
    if (answer && answer.error) {
      said = `${COPY.failed} ${main ? '' : answer.error}`.trim();
      if (main) onRefused(answer);
    } else if (main) onSwitched(answer);
    await draw();
  }

  /** The models as rows, one of them chosen; a long list is searched. */
  function choices(options, current, pick, { disabled = false } = {}) {
    const box = el(documentRef, 'div', 'places-options');
    box.setAttribute('role', 'radiogroup');
    box.setAttribute('aria-label', COPY.models);
    const fill = () => {
      const asked = words.toLowerCase().split(/\s+/).filter(Boolean);
      const found = options.filter((o) => asked.every((word) => `${o.label} ${o.value} ${o.sub || ''}`.toLowerCase().includes(word)));
      const first = found.slice(0, DRAWN);
      const chosen = found.find((o) => o.value === current);
      if (chosen && !first.includes(chosen)) first.unshift(chosen);
      box.replaceChildren(
        ...first.map((option) => {
          const row = el(documentRef, 'button', 'places-option');
          row.type = 'button';
          row.dataset.value = option.value;
          row.setAttribute('role', 'radio');
          row.setAttribute('aria-checked', String(option.value === current));
          row.disabled = disabled || switching !== null;
          const text = el(documentRef, 'span', 'places-text');
          text.append(el(documentRef, 'span', 'places-name', option.label));
          if (option.sub) text.append(el(documentRef, 'span', 'places-what', option.sub));
          row.append(text);
          const right = switching === option.value && switching !== null ? COPY.loadingModel : option.price;
          if (right) row.append(el(documentRef, 'span', 'places-price', right));
          row.addEventListener('click', () => option.value !== current && pick(option.value));
          return row;
        }),
      );
      if (!found.length) box.append(el(documentRef, 'p', 'places-hint', COPY.noMatch));
    };
    fill();
    if (options.length < SEARCH_FROM) return [box];
    const field = el(documentRef, 'input', 'places-search');
    field.type = 'search';
    field.placeholder = COPY.search;
    field.setAttribute('aria-label', COPY.search);
    field.value = words;
    field.addEventListener('input', () => {
      words = field.value;
      fill();
    });
    return [field, box];
  }

  /** A voice list, short and grouped by language. */
  function picker(groups, current) {
    const select = el(documentRef, 'select', 'places-select');
    for (const { group, options } of groups) {
      const parent = group ? el(documentRef, 'optgroup') : select;
      if (group) parent.label = group;
      for (const option of options) {
        const node = el(documentRef, 'option', '', option.label);
        node.value = option.value;
        parent.append(node);
      }
      if (group) select.append(parent);
    }
    select.value = current;
    if (select.value !== current) select.value = '';
    return select;
  }

  /** What is being downloaded: component id -> percent, or its failure. */
  const downloads = new Map();
  /** A line that offers a download a place needs, and follows it. */
  function installLine({ id, size_bytes: size }, text) {
    const line = el(documentRef, 'div', 'places-install');
    const state = downloads.get(id);
    const said = el(documentRef, 'span', 'places-note', text(formatBytes(size)));
    line.append(said);
    if (state && !state.failed) {
      said.textContent = COPY.installing(state.part);
      return line;
    }
    if (state) said.textContent = COPY.installFailed;
    const button = el(documentRef, 'button', 'places-listen', COPY.installGo);
    button.type = 'button';
    button.addEventListener('click', async () => {
      downloads.set(id, { part: 0 });
      draw();
      const answer = await Promise.resolve(api.components.install(id)).catch((error) => ({ error: error.message }));
      if (answer && answer.error) {
        downloads.set(id, { failed: true });
        draw();
      }
    });
    line.append(button);
    return line;
  }

  /** «Que Cogito te hable y te escuche», and what listening still needs. */
  function talkRow(held) {
    const row = el(documentRef, 'div', 'places-talk');
    const label = el(documentRef, 'label', 'places-check');
    const box = el(documentRef, 'input');
    box.type = 'checkbox';
    box.checked = held.talk === true;
    box.dataset.voice = 'talk';
    box.addEventListener('change', async () => {
      await Promise.resolve(api.roles.talk(box.checked)).catch(() => null);
      draw();
    });
    label.append(box, el(documentRef, 'span', 'places-name', COPY.talk));
    row.append(label, el(documentRef, 'span', 'places-what', held.price && /US\$/.test(held.price) ? `${COPY.talkWhat} ${COPY.talkCharged}` : COPY.talkWhat));
    if (held.talk && held.listening) row.append(installLine(held.listening, COPY.listenMissing));
    return row;
  }

  /** The voice row's own choices: which of the model's voices, how fast, and hearing it. */
  function voiceRow(held) {
    const row = el(documentRef, 'div', 'places-voice');
    if (!held.voices.length && !held.speed) return row;
    const note = el(documentRef, 'span', 'places-note');
    let speed = held.at || 1;
    const keep = async () => {
      const answer = await Promise.resolve(api.roles.chooseVoice(names ? names.value : '', speed)).catch((error) => ({ error: error.message }));
      if (answer && answer.error) note.textContent = `${COPY.failed} ${answer.error}`;
    };
    let names = null;
    if (held.voices.length) {
      const groups = voiceChoices(held.voices);
      names = picker([{ group: '', options: [{ value: '', label: COPY.voiceUsual }] }, ...groups], held.chosen || '');
      names.dataset.voice = 'name';
      names.setAttribute('aria-label', COPY.voice);
      names.addEventListener('change', keep);
      row.append(names);
    }
    if (held.speed) {
      const slider = el(documentRef, 'input', 'places-speed');
      const said = el(documentRef, 'span', 'places-what', `${speed}×`);
      Object.assign(slider, { type: 'range', min: held.speed[0], max: Math.min(held.speed[1], 2), step: 0.05, value: speed });
      slider.setAttribute('aria-label', COPY.speed);
      slider.addEventListener('input', () => {
        speed = Number(slider.value);
        said.textContent = `${speed}×`;
      });
      slider.addEventListener('change', keep);
      row.append(slider, said);
    }
    const listen = el(documentRef, 'button', 'places-listen', COPY.listen(held.price));
    listen.type = 'button';
    listen.addEventListener('click', async () => {
      listen.disabled = true;
      listen.textContent = COPY.listening;
      note.textContent = '';
      const answer = await Promise.resolve(api.roles.sample(names ? names.value : '', speed)).catch((error) => ({ error: error.message }));
      try {
        if (!answer || answer.error) throw new Error((answer && answer.error) || '');
        await hear(answer.audio);
      } catch (error) {
        note.textContent = `${COPY.voiceFailed} ${error.message}`;
      }
      listen.disabled = false;
      listen.textContent = COPY.listen(held.price);
    });
    row.append(listen);
    if (held.languages && held.languages.length) row.append(el(documentRef, 'span', 'places-what', COPY.languages(held.languages)));
    row.append(note);
    return row;
  }

  let playing = null;
  /** Decoded and played here: the page's policy loads no media address. */
  async function hear(audio) {
    const context = new (documentRef.defaultView.AudioContext)();
    const bytes = Uint8Array.from(atob(audio), (c) => c.charCodeAt(0));
    const buffer = await context.decodeAudioData(bytes.buffer);
    if (playing) playing.stop();
    playing = context.createBufferSource();
    playing.buffer = buffer;
    playing.connect(context.destination);
    playing.onended = () => context.close();
    playing.start();
  }

  function mediaSide(place) {
    const kind = place.place;
    if (!place.available) return [...(COPY.usual[kind] ? choices([{ value: '', label: COPY.usual[kind] }], '', () => {}) : []), el(documentRef, 'p', 'places-note', COPY.mediaNeedsKey[kind])];
    const known = media[kind];
    if (!known) {
      Promise.resolve(api.roles.media(kind)).catch(() => null).then((answer) => {
        media[kind] = answer && !answer.error ? answer : { failed: true };
        if (root.isConnected) draw();
      });
    }
    const options = known && known.models ? known.models.map((m) => ({ value: m.id, label: m.label, price: m.price })) : [];
    if (place.model && !options.some((o) => o.value === place.model.id)) options.unshift({ value: place.model.id, label: place.model.label });
    options.unshift({ value: '', label: COPY.usual[kind] || COPY.none });
    const note = !known ? COPY.mediaLoading : known.failed ? COPY.mediaFailed : '';
    return [...choices(options, place.chosen || '', (value) => choose(place, value)), ...(note ? [el(documentRef, 'p', 'places-note', note)] : [])];
  }

  function workSide(place, catalog) {
    const main = place.place === 'architect';
    const current = main ? (place.model && place.chosen ? place.model.id : (catalog && catalog.active) || '') : place.chosen || '';
    const busy = main && isBusy();
    const rows = choices(workingChoices(catalog, place.place), current, (value) => choose(place, value), { disabled: busy });
    if (busy) rows.push(el(documentRef, 'p', 'places-note', COPY.busy));
    return rows;
  }

  function placeRow(place, catalog, locals) {
    const row = el(documentRef, 'button', 'places-row');
    row.type = 'button';
    row.dataset.place = place.place;
    row.setAttribute('aria-pressed', String(place.place === shown));
    const main = ((catalog && catalog.groups) || []).flatMap((g) => g.models).find((m) => m.id === catalog.active);
    const model = place.model || (place.media ? null : main);
    const text = el(documentRef, 'span', 'places-text');
    text.append(el(documentRef, 'span', 'places-name', ROLES[place.place]), el(documentRef, 'span', 'places-what', model ? model.label : COPY.usual[place.place] || COPY.none));
    row.append(icon(documentRef, place.place), text);
    if (model && !place.media) row.append(el(documentRef, 'span', 'places-price', locals.has(model.id) ? COPY.local : COPY.api));
    if (place.problem) row.classList.add('has-problem');
    row.addEventListener('click', () => {
      if (shown === place.place) return;
      shown = place.place;
      words = '';
      said = '';
      draw();
    });
    return row;
  }

  let drawing = 0;
  async function draw() {
    drawing += 1;
    const mine = drawing;
    const [view, catalog] = await Promise.all([api.roles.get(), api.models()].map((asked) => Promise.resolve(asked).catch(() => null)));
    if (mine !== drawing || !view || !view.places) return;
    const place = view.places.find((one) => one.place === shown) || view.places[0];
    const speaks = place.place === 'voice' && place.model && !place.problem;
    const held = speaks ? await Promise.resolve(api.roles.voice()).catch(() => null) : null;
    if (mine !== drawing) return;
    const locals = new Set((((catalog && catalog.groups) || []).find((g) => g.origin === 'local') || { models: [] }).models.map((m) => m.id));
    const rows = [];
    for (const one of view.places) {
      if (one.media && !rows.some((row) => row.className === 'places-heading')) rows.push(el(documentRef, 'h3', 'places-heading', COPY.media));
      rows.push(placeRow(one, catalog, locals));
    }
    const panel = [el(documentRef, 'p', 'places-does', COPY.what[place.place])];
    const problem = place.problem ? (place.media ? COPY.mediaProblem : COPY.problems[place.problem] || COPY.problems.other) : '';
    if (problem) panel.push(el(documentRef, 'p', 'places-note is-bad', problem));
    panel.push(...(place.media ? mediaSide(place) : workSide(place, catalog)));
    if (said) panel.push(el(documentRef, 'p', 'places-note is-bad', said));
    if (place.allowance) panel.push(ceilingLine(place.allowance, api.connect && api.connect.openLink, documentRef));
    if (place.install) panel.push(installLine(place.install, COPY.install));
    if (held && held.voices) panel.push(...(place.install ? [] : [voiceRow(held)]), talkRow(held));
    if (!place.media && swapsLocal(view.places, catalog)) panel.push(el(documentRef, 'p', 'places-hint places-warning', COPY.oneCard));
    if (onConnect) {
      const connect = el(documentRef, 'button', 'places-listen places-connect', COPY.connect);
      connect.type = 'button';
      connect.addEventListener('click', () => onConnect());
      panel.push(connect);
    }
    // What the person is using is not taken from under them.
    const active = root.contains(documentRef.activeElement) ? documentRef.activeElement : null;
    if (active && active.matches('select:open')) return;
    const scrolled = side.querySelector('.places-options')?.scrollTop || 0;
    list.replaceChildren(...rows);
    side.replaceChildren(...panel);
    const options = side.querySelector('.places-options');
    if (options) options.scrollTop = scrolled;
    if (!active) return;
    if (active.classList.contains('places-search')) {
      const field = side.querySelector('.places-search');
      if (field) {
        field.focus();
        field.setSelectionRange(field.value.length, field.value.length);
      }
    } else if (active.dataset.place) list.querySelector(`[data-place="${active.dataset.place}"]`)?.focus();
    else if (active.dataset.value !== undefined) [...side.querySelectorAll('.places-option')].find((row) => row.dataset.value === active.dataset.value)?.focus();
  }

  const stop = onConfig(['roles', 'models', 'keys'], (areas) => {
    if (!root.isConnected) return stop();
    // Only a key changes what there is to choose; the lists stay for the rest.
    if (!areas || areas.includes('keys')) media = {};
    return draw();
  });
  const DOWNLOAD = { component_install_progress: 1, component_installed: 1, component_install_failed: 1 };
  if (api.onEvent) {
    api.onEvent((event) => {
      if (!event || !DOWNLOAD[event.type] || !downloads.has(event.id) || !root.isConnected) return;
      const before = downloads.get(event.id).part;
      if (event.type === 'component_installed') downloads.delete(event.id);
      else if (event.type === 'component_install_failed') downloads.set(event.id, { failed: true });
      else downloads.set(event.id, { part: Math.min(99, Math.round((event.downloaded / event.total) * 100)) });
      if ((downloads.get(event.id) || {}).part !== before) draw();
    });
  }
  draw();
  return { draw };
}

export { mountPlaces, mountSeats };
