'use strict';

/**
 * One line for each piece of work in the thread: whose area it was, what it did and with which
 * model («Desarrollo modificó 3 archivos · GLM 5.2 · 1 min 48 s»), chosen by the person on
 * 2026-12-24 so the calls do not bury the conversation. Opened, it holds everything the turn did,
 * a part for each role in the order they worked: its calls, the plan it closed, the verdict it
 * gave. What is said stays outside, as text of the thread.
 *
 * Live, chat.js adds to it as the events arrive and it says what is being done now. What the
 * turn says meanwhile is drawn above it: the line goes down to the end of the answer when the
 * work goes on (`place`), so it is always beside the newest thing. Read back
 * (render-history.js), the same line is built from the stored parts.
 *
 * Claude Code, Codex and Zed fold a run of calls under a line that says how many there were; this
 * one says what came of them, which is what a person scanning a long thread looks for.
 */

import { WORK } from './strings.js';
import { ROLES } from './roles-view.js';
import { makeExpander } from './expander.js';
import { displayText, formatElapsed, hostLabel, targetLabel, verbFor } from './tool-rows.js';
import { escapeControlChars } from './sanitize.js';

const DETAIL_KEY = 'cogito.detail';

/** «Nivel de detalle»: whether a line starts open («Completo») or closed («Resumido»). */
function detailLevel(storage = globalThis.localStorage) {
  try {
    return storage.getItem(DETAIL_KEY) === 'full' ? 'full' : 'brief';
  } catch {
    return 'brief';
  }
}

function setDetailLevel(level, storage = globalThis.localStorage) {
  try {
    storage.setItem(DETAIL_KEY, level === 'full' ? 'full' : 'brief');
  } catch {
    // Not kept: the lines start closed next time.
  }
}

/** A path's last name, the whole of anything else. */
const short = (text) => (/[\s:]/.test(text) ? text : text.split('/').pop() || text);
const lower = (text) => text.charAt(0).toLowerCase() + text.slice(1);

/** What a call is doing, as the line says it: «editando calc.py». */
function doing(row) {
  const target = targetLabel(row.target);
  const verb = lower(verbFor(row.name).gerund).replace(/:$/, '');
  return target ? `${verb} ${short(target)}` : verb;
}

/** What a finished piece of work did, from its calls and the files it changed. */
function outcome(rows, files) {
  if (files.length) return WORK.changed(files.length === 1 ? short(displayText(files[0].path)) : null, files.length);
  const done = rows.filter((row) => row.status === 'done');
  const seen = (names) => new Set(done.filter((row) => names.includes(row.name)).map((row) => targetLabel(row.target) || row.callId));
  const pages = new Set([...seen(['web_fetch'])].map(hostLabel));
  if (pages.size) return WORK.pages(pages.size === 1 ? [...pages][0] : null, pages.size);
  if (done.some((row) => row.name === 'web_search')) return WORK.searchedWeb;
  if (done.some((row) => row.name === 'delegate')) return WORK.researched;
  const read = seen(['read']);
  if (read.size) return WORK.read(read.size === 1 ? short([...read][0]) : null, read.size);
  const ran = seen(['shell']);
  if (ran.size) return WORK.ran(ran.size);
  if (done.some((row) => row.name === 'grep' || row.name === 'glob')) return WORK.searched;
  return rows.length ? WORK.used(rows.length) : WORK.planned;
}

/** «GLM 5.2», «GLM 5.2 y Opus 5», «3 modelos». */
function models(names) {
  return names.length > 2 ? WORK.models(names.length) : names.join(WORK.and);
}

/**
 * The line and what it holds. `add(node)` puts a node in the part of the role at work;
 * `role`, `mode` and `row` tell it who works, how the turn was taken and each call; `now`,
 * `waiting` and `finish` move what it says. `onOpen` hears it opened or closed.
 */
function createWork({ documentRef = document, play, open = detailLevel() === 'full', startedAt = Date.now() } = {}) {
  const make = (tag, className, text) => {
    const node = documentRef.createElement(tag);
    node.className = className;
    if (text !== undefined) node.textContent = escapeControlChars(String(text));
    return node;
  };
  const element = make('div', 'work');
  const line = make('div', 'work-line');
  const dot = make('span', 'work-dot');
  dot.setAttribute('aria-hidden', 'true');
  const text = make('span', 'work-text');
  const area = make('b', 'work-area');
  const what = make('span', 'work-what');
  text.append(area, documentRef.createTextNode(' '), what);
  const facts = make('span', 'work-facts');
  const arrow = make('span', 'work-arrow');
  arrow.setAttribute('aria-hidden', 'true');
  line.append(dot, text, facts, arrow);
  const parts = make('div', 'work-parts soft-scroll');
  const expander = makeExpander({ header: line, arrow, content: parts, open, documentRef, ...(play ? { play } : {}) });
  element.append(line, expander.body);

  const state = { status: 'running', role: '', model: '', mode: '', now: '', used: [], rows: new Map(), files: [], ms: null };
  let part = null;

  const areaName = () => {
    if (state.used.some((seat) => seat.role === 'implementer') || state.mode === 'build') return WORK.development;
    if (state.mode === 'research') return WORK.research;
    return ROLES[state.role] || WORK.development;
  };
  const draw = () => {
    const { status } = state;
    element.dataset.status = status;
    element.dataset.role = state.role || 'implementer';
    area.textContent = areaName();
    if (status === 'running') what.textContent = state.now || WORK.working;
    else if (status === 'waiting') what.textContent = WORK.waiting;
    else if (status === 'stopped') what.textContent = WORK.stopped;
    else if (status === 'failed') what.textContent = WORK.failed;
    else what.textContent = outcome([...state.rows.values()], state.files);
    const names = [...new Set(state.used.map((seat) => seat.model).filter(Boolean))];
    const told = status === 'running' || status === 'waiting' ? [state.model] : [models(names), state.ms >= 1000 ? formatElapsed(state.ms) : ''];
    facts.textContent = escapeControlChars(told.filter(Boolean).join(' · '));
  };
  /** The part of the role at work, made when it first does something. */
  const partNow = () => {
    if (part && part.role === state.role) return part.box;
    const box = make('section', 'work-part');
    if (state.role) {
      const head = make('div', 'work-part-head');
      head.append(make('b', 'work-part-name', ROLES[state.role] || state.role));
      head.dataset.role = state.role;
      if (state.model) head.append(make('span', 'work-part-model', state.model));
      box.append(head);
    }
    parts.append(box);
    part = { role: state.role, box };
    return box;
  };
  draw();

  return {
    element,
    /** Moves the line to the end of `body` if anything was drawn after it. */
    place(body) {
      if (element.parentNode === body && body.lastElementChild === element) return;
      // `moveBefore` keeps what is open and where it is scrolled (Chromium 133).
      if (element.parentNode === body && body.moveBefore) body.moveBefore(element, null);
      else body.append(element);
    },
    role(role, model) {
      state.role = role || '';
      state.model = model || '';
      part = null;
      state.now = '';
      draw();
    },
    mode(mode) {
      state.mode = state.mode === 'build' ? 'build' : mode;
      draw();
    },
    add(node) {
      partNow().append(node);
      if (!state.used.some((seat) => seat.role === state.role && seat.model === state.model)) state.used.push({ role: state.role, model: state.model });
      draw();
    },
    /** Something that shows only while it happens (the reasoning), and its end. */
    peek(node) {
      partNow().append(node);
    },
    drop(node) {
      node.remove();
      if (part && !part.box.querySelector(':scope > :not(.work-part-head)')) {
        part.box.remove();
        part = null;
      }
    },
    /** A call began or ended (tool-rows.js's row). */
    row(row) {
      state.rows.set(row.callId, row);
      if (row.status === 'running') state.now = doing(row);
      draw();
    },
    forget(callId) {
      state.rows.delete(callId);
      state.now = '';
      draw();
    },
    now(words) {
      state.now = words ? lower(words) : '';
      draw();
    },
    waiting(on) {
      if (state.status === 'running' || state.status === 'waiting') state.status = on ? 'waiting' : 'running';
      draw();
    },
    /** The files the turn changed (`turn_changes`). */
    changed(files) {
      state.files = files;
    },
    finish(status, ms = Date.now() - startedAt) {
      state.status = status;
      state.ms = ms;
      draw();
    },
    toggle: () => expander.toggle(),
    /** Nothing was done after all: the answer needs no line. */
    empty: () => !state.used.length,
  };
}

export { createWork, detailLevel, setDetailLevel, outcome, doing };
