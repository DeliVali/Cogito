'use strict';

/**
 * What each `/` command does. Its answer goes in the commands' panel (commands.js), never in
 * the thread, so nothing here ends up in what the model reads. The exceptions say so in
 * their name: `/init`, `/plan <text>` and the media commands send a message.
 *
 * `createCommandActions(deps)` returns `{run(name, arg), asideDelta(event)}`.
 */

import { COMMANDS, COPY, INIT_PROMPT, LISTED, MAKES, toMarkdown } from './commands-view.js';
import { renderProse } from './markdown.js';
import { buildChangesCard } from './render-tool-rows.js';
import { mountPlaces } from './places.js';
import { buildAuditCard } from './roles.js';
import { COPY as ROLES_COPY } from './roles-view.js';
import { mountMcp } from './mcp-panel.js';
import { CONNECTIONS } from './strings.js';

const number = new Intl.NumberFormat('es-MX');

/** The project's instruction files, as the core reads them (`context/prompt.py`). */
const MEMORY_FILES = ['CLAUDE.md', 'AGENTS.md', '.cursorrules'];

function createCommandActions(deps) {
  const { commands, api } = deps;
  const { el, open, say } = commands;
  const line = (text, quiet = false) => el('p', `commands-line${quiet ? ' commands-quiet' : ''}`, text);
  const asked = (promise) => Promise.resolve(promise).catch((error) => ({ error: error.message }));
  /** `/btw` answers being written: id to the panel's node and its text so far. */
  const asides = new Map();
  let asideCount = 0;

  function failed(panel, answer) {
    if (!panel.shown()) return;
    panel.body.replaceChildren(line(answer && answer.status === 409 ? COPY.busy : COPY.failed));
    if (answer && answer.error && answer.status !== 409) panel.body.append(line(answer.error, true));
  }

  async function compact() {
    const panel = say('/compact', COPY.compacting);
    const answer = await asked(api.commands.compact());
    if (!answer || answer.error) return failed(panel, answer);
    if (panel.shown()) {
      const shown = (value) => (value ? number.format(value) : null);
      panel.body.replaceChildren(line(answer.folded ? COPY.compacted(shown(answer.used_before), shown(answer.used_after)) : COPY.nothingToCompact));
    }
  }

  async function context() {
    const panel = open(COPY.context);
    const answer = await asked(api.commands.context());
    if (!answer || answer.error) return failed(panel, answer);
    if (!panel.shown()) return;
    const parts = (answer.parts || []).filter((part) => COPY.parts[part.id]);
    const used = parts.reduce((sum, part) => sum + part.tokens, 0);
    const limit = answer.window_tokens || null;
    const whole = Math.max(limit || 0, used, 1);
    const percent = (tokens) => `${((100 * tokens) / whole).toFixed(tokens / whole < 0.1 ? 1 : 0)} %`;
    const bar = el('div', 'commands-bar');
    const rows = el('div', 'commands-rows');
    for (const part of parts) {
      const slice = el('span');
      slice.dataset.part = part.id;
      slice.style.width = `${(100 * part.tokens) / whole}%`;
      bar.append(slice);
      const swatch = el('span', 'commands-swatch');
      swatch.dataset.part = part.id;
      rows.append(swatch, el('span', '', COPY.parts[part.id]), el('span', 'commands-number', number.format(part.tokens)), el('span', 'commands-number', percent(part.tokens)));
    }
    if (limit) {
      const free = Math.max(0, limit - used);
      rows.append(el('span', 'commands-swatch'), el('span', '', COPY.free), el('span', 'commands-number', number.format(free)), el('span', 'commands-number', percent(free)));
    }
    panel.title(limit ? `${COPY.context} · ≈ ${number.format(used)} de ${number.format(limit)} tokens` : `${COPY.context} · ≈ ${number.format(used)} tokens`);
    panel.body.replaceChildren(bar, rows);
    if (answer.compact_at > 0) panel.body.append(line(COPY.compactsAt(Math.round(answer.compact_at * 100)), true));
  }

  async function aside(question) {
    asideCount += 1;
    const id = `aside-${asideCount}`;
    const text = el('div', 'answer-body');
    const panel = open(`${COPY.aside} · ${question}`, text);
    text.append(line('…', true));
    asides.set(id, { panel, text, said: '' });
    const answer = await asked(api.commands.aside(id, question));
    asides.delete(id);
    if (!answer || answer.error) return failed(panel, answer);
    if (!panel.shown()) return;
    text.replaceChildren();
    if (answer.text) renderProse(text, answer.text);
    else text.append(line(COPY.asideEmpty));
    panel.body.append(line(COPY.asideNote, true));
  }

  function asideDelta(event) {
    const open = asides.get(event.id);
    if (!open || !open.panel.shown()) return;
    open.said += event.text;
    open.text.replaceChildren();
    renderProse(open.text, open.said);
  }

  async function diff() {
    const panel = open('/diff');
    const answer = await asked(api.commands.changes());
    if (answer && answer.error === 'no repository') return panel.body.replaceChildren(line(COPY.noGit));
    if (!answer || answer.error) return failed(panel, answer);
    if (!panel.shown()) return;
    panel.body.replaceChildren(buildChangesCard(answer) || line(COPY.noChanges));
  }

  async function memory() {
    const listing = await asked(api.explorer.list(''));
    const names = ((listing && listing.entries) || []).map((entry) => entry.name);
    const file = MEMORY_FILES.find((name) => names.includes(name));
    if (file) deps.openFile(file);
    else say('/memory', COPY.noMemory);
  }

  async function usage() {
    const panel = open(COPY.usage);
    const snapshot = await asked(api.usage());
    if (!panel.shown()) return;
    const active = snapshot && snapshot.active;
    if (!active) return failed(panel, snapshot);
    const facts = [`${number.format(active.tokens_today || 0)} tokens en ${number.format(active.requests_today || 0)} peticiones`];
    if (active.cost_today) facts.push(`≈ $${active.cost_today.amount.toFixed(2)} ${active.cost_today.currency}`);
    if (active.tokens_per_second) facts.push(`${active.tokens_per_second} tokens por segundo`);
    panel.body.replaceChildren(line(active.label), line(facts.join(' · '), true));
  }

  async function exportThread() {
    const items = [];
    let before = null;
    // Pages come newest first; each is older than the one before it.
    do {
      const page = await asked(api.history({ before, limit: 200 }));
      if (!page || page.error || !Array.isArray(page.items)) break;
      items.unshift(...page.items);
      before = page.before || null;
    } while (before);
    const title = deps.title() || 'Conversación';
    const answer = await asked(api.commands.export(title, toMarkdown(title, items)));
    if (answer && answer.name) say('/export', COPY.exported(answer.name));
    else if (answer && answer.error) say('/export', `${COPY.failed} ${answer.error}`);
  }

  async function model(name) {
    if (!name) return choosePlace();
    const catalog = await asked(api.models());
    const all = ((catalog && catalog.groups) || []).flatMap((group) => group.models || []);
    const words = name.toLowerCase().split(/\s+/);
    const found = all.filter((m) => words.every((word) => `${m.id} ${m.label}`.toLowerCase().includes(word)));
    if (!found.length) return say('/model', COPY.noModel(name));
    if (found.length > 1 && !found.some((m) => m.id === name)) return choosePlace();
    if (deps.isRunning()) return say('/model', COPY.busy);
    const chosen = found.find((m) => m.id === name) || found[0];
    const answer = await asked(api.switchModel(chosen.id));
    if (!answer || answer.error) deps.onModelRefused(answer || {});
  }

  async function doctor() {
    const panel = open(COPY.doctor);
    const grid = el('div', 'commands-check');
    panel.body.append(grid);
    const add = (state, name, text) => grid.append(el('span', `is-${state}`, state === 'ok' ? '✓' : state === 'bad' ? '✕' : '○'), el('span', '', name), el('span', state === 'bad' ? '' : 'commands-quiet', text));
    const [state, services, connections, components, changes] = await Promise.all([
      asked(api.welcome.get()),
      asked(api.services.list()),
      asked(api.connections.list()),
      asked(api.components.list()),
      asked(api.commands.changes()),
    ]);
    if (!panel.shown()) return;
    const served = state && state.model;
    add(served && state.working ? 'ok' : 'bad', 'Modelo', served ? `${served.label}${state.working ? '' : ': le falta su clave o su instalación'}` : 'Ninguno. /connect agrega uno.');
    const held = ((services && services.services) || []).filter((s) => s.connected);
    add(held.length ? 'ok' : 'off', 'Claves', held.length ? held.map((s) => s.name).join(', ') : 'Ninguna');
    const servers = (connections && connections.connections) || [];
    const wrong = servers.filter((c) => c.status === 'failed' || c.status === 'error');
    if (servers.length) add(wrong.length ? 'bad' : 'ok', 'MCP', wrong.length ? `Con problema: ${wrong.map((c) => c.name).join(', ')}` : `${servers.length} en total`);
    for (const component of (components && components.components) || []) {
      if (component.state === 'failed') add('bad', component.name, 'No se pudo instalar o iniciar');
    }
    add(changes && changes.error ? 'off' : 'ok', 'Git', changes && changes.error ? COPY.noGit : 'Repositorio encontrado');
  }

  function help() {
    const grid = el('div', 'commands-help');
    for (const command of LISTED) grid.append(el('span', '', `/${command.name}${command.arg ? ` ${command.arg}` : ''}`), el('span', '', command.text));
    open(COPY.help, grid);
  }

  function plan(text) {
    const turnOn = text ? !deps.plan.on() : true;
    if (turnOn) deps.plan.toggle();
    if (text) deps.send(text);
    else say('/plan', deps.plan.on() ? COPY.planOn : COPY.planOff);
  }

  /** `/build`, `/research` and `/goal`: a message whose turn starts, or ends, another way. */
  async function going(options, text, note) {
    if (deps.isRunning()) return say('/', COPY.busy);
    const answer = await asked(api.roles.next(options));
    if (answer && answer.error) return say('/', COPY.failed);
    deps.send(text);
    if (note) say('/goal', note);
  }

  /** `/rewind`: the conversation's points, newest first; each is its own link in the thread. */
  function rewind() {
    const points = deps.rewindPoints();
    if (!points.length) return say('/rewind', COPY.noPoints);
    const rows = el('div', 'commands-points');
    const panel = open(COPY.rewind, rows);
    for (const { text, time, go } of points.reverse()) {
      const row = el('button', 'commands-point');
      row.type = 'button';
      row.append(el('span', 'commands-point-text', text), el('span', 'commands-quiet', time));
      row.addEventListener('click', () => {
        panel.close();
        go();
      });
      rows.append(row);
    }
    rows.firstElementChild.focus();
  }

  /** `/image`, `/video`, `/3d`, `/audio` and `/voice`: the place's model makes it; with none
   * chosen, the panel to choose one. */
  async function makes(name, what) {
    const [place, ask] = MAKES[name];
    const view = what ? await asked(api.roles.get()) : null;
    const row = ((view && view.places) || []).find((one) => one.place === place);
    if (what && row && row.model && !row.problem && !row.install) return going({ mode: 'build' }, ask(what));
    choosePlace(place, what ? COPY.noMaker : '');
  }

  /** The places' panel, at one of them; `note` says why it opened, when nobody asked for it. */
  function choosePlace(at = 'architect', note = '') {
    const panel = open(ROLES_COPY.places);
    if (note) panel.body.append(line(note));
    const { onConnect, ...rest } = deps.places;
    const connect = () => {
      panel.close({ quiet: true });
      onConnect();
    };
    mountPlaces(panel.body, api, { at, ...rest, onConnect: connect });
  }

  async function audit() {
    const panel = say('/audit', ROLES_COPY.reviewing);
    const answer = await asked(api.roles.audit());
    if (!answer || answer.error) return failed(panel, answer);
    if (!answer.audited && panel.shown()) panel.body.replaceChildren(line(ROLES_COPY.nothingToAudit));
  }

  const RUN = {
    ...Object.fromEntries(Object.keys(MAKES).map((name) => [name, (what) => makes(name, what)])),
    rewind,
    build: (text) => going({ mode: 'build' }, text),
    research: (text) => going({ mode: 'research' }, text),
    goal: (text) => going({ returns: 12 }, text, ROLES_COPY.goalSet),
    audit,
    roles: (at) => choosePlace(at || 'architect'),
    connect: (key) => deps.connect(key),
    model,
    new: () => deps.newSession(),
    plan,
    compact,
    context,
    btw: aside,
    diff,
    init: () => deps.send(INIT_PROMPT),
    memory,
    mcp: () => mountMcp(open(CONNECTIONS.heading).body, api.connections, { play: deps.play, onChanged: deps.onConnections }),
    permissions: () => deps.tools('system'),
    usage,
    export: exportThread,
    doctor,
    help,
  };

  /** `/audit`'s verdict: outside a turn, so it goes in the panel. */
  function auditSaid(event) {
    open('/audit').body.append(buildAuditCard({ ...event, returned: false }, { fix: deps.fix }));
  }

  return {
    auditSaid,
    run(name, arg = '') {
      const command = COMMANDS.find((c) => c.name === name);
      if (command && command.needs && !arg) return;
      if (RUN[name]) RUN[name](arg);
    },
    asideDelta,
  };
}

export { createCommandActions };
