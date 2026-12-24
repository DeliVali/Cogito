'use strict';

/**
 * «Servidores MCP»: the one screen for them, in `/mcp` and in «Herramientas y permisos». The
 * person chose its shape (2026-12-24): one field that takes a command, an address or a JSON,
 * «Importar…» for what Claude Code, Cursor and the others already have, and a row for each
 * server with its live state, its switch and what it can do.
 *
 * Nothing runs by itself: what was pasted is only read until «Agregar», and what is imported
 * arrives switched off. Every change applies to the open conversations at once.
 *
 *   mountMcp(target, api, { play, onChanged })   // `{ add() }`: put the focus in the field
 *
 * `api` is the preload's `cogito.connections`.
 */

import { connectionModel } from './connections.js';
import { onConfig } from './live-config.js';
import { escapeControlChars } from './sanitize.js';
import { CONNECTIONS as COPY } from './strings.js';

/** While a server starts, or a sign-in waits for the browser, what it says is read again
 * this often. Its end needs no reading: the core sends it. */
const LOG_MS = 1000;
/** How long «Deshacer» stays, as it does for a session. */
const UNDO_MS = 8000;

async function asked(promise) {
  try {
    return await promise;
  } catch (error) {
    return { error: error.message };
  }
}

function mountMcp(target, api, { play = () => {}, onChanged = () => {} } = {}, documentRef = document) {
  const el = (tag, className, text) => {
    const node = documentRef.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = escapeControlChars(String(text));
    return node;
  };
  const button = (className, text, onClick) => {
    const node = el('button', className, text);
    node.type = 'button';
    node.addEventListener('click', onClick);
    return node;
  };

  const root = el('div', 'mcp');
  const field = el('div', 'mcp-field');
  const input = el('textarea', 'conn-input mcp-input');
  input.rows = 1;
  input.spellcheck = false;
  input.placeholder = COPY.command;
  input.setAttribute('aria-label', COPY.command);
  const importing = button('cc-button', COPY.importButton, () => toggleImport());
  importing.setAttribute('aria-expanded', 'false');
  field.append(input, importing);
  const preview = el('div', 'mcp-preview');
  preview.setAttribute('aria-live', 'polite');
  const others = el('div', 'mcp-others');
  const list = el('div', 'conn-list');
  const toast = el('div', 'mcp-toast');
  toast.setAttribute('role', 'status');
  for (const box of [preview, others, toast]) box.hidden = true;
  root.append(el('p', 'mcp-hint', COPY.live), field, preview, others, list, toast);
  target.append(root);

  let servers = null;
  let open = null;
  let drawn = '';

  // -- the list -------------------------------------------------------------------------------

  let timer = null;
  async function refresh() {
    const answer = await asked(api.list());
    if (!root.isConnected && servers) return;
    if (answer && answer.connections) {
      servers = answer.connections;
      draw();
    }
    clearTimeout(timer);
    const busy = (servers || []).some((s) => s.status === 'starting' || s.signing_in);
    if (busy && root.isConnected) timer = setTimeout(refresh, LOG_MS);
  }

  function took(answer) {
    if (answer && answer.name) {
      servers = [...(servers || []).filter((s) => s.name !== answer.name)];
      const at = order.indexOf(answer.name);
      servers.splice(at < 0 ? servers.length : at, 0, answer);
      draw();
    }
    onChanged();
    refresh();
  }

  let order = [];
  function draw() {
    // A list that says the same is left alone, so a button never moves from under the pointer.
    const now = JSON.stringify([servers, open]);
    if (now === drawn) return;
    drawn = now;
    order = (servers || []).map((s) => s.name);
    const held = documentRef.activeElement && list.contains(documentRef.activeElement) ? documentRef.activeElement.dataset.key : null;
    list.replaceChildren(...(servers || []).map(row));
    list.hidden = !list.childElementCount;
    if (held) [...list.querySelectorAll('[data-key]')].find((node) => node.dataset.key === held)?.focus();
  }

  function row(server) {
    const model = connectionModel(server);
    const card = el('div', `conn-card${model.enabled ? '' : ' is-off'}`);
    const line = el('div', 'conn-row');
    const shown = open === model.name;
    const name = button('mcp-name', '', () => {
      play(shown ? 'close' : 'open');
      open = shown ? null : model.name;
      draw();
    });
    name.dataset.key = `${model.name}/open`;
    name.setAttribute('aria-expanded', String(shown));
    const dot = el('span', 'conn-dot');
    dot.style.background = model.dot;
    const said = el('span', 'conn-status', model.status === 'connected' ? COPY.tools(model.actions.length) : model.statusText);
    said.style.color = model.ink;
    name.append(el('span', 'mcp-chevron', '▸'), dot, el('span', 'conn-name', model.name), said);
    line.append(name);

    const act = (text, className, does) => {
      const node = button(className, text, async () => {
        play('click');
        node.disabled = true;
        took(await asked(does()));
      });
      node.dataset.key = `${model.name}/act`;
      line.append(node);
      return node;
    };
    if (model.status === 'failed') act(COPY.retry, 'cc-button', () => api.retry(model.name));
    if (model.status === 'login') {
      const enter = act(model.signingIn ? COPY.waitingBrowser : COPY.login, 'cc-button cc-button--primary', () => api.login(model.name));
      enter.disabled = model.signingIn;
    }
    const toggle = button(`toggle${model.enabled ? ' is-on' : ''}`, '', async () => {
      const next = !toggle.classList.contains('is-on');
      play(next ? 'open' : 'close');
      toggle.classList.toggle('is-on', next);
      toggle.setAttribute('aria-checked', String(next));
      took(await asked(api.set(model.name, { enabled: next })));
    });
    toggle.dataset.key = `${model.name}/on`;
    toggle.setAttribute('role', 'switch');
    toggle.setAttribute('aria-checked', String(model.enabled));
    toggle.setAttribute('aria-label', model.name);
    toggle.append(el('span', 'toggle-knob'));
    line.append(toggle);
    card.append(line);
    if (model.error) card.append(el('pre', 'conn-error', model.error));
    if (model.log) card.append(el('pre', 'conn-log', model.log));
    if (model.needs) card.append(el('span', 'conn-needs', model.needs));
    if (shown) card.append(details(model));
    return card;
  }

  function details(model) {
    const box = el('div', 'mcp-more');
    box.append(el('code', 'conn-tech', model.command));
    if (model.actions.length) {
      const all = el('div', 'conn-actions');
      for (const action of model.actions) {
        const line = el('span', 'conn-action');
        line.append(el('span', 'conn-action-name', action.name), el('span', `conn-kind${action.changes ? ' is-changes' : ''}`, action.kind));
        all.append(line);
      }
      box.append(all);
    }
    const foot = el('span', 'mcp-foot');
    const remove = button('cc-button conn-remove', COPY.remove, async () => {
      play('close');
      remove.disabled = true;
      const answer = await asked(api.remove(model.name));
      if (!answer || !answer.removed) return refresh();
      open = null;
      servers = servers.filter((s) => s.name !== model.name);
      draw();
      onChanged();
      offerUndo(model.name);
    });
    foot.append(el('span', 'conn-tech', model.cost), remove);
    box.append(foot);
    return box;
  }

  let toastTimer = null;
  function offerUndo(name) {
    clearTimeout(toastTimer);
    const undo = button('link-button', COPY.undo, async () => {
      play('click');
      toast.hidden = true;
      took(await asked(api.restore(name)));
    });
    toast.replaceChildren(el('span', '', COPY.removed(name)), undo);
    toast.hidden = false;
    toastTimer = setTimeout(() => (toast.hidden = true), UNDO_MS);
  }

  // -- adding ---------------------------------------------------------------------------------

  let reading = 0;
  /** What the text would add, said before «Agregar»: nothing is saved or run until then. */
  async function read() {
    const text = input.value.trim();
    input.rows = Math.min(8, Math.max(1, input.value.split('\n').length));
    reading += 1;
    const mine = reading;
    if (!text) {
      preview.hidden = true;
      return;
    }
    const answer = await asked(api.read(text));
    if (mine !== reading) return;
    preview.hidden = false;
    if (!answer || !answer.servers) {
      preview.replaceChildren(el('span', 'conn-problem', COPY.refused[answer && answer.code] || COPY.refused.other));
      return;
    }
    const found = answer.servers;
    const words = el('span', 'conn-text');
    for (const one of found) {
      words.append(el('span', 'conn-name', one.name), el('code', 'conn-tech', one.command));
      if (one.needs.length) words.append(el('span', 'conn-field-note', COPY.needs(one.needs)));
    }
    if (found.some((one) => !one.remote)) words.append(el('span', 'conn-field-note', COPY.runs));
    const add = button('cc-button cc-button--primary', COPY.addNow, async () => {
      play('click');
      add.disabled = true;
      let last = null;
      for (const one of found) {
        // One of several is picked by the name its JSON gives; a new name is for one alone.
        last = await asked(api.add(found.length > 1 ? one.given : one.name, text));
        if (!last || !last.name) break;
      }
      if (!last || !last.name) {
        play('cancel');
        words.append(el('span', 'conn-problem', COPY.refused[last && last.code] || COPY.refused.other));
        return refresh();
      }
      play('done');
      input.value = '';
      read();
      took(last);
    });
    preview.replaceChildren(words, add);
  }
  input.addEventListener('input', read);
  input.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    // Enter goes to the button; it never adds by itself, since a paste may end in one.
    preview.querySelector('button')?.focus();
  });

  // -- importing ------------------------------------------------------------------------------

  async function toggleImport() {
    const show = others.hidden;
    play(show ? 'open' : 'close');
    importing.setAttribute('aria-expanded', String(show));
    others.hidden = !show;
    if (show) await drawOthers();
  }

  async function drawOthers() {
    const answer = await asked(api.discover());
    const found = (answer && answer.found) || [];
    if (!found.length) return others.replaceChildren(el('span', 'conn-field-note', COPY.importNone));
    const rows = found.map((one) => {
      const line = el('div', `conn-row${one.taken ? ' is-taken' : ''}`);
      const words = el('span', 'conn-text');
      const title = el('span', 'conn-title');
      title.append(el('span', 'conn-name', one.name), el('span', 'conn-field-note', one.source));
      words.append(title, el('code', 'conn-tech', one.command));
      const notes = [one.env && one.env.length ? COPY.importSets(one.env) : '', one.needs && one.needs.length ? COPY.needs(one.needs) : ''].filter(Boolean);
      if (notes.length) words.append(el('span', 'conn-field-note', notes.join(' · ')));
      line.append(words);
      if (one.taken) line.append(el('span', 'conn-field-note', COPY.importTaken));
      else {
        const add = button('cc-button', COPY.addNow, async () => {
          play('click');
          add.disabled = true;
          const got = await asked(api.import([one.key]));
          const added = got && Array.isArray(got.added) && got.added.length;
          play(added ? 'done' : 'cancel');
          if (!added) {
            const reason = got && got.skipped && got.skipped[0] && got.skipped[0].reason;
            return words.append(el('span', 'conn-problem', COPY.refused[reason] || COPY.refused.other));
          }
          onChanged();
          await Promise.all([refresh(), drawOthers()]);
        });
        add.setAttribute('aria-label', `${COPY.addNow} ${one.name}`);
        line.append(add);
      }
      return line;
    });
    others.replaceChildren(...rows, el('span', 'conn-field-note', COPY.importNote));
  }

  const stop = onConfig(['mcp', 'settings'], () => {
    if (!root.isConnected && servers) {
      // The tools window keeps this node for its other tabs; it reads again when shown.
      if (!target.isConnected) stop();
      return undefined;
    }
    return refresh();
  });
  refresh();
  return { refresh, add: () => input.focus() };
}

export { mountMcp };
