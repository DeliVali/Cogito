'use strict';

/**
 * The welcome's last step: what Cogito needs to work well, what this computer already has and
 * what is missing, each with the one press that fixes it. Only the model is required, and it
 * was chosen in the step before, so «Empezar» is never held back.
 */

import { formatBytes } from './attachments.js';

const COPY = {
  heading: 'Tu equipo',
  lead: 'Cogito revisó lo que necesita. Nada de esto te detiene: puedes empezar ya.',
  looking: 'Revisando…',
  model: 'Modelo',
  git: 'Git',
  gitOk: (version) => (version ? `Versión ${version}` : 'Listo'),
  gitMissing: {
    windows: 'Falta. En Windows, Cogito corre los comandos con Git: sin él no puede compilar ni probar.',
    other: 'Falta. Sin él, el Verificador no ve los cambios exactos ni puede hacer commit.',
  },
  getGit: 'Descargar Git',
  store: 'Almacén de contexto',
  storeOk: 'Listo. Puedes volver a cualquier punto de la conversación.',
  storeMissing: (size) => `Para recordar la conversación entera y volver a un punto anterior.${size ? ` ${size}.` : ''}`,
  install: 'Instalar',
  installing: 'Instalando… Puedes empezar mientras tanto.',
  installFailed: 'No se pudo instalar. Puedes intentarlo otra vez.',
  alone: 'Búsqueda y memoria',
  aloneOk: 'Listas.',
  aloneSoon: 'Se instalan solas mientras trabajas.',
  later: 'Un modelo por puesto, Tavily, imágenes o voz: cuando quieras, en «Puestos» y con /connect.',
};

/** `{model, git: {found, version}, store, alone, windows}` as the rows shown. Pure. */
function checkRows({ model, git, store, alone, windows }) {
  const rows = [{ id: 'model', ok: Boolean(model), name: COPY.model, text: model || '' }];
  if (git) {
    rows.push(
      git.found
        ? { id: 'git', ok: true, name: COPY.git, text: COPY.gitOk(git.version) }
        : { id: 'git', ok: false, name: COPY.git, text: windows ? COPY.gitMissing.windows : COPY.gitMissing.other, action: COPY.getGit },
    );
  }
  if (store && (store.installed || store.external)) rows.push({ id: 'store', ok: true, name: COPY.store, text: COPY.storeOk });
  else if (store && store.state === 'installing') rows.push({ id: 'store', busy: true, name: COPY.store, text: COPY.installing });
  else if (store && store.installable) {
    const size = store.size_bytes ? formatBytes(store.size_bytes) : '';
    rows.push({ id: 'store', name: COPY.store, text: store.state === 'failed' ? COPY.installFailed : COPY.storeMissing(size), action: COPY.install });
  }
  if (alone.length) {
    const done = alone.every((c) => c.installed || c.external);
    rows.push({ id: 'alone', ok: done, busy: !done, name: COPY.alone, text: done ? COPY.aloneOk : COPY.aloneSoon });
  }
  return rows;
}

/** The rows, drawn and kept up to date while something installs. `destroy` stops it. */
function createFirstCheck({ api, model, play = () => {} }, documentRef = document) {
  const el = (tag, className, text) => {
    const node = documentRef.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  const node = el('div', 'first-check');
  const list = el('div', 'first-check-rows');
  list.append(el('span', 'welcome-note', COPY.looking));
  node.append(list, el('span', 'welcome-note', COPY.later));
  let gone = false;
  let timer = null;

  const asked = (promise) => Promise.resolve(promise).catch(() => null);

  async function press(id) {
    play('click');
    if (id === 'git') await asked(api.components.openOfficial('git'));
    if (id === 'store') await asked(api.components.install('neo4j'));
    refresh();
  }

  function draw(rows) {
    const held = documentRef.activeElement && documentRef.activeElement.dataset ? documentRef.activeElement.dataset.fix : null;
    list.replaceChildren(
      ...rows.map((row) => {
        const line = el('div', 'first-check-row');
        line.dataset.row = row.id;
        const mark = el('span', `first-check-mark${row.ok ? ' is-ok' : row.busy ? ' is-busy' : ' is-missing'}`, row.ok ? '✓' : row.busy ? '' : '○');
        mark.setAttribute('aria-hidden', 'true');
        const words = el('span', 'first-check-words');
        words.append(el('span', 'first-check-name', row.name), el('span', 'first-check-text', row.text));
        line.append(mark, words);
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
    if (held) list.querySelector(`[data-fix="${held}"]`)?.focus();
  }

  async function refresh() {
    clearTimeout(timer);
    const [programs, components] = await Promise.all([asked(api.components.programs()), asked(api.components.list())]);
    if (gone) return;
    const listed = (components && components.components) || [];
    const rows = checkRows({
      model,
      git: ((programs && programs.programs) || []).find((p) => p.id === 'git') || null,
      windows: Boolean(programs && /^win/.test(String(programs.os))),
      store: listed.find((c) => c.id === 'neo4j') || null,
      alone: listed.filter((c) => (c.id === 'searxng' || c.id === 'estella') && (c.installable || c.installed)),
    });
    draw(rows);
    // Git is installed outside, and the rest takes minutes: looked at again while anything
    // is not there yet.
    if (rows.some((row) => !row.ok)) timer = setTimeout(refresh, 1500);
  }
  refresh();
  return {
    node,
    destroy() {
      gone = true;
      clearTimeout(timer);
    },
  };
}

export { COPY as FIRST_CHECK, checkRows, createFirstCheck };
