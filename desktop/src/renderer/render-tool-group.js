'use strict';

/**
 * A turn's tool calls gathered under one header that opens and closes («Usó 12
 * herramientas ▶»), as OpenCode and Claude Code show a run of calls.
 *
 * A group holds a run of consecutive calls only: the answer body's row containers
 * (`.tool-rows`) with nothing between them but what streams and goes away (the model's
 * reasoning, a call whose arguments are still arriving) or a reply that settled empty.
 * Anything the model writes is drawn outside, between groups: a line of text between two
 * calls ends one group, and the next call starts another (the person, 2026-12-13: text
 * output "should be apart" from the tools). So does anything else: an approval card, the
 * changes card, an error, a background marker.
 *
 * Live, `placeRows` puts each new row container into the turn's group as `chat.js` creates
 * it, or into a new group after it when something was drawn since. Moving a node keeps it,
 * so every reference `chat.js` holds stays valid. A group is open while its turn runs and
 * closes when the turn ends or a newer group starts, unless the person opened or closed it
 * themselves. History (`groupFinished`) applies the same rule to a finished body, closed.
 *
 * A group with one call has no header: its row is drawn as it always was.
 *
 * Only `createElement`, `append`, `remove`, `children` and `.class` selectors are used, so
 * `cogito-lab`'s fake DOMs can run it.
 */

import { TOOL_GROUP } from './strings.js';
import { sfx } from './sfx.js';

/** The elements a group may hold, by class: row containers, the model's reasoning while it
 * streams, and a call while its arguments stream. A reply's words are not among them. */
const ACTIVITY = ['tool-rows', 'thinking-live', 'tool-progress-live'];

/** Per group: its header's parts, whether it is open, and whether the person chose that. */
const groups = new WeakMap();

function hasClass(node, name) {
  return Boolean(node && node.classList && node.classList.contains(name));
}

/** A reply that settled to nothing (a repeat the window clears) shows nothing, so it does
 * not split a run of calls. */
function isEmptyText(node) {
  return hasClass(node, 'answer-text') && !(node.children && node.children.length) && !String(node.textContent || '').trim();
}

function isActivity(node) {
  return ACTIVITY.some((name) => hasClass(node, name)) || isEmptyText(node);
}

function childrenOf(node) {
  return Array.from(node.children || []);
}

function setOpen(state, open) {
  state.open = open;
  state.body.classList.toggle('is-open', open);
  state.arrow.style.transform = open ? 'rotate(90deg)' : 'rotate(0deg)';
  state.header.setAttribute('aria-expanded', String(open));
}

/** An empty group: its header and the body its contents go in. */
function buildGroup(documentRef, { open, play = sfx }) {
  const group = documentRef.createElement('div');
  group.className = 'tool-group tool-group--flat';

  const header = documentRef.createElement('div');
  header.className = 'tool-group-header';
  header.setAttribute('role', 'button');
  header.tabIndex = 0;
  const arrow = documentRef.createElement('span');
  arrow.className = 'tool-block-arrow';
  arrow.append(documentRef.createTextNode('▶'));
  const spinner = documentRef.createElement('span');
  spinner.className = 'tool-spinner';
  spinner.hidden = true;
  const label = documentRef.createElement('span');
  label.className = 'tool-group-label';
  const failed = documentRef.createElement('span');
  failed.className = 'tool-group-failed';
  failed.hidden = true;
  header.append(arrow, spinner, label, failed);

  const body = documentRef.createElement('div');
  body.className = 'tool-group-body is-expander';
  const inner = documentRef.createElement('div');
  inner.className = 'tool-group-inner';
  body.append(inner);
  group.append(header, body);

  const state = { group, header, arrow, spinner, label, failed, body, inner, open: false, chosen: false };
  const toggle = () => {
    state.chosen = true;
    setOpen(state, !state.open);
    play(state.open ? 'open' : 'close');
  };
  header.addEventListener('click', toggle);
  header.addEventListener('keydown', (event) => {
    if (event.target !== header || (event.key !== 'Enter' && event.key !== ' ')) return;
    event.preventDefault();
    toggle();
  });
  setOpen(state, open);
  groups.set(group, state);
  return state;
}

/** Recount a group's calls from its rows and redraw its header. A read group counts each
 * file (`data-calls`); a row hidden behind its approval card is not counted. */
function refreshGroup(group) {
  const state = groups.get(group);
  if (!state) return;
  let calls = 0;
  let failed = 0;
  let running = false;
  for (const block of state.inner.querySelectorAll('.tool-block')) {
    if (block.hidden) continue;
    calls += Number(block.dataset.calls) || 1;
    if (hasClass(block, 'tool-block--failed')) failed += 1;
    if (hasClass(block, 'tool-block--running')) running = true;
  }
  group.classList.toggle('tool-group--flat', calls < 2);
  state.label.textContent = running ? TOOL_GROUP.running(calls) : TOOL_GROUP.done(calls);
  state.spinner.hidden = !running;
  state.failed.hidden = failed === 0;
  state.failed.textContent = failed ? TOOL_GROUP.failed(failed) : '';
}

/** The group `node` is in (or is), redrawn after one of its rows changed. */
function refreshGroupOf(node) {
  for (let at = node; at; at = at.parentNode) {
    if (groups.has(at)) {
      refreshGroup(at);
      return;
    }
  }
}

/** Close a group the person has not opened or closed themselves. */
function settleGroup(group) {
  const state = groups.get(group);
  if (state && !state.chosen && state.open) setOpen(state, false);
}

/** Close every group of a finished turn that the person left as it was. */
function settleGroups(body) {
  for (const group of body.querySelectorAll('.tool-group')) settleGroup(group);
}

/**
 * Live: put a new row container `wrapper` into `body`, inside the turn's open group when
 * nothing but activity was drawn after that group, in a new group otherwise. `holder` is
 * the turn (its `group` field is kept here). Returns the group element.
 */
function placeRows(holder, body, wrapper, documentRef = document, options = {}) {
  const current = holder.group && groups.get(holder.group);
  if (current && current.group.parentNode === body) {
    const kids = childrenOf(body);
    const after = kids.slice(kids.indexOf(current.group) + 1);
    if (after.every(isActivity)) {
      for (const node of after) {
        node.remove();
        current.inner.append(node);
      }
      current.inner.append(wrapper);
      refreshGroup(current.group);
      return current.group;
    }
  }
  if (current) settleGroup(current.group);
  const state = buildGroup(documentRef, { open: true, play: options.play });
  body.append(state.group);
  state.inner.append(wrapper);
  holder.group = state.group;
  refreshGroup(state.group);
  return state.group;
}

/** History: wrap each run of a finished body's activity, from its first row container to
 * its last, in a closed group. */
function groupFinished(body, documentRef = document, options = {}) {
  const kids = childrenOf(body);
  const out = [];
  let index = 0;
  while (index < kids.length) {
    if (!isActivity(kids[index])) {
      out.push(kids[index]);
      index += 1;
      continue;
    }
    let end = index;
    while (end < kids.length && isActivity(kids[end])) end += 1;
    const run = kids.slice(index, end);
    const first = run.findIndex((node) => hasClass(node, 'tool-rows'));
    if (first === -1) {
      out.push(...run);
    } else {
      let last = run.length - 1;
      while (!hasClass(run[last], 'tool-rows')) last -= 1;
      const state = buildGroup(documentRef, { open: false, play: options.play });
      out.push(...run.slice(0, first), state.group, ...run.slice(last + 1));
      for (const node of run.slice(first, last + 1)) {
        node.remove();
        state.inner.append(node);
      }
      refreshGroup(state.group);
    }
    index = end;
  }
  for (const node of out) node.remove();
  body.append(...out);
}

export { placeRows, groupFinished, refreshGroup, refreshGroupOf, settleGroup, settleGroups, ACTIVITY };
