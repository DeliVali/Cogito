'use strict';

/**
 * The gallery's channels to the window, and the one object the rest of main uses.
 *
 * The window draws the gallery and each page's bar; main owns the page views (host.js) and
 * asks the core for everything else with the token it holds: the list, a page's record,
 * deleting, sharing and exporting. Only the app's own window may ask, every argument is
 * checked here, and an answer is a value or `{error}`, never a throw. Main pushes
 * `gallery:link` (`{id, url}`, an address a page tried to open, which only
 * `gallery:open-link` may then open) and `gallery:state` (`{id, state}`: `ready`, `failed`,
 * `crashed` or `unresponsive`).
 *
 * Contract: cogito-lab research/2026-12-01-artifacts/DESIGN.md, section 8.
 */

const fs = require('node:fs');
const path = require('node:path');
const electron = require('electron');

const { rectOf } = require('../browser/ipc');
const { safeName } = require('../browser/host');
const { PageHost } = require('./host');
const scheme = require('./scheme');

const MAX_COPIED = 2048;

/** A page id the window sent, or null. */
const pageId = (value) => (scheme.isPageId(value) ? value : null);

/** The core's refusal as the window's `{error}`: its own code when it gave one. */
function refusal(error) {
  const body = error && error.payload && typeof error.payload === 'object' ? error.payload : {};
  const code = typeof body.error === 'string' && body.error ? body.error : (error && error.message) || 'failed';
  return error && error.status ? { error: code, status: error.status } : { error: code };
}

/** The file name an export is offered under: the core's, as a plain `.html` name. */
function exportName(filename, id) {
  let name = safeName(typeof filename === 'string' ? filename : '');
  if (name === 'download') name = `page-${id}`;
  if (!/\.html?$/i.test(name)) name = `${name}.html`;
  return name;
}

/** An http(s) URL of at most `MAX_COPIED` characters, or null. */
function webAddress(value) {
  if (typeof value !== 'string' || value.length > MAX_COPIED) return null;
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:' ? value : null;
  } catch {
    return null;
  }
}

/**
 * `<project>/.cogito/pages/<id>`, checked: the id is a page id and the folder resolves,
 * through any link, inside the project's own pages folder. Throws otherwise.
 */
function pageFolder(root, id) {
  if (!root) throw new Error('no project');
  const pages = path.join(root, '.cogito', 'pages');
  const folder = path.join(pages, id);
  const realPages = fs.realpathSync(pages);
  if (realPages !== path.join(fs.realpathSync(root), '.cogito', 'pages')) throw new Error('not under the project');
  const real = fs.realpathSync(folder);
  if (path.dirname(real) !== realPages || !fs.statSync(real).isDirectory()) throw new Error('not a page folder');
  return real;
}

function register({
  window,
  core,
  getRoot,
  ipc = electron.ipcMain,
  modules = null,
  shell = null,
  clipboard = null,
  dialog = null,
  app = null,
  log = (message) => process.stderr.write(`[gallery] ${message}\n`),
  platform = process.platform,
}) {
  // Electron's pieces are read when used, so a fake without them can still register.
  const pick = (given, name) => given || electron[name];
  const send = (channel, payload) => {
    if (!window.isDestroyed()) window.webContents.send(channel, payload);
  };
  const host = new PageHost({
    window,
    electron: modules || {
      get WebContentsView() {
        return electron.WebContentsView;
      },
      get session() {
        return electron.session;
      },
    },
    core,
    getRoot,
    log,
    platform,
    onState: (state) => send('gallery:state', state),
    onLink: (link) => send('gallery:link', link),
  });

  const fromWindow = (fn) => async (event, ...args) => {
    if (!event || event.sender !== window.webContents) return { error: 'not allowed' };
    try {
      return await fn(...args);
    } catch (error) {
      return { error: (error && error.message) || 'failed' };
    }
  };
  const forPage = (fn) =>
    fromWindow((id, ...rest) => {
      const page = pageId(id);
      if (!page) return { error: 'bad page' };
      return fn(page, ...rest);
    });
  // A call to the core: its refusal is an answer, never a throw.
  const ask = async (fn) => {
    if (!core.sessionId) return { error: 'no session' };
    try {
      return await fn();
    } catch (error) {
      return refusal(error);
    }
  };

  ipc.handle(
    'gallery:list',
    fromWindow(() => (core.sessionId ? ask(() => core.pages()) : { available: false, pages: [] })),
  );
  ipc.handle('gallery:page', forPage((id) => ask(() => core.page(id))));
  ipc.handle(
    'gallery:show',
    forPage((id, version = 'latest') => {
      const which = version === undefined || version === null ? 'latest' : version;
      if (!scheme.isVersion(which)) return { error: 'bad version' };
      return host.show(id, which);
    }),
  );
  ipc.handle('gallery:hide', fromWindow(() => host.hide()));
  ipc.handle(
    'gallery:bounds',
    fromWindow((id, rect) => {
      const shown = id === null || id === undefined ? null : pageId(id);
      if (shown === null && id !== null && id !== undefined) return { error: 'bad page' };
      const area = rectOf(rect === undefined ? null : rect);
      if (area === undefined) return { error: 'bad rect' };
      return host.setBounds(area ? shown : null, area);
    }),
  );
  ipc.handle('gallery:reload', forPage((id) => host.reload(id)));
  ipc.handle('gallery:close', forPage((id) => host.close(id)));
  ipc.handle(
    'gallery:delete',
    forPage(async (id) => {
      const answer = await ask(() => core.deletePage(id));
      if (answer && answer.error !== undefined) return answer;
      host.close(id);
      await host.clearStorage(id);
      return { ok: true };
    }),
  );
  ipc.handle('gallery:share', forPage((id) => ask(() => core.sharePage(id))));
  ipc.handle(
    'gallery:unshare',
    forPage(async (id) => {
      const answer = await ask(() => core.unsharePage(id));
      return answer && answer.error !== undefined ? answer : { ok: true };
    }),
  );
  ipc.handle(
    'gallery:export',
    forPage(async (id, version) => {
      if (version !== undefined && version !== null && !(Number.isInteger(version) && scheme.isVersion(version))) {
        return { error: 'bad version' };
      }
      const page = await ask(() => core.exportPage(id, version === undefined || version === null ? null : version));
      if (page && page.error !== undefined) return page;
      const name = exportName(page.filename, id);
      const chosen = await pick(dialog, 'dialog').showSaveDialog(window, {
        defaultPath: path.join(pick(app, 'app').getPath('downloads'), name),
        filters: [{ name: 'HTML', extensions: ['html'] }],
      });
      if (!chosen || chosen.canceled || !chosen.filePath) return { canceled: true };
      await fs.promises.writeFile(chosen.filePath, page.bytes);
      return { ok: true, path: chosen.filePath };
    }),
  );
  ipc.handle(
    'gallery:copy',
    fromWindow((url) => {
      const address = webAddress(url);
      if (!address) return { error: 'bad url' };
      pick(clipboard, 'clipboard').writeText(address);
      return { ok: true };
    }),
  );
  ipc.handle(
    'gallery:reveal',
    forPage((id) => {
      let folder;
      try {
        folder = pageFolder(getRoot(), id);
      } catch {
        return { error: 'not_found' };
      }
      pick(shell, 'shell').showItemInFolder(folder);
      return { ok: true };
    }),
  );
  ipc.handle(
    'gallery:open-link',
    fromWindow(async (url) => {
      if (typeof url !== 'string' || !host.wasOffered(url)) return { error: 'not offered' };
      await pick(shell, 'shell').openExternal(url);
      return { ok: true };
    }),
  );

  let followedRoot = null;
  return {
    host,
    /** A project switch, a reset or a quit: every page view goes. */
    closeAll: () => host.closeAll(),
    /** A new session: views of another project go. */
    sessionChanged: (_sessionId, root) => {
      if (root !== followedRoot) host.closeAll();
      followedRoot = root;
    },
    owns: (contents) => host.owns(contents),
  };
}

module.exports = { register, exportName, pageFolder, webAddress };
