'use strict';

/**
 * The roles in the window: the line that says who works, the plan's card, the Verifier's
 * verdict with its commit, and the panel that gives each place a model. Used live by chat.js,
 * for a reopened thread by render-history.js, by `/roles` and by «Herramientas y permisos».
 */

import { COPY, ROLES, auditModel, looking, swapsLocal, workingChoices } from './roles-view.js';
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
function mountPlaces(target, api, documentRef = document) {
  const root = el(documentRef, 'div', 'places');
  target.append(root);
  const media = { image: null, video: null };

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

  let drawing = 0;
  async function draw() {
    drawing += 1;
    const mine = drawing;
    const [view, catalog] = await Promise.all([api.roles.get(), api.models()].map((asked) => Promise.resolve(asked).catch(() => null)));
    if (mine !== drawing || !view || !view.places) return;
    const served = ((catalog && catalog.groups) || []).flatMap((g) => g.models).find((m) => m.id === catalog.active);
    const rows = [el(documentRef, 'p', 'places-hint', COPY.hint)];
    for (const place of view.places) {
      const row = el(documentRef, 'div', 'places-row');
      row.dataset.place = place.place;
      const text = el(documentRef, 'span', 'places-text');
      const note = el(documentRef, 'span', 'places-note');
      text.append(el(documentRef, 'span', 'places-name', ROLES[place.place]), el(documentRef, 'span', 'places-what', COPY.what[place.place]), note);
      if (place.problem) note.textContent = COPY.problems[place.problem] || COPY.problems.other;
      row.append(text);
      if (place.media) {
        const kind = place.place;
        const known = media[kind];
        const options = known && known.models ? known.models.map((m) => ({ value: m.id, label: m.price ? `${m.label} · ${m.price}` : m.label })) : [];
        if (place.model && !options.some((o) => o.value === place.model.id)) options.unshift({ value: place.model.id, label: place.model.label });
        const select = picker(kind, [{ group: '', options: [{ value: '', label: COPY.none }, ...options] }], place.chosen);
        select.addEventListener('change', () => choose(kind, select.value, note));
        if (!place.available) {
          select.disabled = true;
          note.textContent = COPY.mediaNeedsKey;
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
    }
    if (swapsLocal(view.places, catalog)) rows.push(el(documentRef, 'p', 'places-hint places-warning', COPY.oneCard));
    // The list open under the pointer must not be replaced by a redraw.
    if (root.contains(documentRef.activeElement) && documentRef.activeElement.matches('select:open')) return;
    const focused = root.contains(documentRef.activeElement) ? documentRef.activeElement.closest('.places-row') : null;
    root.replaceChildren(...rows);
    if (focused) root.querySelector(`[data-place="${focused.dataset.place}"] select`)?.focus();
  }

  const stop = onConfig(['roles', 'models', 'keys'], () => {
    if (!root.isConnected) return stop();
    media.image = media.video = null;
    return draw();
  });
  draw();
  return { draw };
}

export { buildAuditCard, buildModeTag, buildPlanCard, buildRoleLine, mountPlaces };
