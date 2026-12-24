'use strict';

/**
 * The roles in the window: the line that says who works, the plan's card, the Verifier's
 * verdict with its commit, and the panel that gives each place a model. Used live by chat.js,
 * for a reopened thread by render-history.js, by `/roles` and by «Herramientas y permisos».
 */

import { COPY, ROLES, auditModel, looking, swapsLocal, voiceChoices, workingChoices } from './roles-view.js';
import { formatBytes } from './attachments.js';
import { onConfig } from './live-config.js';
import { renderProse } from './markdown.js';
import { escapeControlChars } from './sanitize.js';

function el(documentRef, tag, className, text) {
  const node = documentRef.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = escapeControlChars(String(text));
  return node;
}

/** «Implementador · GLM 5.2», with room for what it does now. */
function buildRoleLine({ role, model }, documentRef = document) {
  const node = el(documentRef, 'div', 'role-line');
  node.dataset.role = role;
  node.append(el(documentRef, 'span', 'role-name', ROLES[role] || role));
  if (model) node.append(el(documentRef, 'span', 'role-model', model));
  const now = el(documentRef, 'span', 'role-now');
  node.append(now);
  node.now = (text) => {
    now.textContent = escapeControlChars(String(text || ''));
  };
  node.look = (event) => node.now(looking(event));
  return node;
}

/** «Investigación» or «Desarrollo»: how the Architect took the message. */
function buildModeTag(mode, documentRef = document) {
  return el(documentRef, 'span', 'role-mode', COPY.mode[mode] || mode);
}

function buildPlanCard(plan, { open = false } = {}, documentRef = document) {
  if (!plan) return el(documentRef, 'div', 'role-line role-line--quiet', COPY.planAgain);
  const card = el(documentRef, 'details', 'role-card');
  card.open = open;
  const summary = el(documentRef, 'summary', 'role-card-head');
  summary.append(el(documentRef, 'span', 'role-card-title', COPY.plan), el(documentRef, 'span', 'role-card-text', plan.problem));
  card.append(summary);
  const body = el(documentRef, 'div', 'role-card-body');
  const part = (title, node) => body.append(el(documentRef, 'div', 'role-card-label', title), node);
  const list = (texts, className) => {
    const node = el(documentRef, 'ol', className);
    for (const text of texts) node.append(el(documentRef, 'li', '', text));
    return node;
  };
  if (plan.constraints && plan.constraints.length) part(COPY.constraints, list(plan.constraints, 'role-list'));
  if (plan.design) {
    const design = el(documentRef, 'div', 'answer-text');
    renderProse(design, plan.design, documentRef);
    part(COPY.design, design);
  }
  if (plan.checks && plan.checks.length) part(COPY.checks, list(plan.checks, 'role-list role-list--code'));
  card.append(body);
  return card;
}

/** `commit(message)` and `fix()` are given only while they can be done (the live card of the
 * last turn); a reopened thread's card only says what happened. */
function buildAuditCard(event, { commit = null, fix = null } = {}, documentRef = document) {
  const model = auditModel(event);
  const card = el(documentRef, 'details', `role-card role-card--${model.tone}`);
  card.open = model.open;
  const summary = el(documentRef, 'summary', 'role-card-head');
  summary.append(el(documentRef, 'span', 'role-card-title', model.title), el(documentRef, 'span', 'role-card-text', model.facts.join(' · ')));
  card.append(summary);
  const body = el(documentRef, 'div', 'role-card-body');
  if (model.failures.length) {
    const list = el(documentRef, 'ol', 'role-list');
    for (const text of model.failures) list.append(el(documentRef, 'li', '', text));
    body.append(list);
  }
  for (const check of event.checks || []) {
    body.append(el(documentRef, 'div', 'role-check', `${check.ok === true ? '✓' : check.ok === false ? '✕' : '○'} ${check.command}`));
  }
  for (const file of event.files || []) body.append(el(documentRef, 'div', 'role-check', file));
  card.append(body);
  if (!commit && !fix) return card;
  const holder = el(documentRef, 'div', 'role-verdict');
  const actions = el(documentRef, 'div', 'role-actions');
  holder.append(card, actions);
  if (commit && event.approved === true && (event.files || []).length) {
    const message = el(documentRef, 'input', 'role-commit-message');
    message.type = 'text';
    message.value = event.commit || '';
    message.placeholder = COPY.commitMessage;
    message.setAttribute('aria-label', COPY.commitMessage);
    const button = el(documentRef, 'button', 'role-button', COPY.commit);
    button.type = 'button';
    const said = el(documentRef, 'span', 'role-said');
    const enable = () => {
      button.disabled = !message.value.trim();
    };
    message.addEventListener('input', enable);
    message.addEventListener('keydown', (key) => {
      if (key.key === 'Enter' && !button.disabled) button.click();
    });
    button.addEventListener('click', async () => {
      button.disabled = true;
      said.textContent = COPY.committing;
      const answer = await Promise.resolve(commit(message.value.trim())).catch(() => null);
      if (answer && answer.ok) {
        actions.replaceChildren(el(documentRef, 'span', 'role-said', COPY.committed(answer.commit)));
        return;
      }
      said.textContent = COPY.commitProblems[answer && answer.problem] || COPY.failed;
      said.title = (answer && answer.log) || '';
      enable();
    });
    enable();
    actions.append(message, button, said);
  } else if (fix && event.approved === false && !event.returned) {
    const button = el(documentRef, 'button', 'role-button', COPY.fix);
    button.type = 'button';
    button.addEventListener('click', () => {
      actions.remove();
      fix();
    });
    actions.append(button);
  } else actions.remove();
  return holder;
}

/** The places' panel, in `target`. It follows the configuration while it is on screen. */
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

/** What a place makes now, with its price and what the key has left; the same line says what
 * it cost once it is made. */
function buildMakingLine(event, documentRef = document) {
  const node = buildRoleLine({ role: event.place, model: event.model }, documentRef);
  node.classList.add('role-line--making');
  node.querySelector('.role-name').textContent = COPY.kinds[event.place] || event.place;
  node.made = (next) => {
    const left = next.allowance ? next.allowance.text : '';
    node.now([next.stage === 'start' ? COPY.makingNow : '', next.price, left].filter(Boolean).join(' · '));
  };
  node.made(event);
  return node;
}

function mountPlaces(target, api, documentRef = document) {
  const root = el(documentRef, 'div', 'places');
  target.append(root);
  let media = {};

  async function choose(place, value, note) {
    const answer = await Promise.resolve(api.roles.assign(place, value)).catch((error) => ({ error: error.message }));
    if (answer && answer.error) note.textContent = `${COPY.failed} ${answer.error}`;
    else await draw();
  }

  function picker(place, groups, current) {
    const select = el(documentRef, 'select', 'places-select');
    select.setAttribute('aria-label', ROLES[place]);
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
      names = picker('voice', [{ group: '', options: [{ value: '', label: COPY.voiceUsual }] }, ...groups], held.chosen || '');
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

  let drawing = 0;
  async function draw() {
    drawing += 1;
    const mine = drawing;
    const [view, catalog] = await Promise.all([api.roles.get(), api.models()].map((asked) => Promise.resolve(asked).catch(() => null)));
    if (mine !== drawing || !view || !view.places) return;
    const speaks = view.places.find((place) => place.place === 'voice' && place.model && !place.problem);
    const held = speaks ? await Promise.resolve(api.roles.voice()).catch(() => null) : null;
    if (mine !== drawing) return;
    const served = ((catalog && catalog.groups) || []).flatMap((g) => g.models).find((m) => m.id === catalog.active);
    const rows = [el(documentRef, 'p', 'places-hint', COPY.hint)];
    let making = false;
    for (const place of view.places) {
      if (place.media && !making) {
        making = true;
        rows.push(el(documentRef, 'h3', 'places-heading', COPY.media), el(documentRef, 'p', 'places-hint', COPY.mediaHint));
      }
      const row = el(documentRef, 'div', 'places-row');
      row.dataset.place = place.place;
      const text = el(documentRef, 'span', 'places-text');
      const note = el(documentRef, 'span', 'places-note');
      text.append(el(documentRef, 'span', 'places-name', ROLES[place.place]), el(documentRef, 'span', 'places-what', COPY.what[place.place]), note);
      if (place.problem) note.textContent = place.media ? COPY.mediaProblem : COPY.problems[place.problem] || COPY.problems.other;
      row.append(text);
      if (place.media) {
        const kind = place.place;
        const known = media[kind];
        const options = known && known.models ? known.models.map((m) => ({ value: m.id, label: m.price ? `${m.label} · ${m.price}` : m.label })) : [];
        if (place.model && !options.some((o) => o.value === place.model.id)) options.unshift({ value: place.model.id, label: place.model.label });
        const select = picker(kind, [{ group: '', options: [{ value: '', label: COPY.usual[kind] || COPY.none }, ...options] }], place.chosen);
        select.addEventListener('change', () => choose(kind, select.value, note));
        if (!place.available) {
          select.disabled = true;
          note.textContent = COPY.mediaNeedsKey[kind];
        } else if (!known) {
          note.textContent = COPY.mediaLoading;
          Promise.resolve(api.roles.media(kind)).catch(() => null).then((answer) => {
            media[kind] = answer && !answer.error ? answer : { failed: true };
            if (root.isConnected) draw();
          });
        } else if (known.failed) note.textContent = COPY.mediaFailed;
        row.append(select);
      } else {
        const select = picker(place.place, workingChoices(catalog, served && served.label), place.chosen);
        select.addEventListener('change', () => choose(place.place, select.value, note));
        row.append(select);
      }
      rows.push(row);
      if (place.allowance) rows.push(ceilingLine(place.allowance, api.connect && api.connect.openLink));
      if (place.install) rows.push(installLine(place.install, COPY.install));
      if (place === speaks && held && held.voices) rows.push(...(place.install ? [] : [voiceRow(held)]), talkRow(held));
    }
    if (swapsLocal(view.places, catalog)) rows.push(el(documentRef, 'p', 'places-hint places-warning', COPY.oneCard));
    // The list open under the pointer must not be replaced by a redraw.
    if (root.contains(documentRef.activeElement) && documentRef.activeElement.matches('select:open')) return;
    const focused = root.contains(documentRef.activeElement) ? documentRef.activeElement.closest('.places-row') : null;
    root.replaceChildren(...rows);
    if (focused) root.querySelector(`[data-place="${focused.dataset.place}"] select`)?.focus();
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

export { buildAuditCard, buildModeTag, buildPlanCard, buildMakingLine, buildRoleLine, mountPlaces };
