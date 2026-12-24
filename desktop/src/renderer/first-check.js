'use strict';

/**
 * The welcome's last step, shown only when this computer lacks something Cogito works better
 * with: a row for each, with the one press that adds it. Nothing here is required, except Git
 * on Windows, so the button that goes on is never held back.
 */

import { formatBytes } from './attachments.js';

const COPY = {
  heading: 'Componentes recomendados',
  lead: 'Disponible después en Herramientas y permisos.',
  git: 'Git',
  gitText: {
    windows: 'Necesario para ejecutar comandos.',
    other: 'Necesario para revisar cambios y hacer commits.',
  },
  getGit: 'Descargar',
  store: 'Almacén de contexto',
  storeText: 'Guarda la conversación completa y permite volver a un punto anterior.',
  install: 'Instalar',
  installing: 'Instalando…',
  installed: 'Instalado',
  installFailed: 'No se pudo instalar.',
  retry: 'Reintentar',
};

/** What is missing, as rows; none when the computer is ready. `git` and `store` are the
 * core's rows for them, or null when it has none to offer. Pure. */
function missingRows({ git, store, windows }) {
  const rows = [];
  if (git && !git.found) rows.push({ id: 'git', name: COPY.git, text: windows ? COPY.gitText.windows : COPY.gitText.other, action: COPY.getGit });
  if (store && !store.installed && !store.external && (store.installable || store.state === 'installing')) {
    const size = store.size_bytes ? ` ${formatBytes(store.size_bytes)}` : '';
    if (store.state === 'installing') rows.push({ id: 'store', name: COPY.store, text: COPY.installing, busy: true });
    else if (store.state === 'failed') rows.push({ id: 'store', name: COPY.store, text: COPY.installFailed, action: COPY.retry });
    else rows.push({ id: 'store', name: COPY.store, text: `${COPY.storeText}${size}`, action: COPY.install });
  }
  return rows;
}

/** Asks the core what this computer has. Empty when it cannot be read: nothing to offer. */
async function lookForMissing(components) {
  const asked = (promise) => Promise.resolve(promise).catch(() => null);
  const [programs, listed] = await Promise.all([asked(components.programs()), asked(components.list())]);
  return missingRows({
    git: ((programs && programs.programs) || []).find((p) => p.id === 'git') || null,
    windows: Boolean(programs && /^win/.test(String(programs.os))),
    store: ((listed && listed.components) || []).find((c) => c.id === 'neo4j') || null,
  });
}

/** The rows, drawn and kept up to date while something installs. `destroy` stops it. */
function createFirstCheck({ api, rows: first, play = () => {} }, documentRef = document) {
  const el = (tag, className, text) => {
    const node = documentRef.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  const node = el('div', 'first-check');
  let gone = false;
  let timer = null;

  async function press(id) {
    play('click');
    const done = id === 'git' ? api.components.openOfficial('git') : api.components.install('neo4j');
    await Promise.resolve(done).catch(() => null);
    refresh();
  }

  function draw(rows) {
    const held = documentRef.activeElement && documentRef.activeElement.dataset ? documentRef.activeElement.dataset.fix : null;
    node.replaceChildren(
      ...rows.map((row) => {
        const line = el('div', 'first-check-row');
        line.dataset.row = row.id;
        const words = el('span', 'first-check-words');
        words.append(el('span', 'first-check-name', row.name), el('span', 'first-check-text', row.text));
        line.append(words);
        if (row.busy) line.append(el('span', 'first-check-busy'));
        if (row.action) {
          const button = el('button', 'welcome-square welcome-square--small', row.action);
          button.type = 'button';
          button.dataset.fix = row.id;
          button.addEventListener('click', () => {
            button.disabled = true;
            press(row.id);
          });
          line.append(button);
        }
        return line;
      }),
    );
    if (held) node.querySelector(`[data-fix="${held}"]`)?.focus();
  }

  /** What was missing and no longer is stays, saying so. */
  async function refresh() {
    clearTimeout(timer);
    const missing = await lookForMissing(api.components);
    if (gone) return;
    draw(first.map((row) => missing.find((m) => m.id === row.id) || { id: row.id, name: row.name, text: COPY.installed }));
    // Git is installed outside the app and the store takes minutes.
    if (missing.length) timer = setTimeout(refresh, 1500);
  }
  draw(first);
  timer = setTimeout(refresh, 1500);
  return {
    node,
    destroy() {
      gone = true;
      clearTimeout(timer);
    },
  };
}

export { COPY as FIRST_CHECK, createFirstCheck, lookForMissing, missingRows };
