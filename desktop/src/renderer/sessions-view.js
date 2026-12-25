'use strict';

/**
 * The sidebar (design «Sesiones», 2026-12-02, layout A of the canvas' Ventana): a column at
 * the left of the thread with two tabs, «Sesiones» and «Archivos» (the file explorer,
 * `explorer.js`), opened and closed by the bar's toggle and remembered per project.
 *
 * «Sesiones» lists the project's conversations (`sessions.js` computes the rows): «+ Nueva»,
 * a search, the rows grouped Hoy / Ayer / Esta semana / Antes, each with a mark of what it is
 * doing (a ring while it works, amber while a question waits, blue when it finished unseen,
 * red when it stopped on an error) and its second line saying the same in words, a «⋯» menu
 * with Renombrar, Archivar and Eliminar («Deshacer» for a few seconds), and «Archivadas · N» with Restaurar. Archiving a session that
 * works asks first («Detener y archivar»). Below them, «Otros proyectos»: the open sessions of
 * other projects that still work, wait or ended unseen, «<proyecto> · <título>» with the same
 * marks; a click opens that project on that session (`deps.pickElsewhere`).
 *
 * Keys: Ctrl+N (⌘N) a new session, Ctrl+Tab / Ctrl+Shift+Tab the next and previous one,
 * Ctrl+Shift+E (⌘⇧E) «Archivos». The tabs follow the WAI-ARIA tabs pattern (arrows move
 * between them).
 *
 * Nothing here talks to the core: `deps` does (`chat.js` wires `window.cogito.sessions`).
 * `deps`: `play(kind)`, `platform`, `pick(row)` (a row's `{id, sid}`), `pickElsewhere(row)`
 * (a row of «Otros proyectos», `{sid, project, projectRoot}`), `create()`,
 * `rename(id, title)`, `archive(id, archived)` (each a Promise of `{error?}`),
 * `remove(id)`, `bringBack(id)` (a Promise of `{error?}`), `listArchived()` (a Promise of `{conversations}`), `announce(text)`, `now()`,
 * `onLayout(open)` (the sidebar shown or hidden), `onFiles(shown)` (the explorer's tab).
 */

import { SESSIONS } from './strings.js';
import { escapeControlChars } from './sanitize.js';
import { buildGroups, elsewhereRows, stepFrom, titleOf } from './sessions.js';

const CLOSE_MS = 140;
/** How long «Deshacer» is offered. The core erases a deleted session a second later than this
 * (`graph/erase.py`, UNDO_SECONDS), so a press on the last moment still works. */
const UNDO_MS = 8000;
/** The window width under which the sidebar no longer fits beside the composer: 264 px of
 * sidebar plus the composer's attach, field, «■ Detener» and send. Kept equal to the
 * @media rule in sessions.css. */
const NARROW_QUERY = '(max-width: 899px)';

function el(doc, tag, className, text) {
  const element = doc.createElement(tag);
  if (className) element.className = className;
  if (text != null) element.textContent = escapeControlChars(String(text));
  return element;
}

/** The magnifier and the plus, drawn as the canvas draws them. */
const SVG = 'http://www.w3.org/2000/svg';
const ICONS = {
  search: 'M10.5 4a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13zM15.5 15.5L20 20',
  plus: 'M12 5v14M5 12h14',
  archive: 'M4 5h16v4H4zM5.5 9v10h13V9M10 13h4',
  trash: 'M5 7h14M9.5 7V4.5h5V7M7 7l.8 12.5h8.4L17 7',
  close: 'M6 6l12 12M18 6L6 18',
};

function icon(doc, kind) {
  const svg = doc.createElementNS(SVG, 'svg');
  svg.setAttribute('class', 'sessions-icon');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const path = doc.createElementNS(SVG, 'path');
  path.setAttribute('d', ICONS[kind]);
  svg.append(path);
  return svg;
}

function readStored(storage, key) {
  try {
    return storage ? storage.getItem(key) : null;
  } catch {
    return null;
  }
}

function writeStored(storage, key, value) {
  try {
    if (storage) storage.setItem(key, value);
  } catch {
    // a per-viewer convenience only
  }
}

/**
 * The «Sesiones» tab's content: `panel` is its tabpanel. Returns `{render(state),
 * refreshArchived(), focusSearch(), step(n), rows()}`.
 */
function createSessionsList({ panel, deps = {}, documentRef = document }) {
  const doc = documentRef;
  const play = deps.play || (() => {});
  const announce = deps.announce || (() => {});
  const now = deps.now || (() => Date.now());
  const isMac = deps.platform === 'darwin';

  let state = null;
  let query = '';
  let groups = [];
  let archivedCount = 0;
  let showingArchived = false;
  // A row being renamed, or a menu open: a new state waits until it is done, so what the
  // person is doing is never redrawn from under them.
  let renaming = null;
  let menu = null;
  // Archived or deleted here and not yet confirmed by main: out of the list at the press.
  const leaving = new Set();
  // The sessions marked to archive or delete together, or null while none is being marked.
  let picked = null;
  let lastPicked = null;
  let dirty = false;

  // ---------- the head: search and «+ Nueva» ----------
  const head = el(doc, 'div', 'sessions-head');
  const searchBox = el(doc, 'label', 'sessions-search');
  const searchInput = el(doc, 'input', 'sessions-search-input');
  searchInput.type = 'search';
  searchInput.placeholder = SESSIONS.search;
  searchInput.setAttribute('aria-label', SESSIONS.searchLabel);
  searchInput.spellcheck = false;
  searchBox.append(icon(doc, 'search'), searchInput);
  const newButton = el(doc, 'button', 'sessions-new');
  newButton.type = 'button';
  newButton.title = SESSIONS.newTitle(isMac ? '⌘' : 'Ctrl');
  newButton.setAttribute('aria-label', SESSIONS.newSession);
  newButton.append(icon(doc, 'plus'));
  head.append(searchBox, newButton);

  // ---------- the list ----------
  const list = el(doc, 'div', 'sessions-list');
  list.setAttribute('aria-label', SESSIONS.list);
  const empty = el(doc, 'div', 'sessions-empty');
  empty.hidden = true;
  const archivedOpen = el(doc, 'button', 'sessions-archived-open');
  archivedOpen.type = 'button';
  archivedOpen.hidden = true;
  const archivedLabel = el(doc, 'span', 'sessions-archived-label');
  const chevron = el(doc, 'span', 'sessions-archived-chevron', '›');
  chevron.setAttribute('aria-hidden', 'true');
  archivedOpen.append(archivedLabel, chevron);

  // ---------- the archived view ----------
  const archivedView = el(doc, 'div', 'sessions-archived');
  archivedView.hidden = true;
  const archivedHead = el(doc, 'div', 'sessions-archived-head');
  const back = el(doc, 'button', 'sessions-back');
  back.type = 'button';
  back.setAttribute('aria-label', SESSIONS.back);
  back.append(el(doc, 'span', 'sessions-back-chevron', '‹'), el(doc, 'span', 'sessions-back-label', SESSIONS.archivedHeading));
  const archivedNumber = el(doc, 'span', 'sessions-archived-count');
  archivedHead.append(back, archivedNumber);
  const archivedList = el(doc, 'div', 'sessions-archived-list');
  archivedList.setAttribute('role', 'list');
  archivedList.setAttribute('aria-label', SESSIONS.archivedHeading);
  archivedView.append(archivedHead, archivedList);

  const main = el(doc, 'div', 'sessions-main');
  // While sessions are marked: how many, and what to do with them, in the search's place.
  const picking = el(doc, 'div', 'sessions-head sessions-picking');
  picking.setAttribute('role', 'toolbar');
  picking.setAttribute('aria-label', SESSIONS.select);
  picking.hidden = true;
  const pickedCount = el(doc, 'span', 'sessions-picked');
  pickedCount.setAttribute('role', 'status');
  const pickAction = (name, label, act) => {
    const button = el(doc, 'button', 'sessions-pick-action');
    button.type = 'button';
    button.title = label;
    button.setAttribute('aria-label', label);
    button.append(icon(doc, name));
    button.addEventListener('click', act);
    return button;
  };
  const takePicked = (act) => () => {
    const rows = groups.flatMap((group) => group.rows).filter((row) => picked && picked.has(row.id));
    if (rows.length) act(rows);
    stopPicking();
  };
  picking.append(
    pickedCount,
    pickAction('archive', SESSIONS.archive, takePicked((rows) => askArchive(rows))),
    pickAction('trash', SESSIONS.delete, takePicked((rows) => askDelete(rows))),
    pickAction('close', SESSIONS.cancel, () => {
      play('cancel');
      stopPicking();
    }),
  );
  main.append(head, picking, list, empty, archivedOpen);
  main.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || !picked) return;
    event.preventDefault();
    stopPicking();
  });
  // «X» eliminada, with «Deshacer», for a few seconds.
  const undoBar = el(doc, 'div', 'sessions-undo');
  undoBar.setAttribute('role', 'status');
  undoBar.hidden = true;
  panel.append(main, archivedView, undoBar);

  // ---------- marking several ----------
  /** Marks a session or takes its mark off; with `range`, every one from the last one marked. */
  function togglePicked(id, { range = false } = {}) {
    picked = picked || new Set();
    const ids = groups.flatMap((group) => group.rows).map((row) => row.id);
    const from = ids.indexOf(lastPicked);
    const to = ids.indexOf(id);
    if (range && from >= 0) for (const one of ids.slice(Math.min(from, to), Math.max(from, to) + 1)) picked.add(one);
    else if (picked.has(id)) picked.delete(id);
    else picked.add(id);
    lastPicked = id;
    if (!picked.size) picked = null;
    draw();
  }

  function stopPicking() {
    picked = null;
    lastPicked = null;
    draw();
  }

  // ---------- rows ----------
  function rowButtons() {
    return [...list.querySelectorAll('.sessions-pick')];
  }

  function statusMark(status) {
    const mark = el(doc, 'span', 'session-mark');
    mark.dataset.status = status;
    mark.setAttribute('aria-hidden', 'true');
    return mark;
  }

  function buildRow(row) {
    const wrap = el(doc, 'div', 'sessions-row');
    wrap.setAttribute('role', 'listitem');
    wrap.dataset.conversation = row.id;
    wrap.dataset.status = row.status;
    if (row.selected) wrap.classList.add('is-selected');
    const pick = el(doc, 'button', 'sessions-pick');
    pick.type = 'button';
    pick.dataset.conversation = row.id;
    if (row.selected) pick.setAttribute('aria-current', 'true');
    const text = el(doc, 'span', 'sessions-text');
    text.append(el(doc, 'span', 'sessions-title', row.title), el(doc, 'span', 'sessions-meta', row.meta));
    pick.append(statusMark(row.status), text);
    pick.title = row.title;
    if (picked) {
      wrap.classList.toggle('is-picked', picked.has(row.id));
      pick.setAttribute('role', 'checkbox');
      pick.setAttribute('aria-checked', String(picked.has(row.id)));
    }
    pick.addEventListener('click', (event) => {
      if (renaming) return;
      play('select');
      // Ctrl or Shift marks, as in any list of files; once one is marked, a click does.
      if (picked || event.shiftKey || (isMac ? event.metaKey : event.ctrlKey)) {
        togglePicked(row.id, { range: event.shiftKey });
        return;
      }
      if (deps.pick) deps.pick({ id: row.id, sid: row.sid });
    });
    pick.addEventListener('keydown', (event) => onRowKey(event, pick));
    const more = el(doc, 'button', 'sessions-more', '⋯');
    more.type = 'button';
    more.setAttribute('aria-label', SESSIONS.more(row.title));
    more.setAttribute('aria-haspopup', 'menu');
    more.setAttribute('aria-expanded', 'false');
    more.addEventListener('click', (event) => {
      if (event && event.stopPropagation) event.stopPropagation();
      if (menu && menu.owner === more) closeMenu();
      else openMenu(row, more);
    });
    wrap.append(...(picked ? [pick] : [pick, more]));
    return wrap;
  }

  /** A row of «Otros proyectos»: no «⋯» (renaming and archiving are its own project's). */
  function buildElsewhereRow(row) {
    const wrap = el(doc, 'div', 'sessions-row sessions-row--elsewhere');
    wrap.setAttribute('role', 'listitem');
    wrap.dataset.session = row.sid;
    wrap.dataset.status = row.status;
    const pick = el(doc, 'button', 'sessions-pick');
    pick.type = 'button';
    pick.dataset.session = row.sid;
    const text = el(doc, 'span', 'sessions-text');
    text.append(el(doc, 'span', 'sessions-title', row.title), el(doc, 'span', 'sessions-meta', row.meta));
    pick.append(statusMark(row.status), text);
    pick.title = row.projectRoot ? `${row.title}\n${row.projectRoot}` : row.title;
    pick.addEventListener('click', () => {
      if (renaming) return;
      play('select');
      if (deps.pickElsewhere) deps.pickElsewhere({ sid: row.sid, project: row.project, projectRoot: row.projectRoot });
    });
    pick.addEventListener('keydown', (event) => onRowKey(event, pick));
    wrap.append(pick);
    return wrap;
  }

  /** What identifies a row's button across redraws: its conversation, or its session for a
   * row of another project. */
  function keyOf(node) {
    if (!node || !node.dataset) return null;
    if (node.dataset.conversation) return `c:${node.dataset.conversation}`;
    if (node.dataset.session) return `s:${node.dataset.session}`;
    return null;
  }

  /** ↑ ↓ between rows, Home and End to the ends: the list reads as one control. */
  function onRowKey(event, pick) {
    const buttons = rowButtons();
    const at = buttons.indexOf(pick);
    let next = null;
    if (event.key === 'ArrowDown') next = buttons[Math.min(buttons.length - 1, at + 1)];
    else if (event.key === 'ArrowUp') next = buttons[Math.max(0, at - 1)];
    else if (event.key === 'Home') next = buttons[0];
    else if (event.key === 'End') next = buttons[buttons.length - 1];
    else if (event.key === 'F2') {
      event.preventDefault();
      const wrap = pick.parentNode;
      const row = flatRow(pick.dataset.conversation);
      if (row && wrap) startRename(row, wrap);
      return;
    }
    if (!next) return;
    event.preventDefault();
    next.focus();
  }

  function flatRow(id) {
    for (const group of groups) for (const row of group.rows) if (row.id === id) return row;
    return null;
  }

  /** The row element drawn now for the conversation `id`, or null. */
  function wrapOf(id) {
    return [...list.querySelectorAll('.sessions-row')].find((node) => node.dataset.conversation === id) || null;
  }

  function draw() {
    if (renaming || menu) {
      dirty = true;
      return;
    }
    dirty = false;
    const focusedKey = list.contains(doc.activeElement) ? keyOf(doc.activeElement) : null;
    groups = buildGroups(state, { now: now(), query })
      .map((group) => ({ ...group, rows: group.rows.filter((row) => !leaving.has(row.id)) }))
      .filter((group) => group.rows.length > 0);
    const others = elsewhereRows(state, { now: now(), query });
    const nodes = [];
    for (const group of groups) {
      const section = el(doc, 'div', 'sessions-group');
      section.setAttribute('role', 'group');
      section.setAttribute('aria-label', group.label);
      const label = el(doc, 'div', 'sessions-group-label', group.label);
      label.setAttribute('aria-hidden', 'true');
      const rows = el(doc, 'div', 'sessions-rows');
      rows.setAttribute('role', 'list');
      rows.setAttribute('aria-label', group.label);
      for (const row of group.rows) rows.append(buildRow(row));
      section.append(label, rows);
      nodes.push(section);
    }
    if (others.length) {
      const section = el(doc, 'div', 'sessions-group sessions-group--elsewhere');
      section.setAttribute('role', 'group');
      section.setAttribute('aria-label', SESSIONS.elsewhere);
      const label = el(doc, 'div', 'sessions-group-label', SESSIONS.elsewhere);
      label.setAttribute('aria-hidden', 'true');
      const rows = el(doc, 'div', 'sessions-rows');
      rows.setAttribute('role', 'list');
      rows.setAttribute('aria-label', SESSIONS.elsewhere);
      for (const row of others) rows.append(buildElsewhereRow(row));
      section.append(label, rows);
      nodes.push(section);
    }
    list.replaceChildren(...nodes);
    if (picked) {
      const shown = new Set(groups.flatMap((group) => group.rows).map((row) => row.id));
      for (const id of picked) if (!shown.has(id)) picked.delete(id);
      pickedCount.textContent = SESSIONS.picked(picked.size);
    }
    head.hidden = Boolean(picked);
    picking.hidden = !picked;
    const anything = groups.length > 0 || others.length > 0;
    empty.hidden = anything;
    empty.textContent = query.trim() ? SESSIONS.noResults : SESSIONS.empty;
    archivedLabel.textContent = SESSIONS.archived(archivedCount);
    archivedOpen.hidden = archivedCount === 0;
    // Focus stays on the row it was on.
    if (focusedKey) {
      const again = rowButtons().find((button) => keyOf(button) === focusedKey);
      if (again) again.focus();
    }
  }

  // ---------- the «⋯» menu ----------
  function closeMenu({ returnFocus = true } = {}) {
    if (!menu) return;
    const closing = menu;
    menu = null;
    closing.owner.setAttribute('aria-expanded', 'false');
    closing.node.classList.add('is-closing');
    doc.removeEventListener('mousedown', closing.outside, true);
    setTimeout(() => closing.node.remove(), CLOSE_MS);
    if (returnFocus && closing.owner.isConnected !== false) closing.owner.focus();
    if (dirty) draw();
  }

  function openMenu(row, owner) {
    closeMenu({ returnFocus: false });
    play('open');
    const node = el(doc, 'div', 'menu sessions-menu');
    node.setAttribute('role', 'menu');
    node.setAttribute('aria-label', SESSIONS.more(row.title));
    // Closing the menu draws a state that waited for it, which replaces the rows: each
    // action takes the row as the page shows it then, never the one the menu opened on,
    // and does nothing if that conversation is no longer listed.
    const onShown = (fn) => () => {
      const current = flatRow(row.id);
      const node = wrapOf(row.id);
      if (current && node) fn(current, node);
    };
    const items = [
      [SESSIONS.rename, onShown((current, node) => startRename(current, node))],
      [SESSIONS.select, onShown((current) => togglePicked(current.id))],
      [SESSIONS.archive, onShown((current) => askArchive([current]))],
      [SESSIONS.delete, onShown((current) => askDelete([current]))],
    ].map(([label, act]) => {
      const item = el(doc, 'button', 'menu-item sessions-menu-item', label);
      item.type = 'button';
      item.setAttribute('role', 'menuitem');
      item.addEventListener('click', () => {
        closeMenu({ returnFocus: false });
        act();
      });
      return item;
    });
    node.append(...items);
    node.addEventListener('keydown', (event) => {
      const at = items.indexOf(doc.activeElement);
      if (event.key === 'Escape' || event.key === 'Tab') {
        if (event.key === 'Escape') event.preventDefault();
        closeMenu();
      } else if (event.key === 'ArrowDown') {
        event.preventDefault();
        items[(at + 1) % items.length].focus();
      } else if (event.key === 'ArrowUp') {
        event.preventDefault();
        items[(at - 1 + items.length) % items.length].focus();
      }
    });
    const outside = (event) => {
      if (!node.contains(event.target) && event.target !== owner) closeMenu({ returnFocus: false });
    };
    doc.body.append(node);
    const rect = owner.getBoundingClientRect();
    node.style.left = `${Math.max(8, Math.round(rect.right - 160))}px`;
    node.style.top = `${Math.round(rect.bottom + 4)}px`;
    owner.setAttribute('aria-expanded', 'true');
    menu = { node, owner, outside };
    doc.addEventListener('mousedown', outside, true);
    items[0].focus();
  }

  // ---------- renaming in the row ----------
  function startRename(row, wrap) {
    if (renaming) return;
    const field = el(doc, 'label', 'sessions-rename');
    const caption = el(doc, 'span', 'visually-hidden', SESSIONS.renameLabel);
    const input = el(doc, 'input', 'sessions-rename-input');
    input.type = 'text';
    input.value = row.title === SESSIONS.untitled ? '' : row.title;
    input.maxLength = 80;
    input.spellcheck = false;
    field.append(caption, input);
    const keep = [...wrap.children];
    wrap.replaceChildren(field);
    renaming = { row, wrap, input };
    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      renaming = null;
      wrap.replaceChildren(...keep);
      const title = input.value.replace(/\s+/g, ' ').trim();
      if (save && title !== row.title) {
        play('select');
        const answer = deps.rename ? await Promise.resolve(deps.rename(row.id, title)).catch(() => ({ error: 'failed' })) : null;
        if (answer && answer.error) announce(SESSIONS.renameFailed);
      } else if (!save) {
        play('cancel');
      }
      draw();
      const again = rowButtons().find((button) => button.dataset.conversation === row.id);
      if (again) again.focus();
    };
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        finish(true);
      } else if (event.key === 'Escape') {
        event.preventDefault();
        finish(false);
      }
    });
    input.addEventListener('blur', () => finish(true));
    input.focus();
    if (typeof input.select === 'function') input.select();
  }

  // ---------- archiving and deleting, one or several ----------
  let undoTimer = null;
  function hideUndo() {
    clearTimeout(undoTimer);
    undoBar.hidden = true;
    undoBar.replaceChildren();
  }

  /** What was done, with «Deshacer», for a few seconds. `bring(id)` takes one back. */
  function offerUndo(rows, words, bring) {
    const text = words(rows);
    const undo = el(doc, 'button', 'sessions-restore', SESSIONS.undo);
    undo.type = 'button';
    undo.setAttribute('aria-label', `${SESSIONS.undo}. ${text}`);
    undo.addEventListener('click', async () => {
      hideUndo();
      play('select');
      let failed = false;
      for (const row of rows) {
        const back = await Promise.resolve(bring(row.id)).catch(() => ({ error: 'failed' }));
        failed = failed || Boolean(back && back.error);
      }
      if (failed) announce(SESSIONS.undoFailed);
      refreshArchived();
    });
    const said = el(doc, 'span', 'sessions-archived-title', text);
    said.title = rows.map((row) => row.title).join('\n');
    undoBar.replaceChildren(said, undo);
    undoBar.hidden = false;
    clearTimeout(undoTimer);
    undoTimer = setTimeout(hideUndo, UNDO_MS);
  }

  /** Takes `rows` out of the list, one after the other: `send(id)` asks main. The one shown goes
   * last, so the window does not open its neighbour only to take that one away too. */
  async function takeAway(rows, { send, failed, words, bring }) {
    play('close');
    for (const row of rows) leaving.add(row.id);
    draw();
    const gone = [];
    let openFailed = false;
    for (const row of [...rows].sort((a, b) => Number(Boolean(a.selected)) - Number(Boolean(b.selected)))) {
      const answer = await Promise.resolve(send(row.id)).catch(() => ({ error: 'failed' }));
      leaving.delete(row.id);
      // With `conversation` it was done, but no session could take the window's place.
      if (answer && answer.error && !answer.conversation) continue;
      openFailed = openFailed || Boolean(answer && answer.error);
      gone.push(row);
    }
    if (gone.length < rows.length) {
      draw();
      announce(failed(rows.length - gone.length));
    } else if (openFailed) announce(SESSIONS.openFailed);
    else announce(words(gone));
    if (gone.length) offerUndo(gone, words, bring);
    const left = await refreshArchived();
    if (showingArchived && !left.length) leaveArchived();
  }

  const archive = (rows) =>
    takeAway(rows, {
      send: (id) => (deps.archive ? deps.archive(id, true) : null),
      bring: (id) => (deps.archive ? deps.archive(id, false) : null),
      failed: SESSIONS.archiveFailed,
      words: SESSIONS.archivedDone,
    });
  const remove = (rows) =>
    takeAway(rows, {
      send: (id) => (deps.remove ? deps.remove(id) : null),
      bring: (id) => (deps.bringBack ? deps.bringBack(id) : null),
      failed: SESSIONS.deleteFailed,
      words: SESSIONS.deletedDone,
    });

  const askArchive = (rows) => askFirst(rows, SESSIONS.archiveTitle, SESSIONS.archiveGo, archive);
  const askDelete = (rows) => askFirst(rows, SESSIONS.deleteTitle, SESSIONS.deleteGo, remove);

  /** A session with a turn under way (working, or waiting for an answer) is stopped before
   * it is archived or deleted: asked first (the canvas' «Archivar sesión»). One at rest goes
   * at once; «Restaurar» and «Deshacer» bring it back. */
  function askFirst(rows, title, goLabel, act) {
    const busy = rows.filter((row) => row.status === 'working' || row.status === 'ask');
    if (!busy.length) {
      act(rows);
      return;
    }
    const scrim = el(doc, 'div', 'sessions-dialog-scrim');
    const dialog = el(doc, 'div', 'sessions-dialog');
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-modal', 'true');
    const titleId = `sessions-dialog-title-${Math.random().toString(36).slice(2, 8)}`;
    dialog.setAttribute('aria-labelledby', titleId);
    const heading = el(doc, 'div', 'sessions-dialog-title', title(rows.length));
    heading.id = titleId;
    const body = el(doc, 'p', 'sessions-dialog-body', SESSIONS.archiveBody(busy));
    const cancel = el(doc, 'button', 'sessions-dialog-cancel', SESSIONS.cancel);
    cancel.type = 'button';
    const go = el(doc, 'button', 'sessions-dialog-go', goLabel);
    go.type = 'button';
    const buttons = el(doc, 'div', 'sessions-dialog-buttons');
    buttons.append(cancel, go);
    dialog.append(heading, body, buttons);
    scrim.append(dialog);
    const returnTo = doc.activeElement;
    const close = () => {
      scrim.remove();
      if (returnTo && typeof returnTo.focus === 'function' && returnTo.isConnected !== false) returnTo.focus();
    };
    cancel.addEventListener('click', () => {
      play('cancel');
      close();
    });
    go.addEventListener('click', () => {
      close();
      act(rows);
    });
    dialog.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        play('cancel');
        close();
      } else if (event.key === 'Tab') {
        // Focus stays in the dialog while it is open.
        event.preventDefault();
        (doc.activeElement === cancel ? go : cancel).focus();
      }
    });
    doc.body.append(scrim);
    play('open');
    // The safe answer first: Enter on it keeps the session working.
    cancel.focus();
  }

  // ---------- the archived view ----------
  async function refreshArchived() {
    const answer = deps.listArchived ? await Promise.resolve(deps.listArchived()).catch(() => null) : null;
    const listed = answer && Array.isArray(answer.conversations) ? answer.conversations : [];
    archivedCount = listed.length;
    archivedLabel.textContent = SESSIONS.archived(archivedCount);
    archivedOpen.hidden = archivedCount === 0 || showingArchived;
    archivedNumber.textContent = String(archivedCount);
    if (showingArchived) drawArchived(listed);
    return listed;
  }

  function drawArchived(listed) {
    const rows = listed.map((conversation) => {
      const title = titleOf(conversation);
      const row = el(doc, 'div', 'sessions-archived-row');
      row.setAttribute('role', 'listitem');
      const name = el(doc, 'span', 'sessions-archived-title', title);
      name.title = title;
      const restore = el(doc, 'button', 'sessions-restore', SESSIONS.restore);
      restore.type = 'button';
      restore.setAttribute('aria-label', SESSIONS.restoreLabel(title));
      restore.addEventListener('click', async () => {
        restore.disabled = true;
        play('select');
        const answer = deps.archive ? await Promise.resolve(deps.archive(conversation.id, false)).catch(() => ({ error: 'failed' })) : null;
        if (answer && answer.error) {
          restore.disabled = false;
          announce(SESSIONS.restoreFailed);
          return;
        }
        const left = await refreshArchived();
        if (!left.length) leaveArchived();
        else back.focus();
      });
      const gone = el(doc, 'button', 'sessions-restore', SESSIONS.delete);
      gone.type = 'button';
      gone.setAttribute('aria-label', SESSIONS.deleteLabel(title));
      gone.addEventListener('click', () => {
        gone.disabled = true;
        remove([{ id: conversation.id, title }]);
      });
      row.append(name, restore, gone);
      return row;
    });
    if (!rows.length) rows.push(el(doc, 'div', 'sessions-empty', SESSIONS.noArchived));
    archivedList.replaceChildren(...rows);
  }

  async function enterArchived() {
    play('open');
    showingArchived = true;
    main.hidden = true;
    archivedView.hidden = false;
    await refreshArchived();
    back.focus();
  }

  function leaveArchived() {
    showingArchived = false;
    archivedView.hidden = true;
    main.hidden = false;
    archivedOpen.hidden = archivedCount === 0;
    if (!archivedOpen.hidden) archivedOpen.focus();
    else searchInput.focus();
  }

  archivedOpen.addEventListener('click', () => enterArchived());
  back.addEventListener('click', () => {
    play('close');
    leaveArchived();
  });
  archivedView.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      leaveArchived();
    }
  });

  // ---------- search and new ----------
  searchInput.addEventListener('input', () => {
    query = searchInput.value || '';
    draw();
  });
  searchInput.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && searchInput.value) {
      event.preventDefault();
      searchInput.value = '';
      query = '';
      draw();
    } else if (event.key === 'ArrowDown') {
      const first = rowButtons()[0];
      if (first) {
        event.preventDefault();
        first.focus();
      }
    }
  });
  newButton.addEventListener('click', () => {
    play('select');
    if (deps.create) deps.create();
  });

  return {
    render(next) {
      state = next || null;
      draw();
    },
    refreshArchived,
    focusSearch: () => searchInput.focus(),
    /** The row `step` away from the selected one (Ctrl+Tab), or null. */
    step: (step) => stepFrom(groups, step),
    rows: () => groups.flatMap((group) => group.rows),
    isArchivedOpen: () => showingArchived,
    leaveArchived,
  };
}

/**
 * The sidebar around both tabs: `root` the column, `toggle` the bar's button, `sessionsPanel`
 * and `filesPanel` the two tabpanels. Remembers, per project, whether it is open and which
 * tab shows. Returns `{setProject(key), showFiles(), showSessions(), isOpen(), tab()}`.
 */
function createSidebar({ root, toggle, sessionsPanel, filesPanel, deps = {}, documentRef = document, storage = null }) {
  const doc = documentRef;
  const play = deps.play || (() => {});
  const isMac = deps.platform === 'darwin';
  let key = null;
  let open = false;
  let tab = 'sessions';
  // A narrow window (sessions.css's own breakpoint) has no room for the sidebar beside the
  // composer: there it lies over the thread when opened, starts closed, and opening or
  // closing it is not remembered, so the wide window keeps its own choice.
  const view = doc.defaultView;
  const narrowQuery = deps.narrowQuery || (view && typeof view.matchMedia === 'function' ? view.matchMedia(NARROW_QUERY) : null);
  const narrow = () => Boolean(narrowQuery && narrowQuery.matches);

  const tabs = el(doc, 'div', 'sidebar-tabs');
  tabs.setAttribute('role', 'tablist');
  tabs.setAttribute('aria-label', SESSIONS.sidebar);
  const makeTab = (name, label, panel) => {
    const button = el(doc, 'button', 'sidebar-tab', label);
    button.type = 'button';
    button.setAttribute('role', 'tab');
    button.id = `sidebar-tab-${name}`;
    panel.id = panel.id || `sidebar-panel-${name}`;
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', button.id);
    button.setAttribute('aria-controls', panel.id);
    button.addEventListener('click', () => {
      if (tab !== name) play('select');
      setTab(name, { focus: false });
    });
    return button;
  };
  const sessionsTab = makeTab('sessions', SESSIONS.tabSessions, sessionsPanel);
  const filesTab = makeTab('files', SESSIONS.tabFiles, filesPanel);
  tabs.append(sessionsTab, filesTab);
  tabs.addEventListener('keydown', (event) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight' && event.key !== 'Home' && event.key !== 'End') return;
    event.preventDefault();
    const next = event.key === 'Home' ? 'sessions' : event.key === 'End' ? 'files' : tab === 'sessions' ? 'files' : 'sessions';
    setTab(next, { focus: true });
  });
  root.append(tabs, sessionsPanel, filesPanel);

  if (toggle) {
    toggle.setAttribute('aria-label', SESSIONS.toggle);
    toggle.title = SESSIONS.toggle;
    toggle.addEventListener('click', () => setOpen(!open, { sound: true }));
  }

  function remember() {
    if (!key) return;
    if (!narrow()) writeStored(storage, `cogito.sidebar.open:${key}`, open ? '1' : '0');
    writeStored(storage, `cogito.sidebar.tab:${key}`, tab);
  }

  /** Open as the wide window last left it, or closed in a narrow one. */
  function savedOpen() {
    return !narrow() && readStored(storage, `cogito.sidebar.open:${key}`) !== '0';
  }

  if (narrowQuery && typeof narrowQuery.addEventListener === 'function') {
    narrowQuery.addEventListener('change', () => {
      if (key) setOpen(savedOpen());
    });
  }

  function setTab(name, { focus = false } = {}) {
    tab = name === 'files' ? 'files' : 'sessions';
    const files = tab === 'files';
    sessionsTab.setAttribute('aria-selected', String(!files));
    filesTab.setAttribute('aria-selected', String(files));
    sessionsTab.tabIndex = files ? -1 : 0;
    filesTab.tabIndex = files ? 0 : -1;
    sessionsPanel.hidden = files;
    filesPanel.hidden = !files;
    if (deps.onFiles) deps.onFiles(open && files);
    if (focus) (files ? filesTab : sessionsTab).focus();
    remember();
  }

  function setOpen(value, { sound = false } = {}) {
    open = Boolean(value);
    root.hidden = !open;
    if (toggle) {
      toggle.classList.toggle('is-open', open);
      toggle.setAttribute('aria-pressed', String(open));
    }
    if (sound) play(open ? 'open' : 'close');
    if (deps.onLayout) deps.onLayout(open);
    if (deps.onFiles) deps.onFiles(open && tab === 'files');
    remember();
  }

  doc.addEventListener('keydown', (event) => {
    if (!key) return;
    const mod = isMac ? event.metaKey : event.ctrlKey;
    const letter = typeof event.key === 'string' ? event.key.toLowerCase() : '';
    // Ctrl+Shift+E: «Archivos», and again to close the sidebar there.
    if (mod && event.shiftKey && !event.altKey && letter === 'e') {
      event.preventDefault();
      if (open && tab === 'files') {
        setOpen(false, { sound: true });
        return;
      }
      if (!open) setOpen(true, { sound: true });
      setTab('files', { focus: false });
      return;
    }
    // Ctrl+N: a new session.
    if (mod && !event.shiftKey && !event.altKey && letter === 'n') {
      event.preventDefault();
      if (deps.create) deps.create();
      return;
    }
    // Ctrl+Tab and Ctrl+Shift+Tab: the next and the previous session (Ctrl on every
    // platform, as browsers take it).
    if (event.ctrlKey && !event.altKey && event.key === 'Tab') {
      event.preventDefault();
      if (deps.step) deps.step(event.shiftKey ? -1 : 1);
    }
  });

  return {
    /** A project opened: its remembered state, open on «Sesiones» by default. */
    setProject(projectKey) {
      key = projectKey || null;
      if (toggle) toggle.hidden = !key;
      if (!key) {
        setOpen(false);
        return;
      }
      // Read before setTab, which saves the open state as it is now.
      const savedTab = readStored(storage, `cogito.sidebar.tab:${key}`);
      const wasOpen = savedOpen();
      tab = savedTab === 'files' ? 'files' : 'sessions';
      setTab(tab);
      setOpen(wasOpen);
    },
    showFiles() {
      if (!open) setOpen(true);
      setTab('files');
    },
    showSessions() {
      if (!open) setOpen(true);
      setTab('sessions');
    },
    isOpen: () => open,
    tab: () => tab,
  };
}

export { NARROW_QUERY, createSessionsList, createSidebar };
