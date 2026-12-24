'use strict';

/**
 * The welcome's last step, «Abrir proyecto»: the recent projects and «Examinar…», where
 * choosing one goes straight to it, and what Cogito works better with, installed in the
 * background while the person already works. Git comes up only when it is missing.
 */

import { formatBytes } from './attachments.js';

const COPY = {
  heading: 'Abrir proyecto',
  browse: 'Examinar…',
  components: (size) => `Instalar componentes recomendados${size ? ` (${size})` : ''}`,
  names: { neo4j: 'almacén de contexto', estella: 'memoria de documentos', searxng: 'buscador web' },
  git: 'Falta Git',
  gitText: {
    windows: 'Necesario para ejecutar comandos.',
    other: 'Necesario para revisar cambios y hacer commits.',
  },
  getGit: 'Descargar',
};
/** In the order they are named. The store asks first; the others install by themselves
 * unless declined. */
const RECOMMENDED = ['neo4j', 'estella', 'searxng'];

/** What the box offers: the recommended components not here yet, with their size. Pure. */
function missingComponents(listed) {
  const found = RECOMMENDED.map((id) => (listed || []).find((c) => c.id === id)).filter(
    (c) => c && !c.installed && !c.external && (c.installable || c.state === 'installing'),
  );
  const names = found.map((c) => COPY.names[c.id]);
  const last = names.pop();
  const text = names.length ? `${names.join(', ')} y ${last}` : last || '';
  return {
    ids: found.map((c) => c.id),
    bytes: found.reduce((sum, c) => sum + (c.size_bytes || 0), 0),
    text: text.charAt(0).toUpperCase() + text.slice(1),
  };
}

/** `onOpen(path)` hears the project chosen. `destroy` stops the look for Git. */
function createFirstProject({ api, onOpen, play = () => {} }, documentRef = document) {
  const el = (tag, className, text) => {
    const node = documentRef.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  const asked = (promise) => Promise.resolve(promise).catch(() => null);
  const node = el('div', 'first-project');
  const list = el('div', 'first-project-list');
  const git = el('div', 'first-project-git');
  git.hidden = true;
  const offer = el('label', 'first-project-offer');
  offer.hidden = true;
  const box = el('input');
  box.type = 'checkbox';
  box.checked = true;
  const words = el('span', 'first-project-words');
  offer.append(box, words);
  node.append(list, git, offer);
  let gone = false;
  let opening = false;
  let timer = null;
  let missing = { ids: [] };

  /** The store is asked for; the others are already on their way, or are stopped. */
  function settleComponents() {
    for (const id of missing.ids) {
      if (box.checked) {
        if (id === 'neo4j') asked(api.components.install(id));
      } else if (id !== 'neo4j') {
        asked(api.components.cancel(id)).then(() => asked(api.components.decline(id)));
      }
    }
  }

  function open(path) {
    if (opening || !path) return;
    opening = true;
    play('select');
    settleComponents();
    onOpen(path);
  }

  function row(name, path, act) {
    const button = el('button', 'first-project-row');
    button.type = 'button';
    button.append(el('span', 'first-project-name', name));
    if (path) button.append(el('span', 'first-project-path', path));
    button.addEventListener('click', act);
    return button;
  }

  const browse = row(COPY.browse, '', async () => {
    play('click');
    const picked = await asked(api.projects.pickFolder());
    if (!gone && picked && picked.path) open(picked.path);
  });
  browse.dataset.browse = '';
  list.append(browse);

  asked(api.projects.list()).then((answer) => {
    if (gone || !answer) return;
    const recent = (answer.projects || []).filter((p) => !p.missing).slice(0, 3);
    browse.before(...recent.map((p) => row(p.name, p.display || p.path, () => open(p.path))));
  });
  asked(api.components.list()).then((answer) => {
    if (gone || !answer) return;
    missing = missingComponents(answer.components);
    offer.hidden = !missing.ids.length;
    words.replaceChildren(
      el('span', 'first-project-name', COPY.components(missing.bytes ? formatBytes(missing.bytes) : '')),
      el('span', 'first-project-text', missing.text),
    );
  });

  /** Git is installed outside the app: looked for again until it is there. */
  async function lookForGit() {
    const answer = await asked(api.components.programs());
    if (gone) return;
    const found = ((answer && answer.programs) || []).find((p) => p.id === 'git');
    git.hidden = !found || found.found;
    if (git.hidden) return;
    if (!git.firstChild) {
      const about = el('span', 'first-project-words');
      about.append(el('span', 'first-project-name', COPY.git), el('span', 'first-project-text', /^win/.test(String(answer.os)) ? COPY.gitText.windows : COPY.gitText.other));
      const get = el('button', 'welcome-square welcome-square--small', COPY.getGit);
      get.type = 'button';
      get.addEventListener('click', () => {
        play('click');
        asked(api.components.openOfficial('git'));
      });
      git.append(about, get);
    }
    timer = setTimeout(lookForGit, 1500);
  }
  lookForGit();
  return {
    node,
    focus: () => browse.focus({ preventScroll: true }),
    destroy() {
      gone = true;
      clearTimeout(timer);
    },
  };
}

export { COPY as FIRST_PROJECT, createFirstProject, missingComponents };
