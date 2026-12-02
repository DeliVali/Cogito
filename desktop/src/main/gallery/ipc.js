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
 * Sharing has two scopes: `lan` and `internet`. An internet share is started, moved to a
 * newer version and stopped only from here, by the window, with every option checked; a
 * page view, the model or a tool has no way to reach these routes. Its page's scripts run
 * for visitors only when the window sends `scripts: true`, and a version with warnings is
 * published to a live link only with `acknowledged: true`.
 *
 * Contract: cogito-lab research/2026-12-01-artifacts/DESIGN.md, section 8, and TUNNEL.md,
 * sections 6 and 9.
 */

const fs = require('node:fs');
const path = require('node:path');
const electron = require('electron');

const { rectOf } = require('../browser/ipc');
const { safeName } = require('../browser/host');
const { PageHost } = require('./host');
const scheme = require('./scheme');

const MAX_COPIED = 2048;
// The core's redacted reason for a failed tunnel, shown behind «Detalle técnico».
const MAX_DETAIL = 4000;
const SCOPES = new Set(['lan', 'internet']);
const HOURS = new Set([1, 24]);

/** A page id the window sent, or null. */
const pageId = (value) => (scheme.isPageId(value) ? value : null);

/** A version number the window sent (an integer from 1), or null. */
const versionOf = (value) => (Number.isInteger(value) && scheme.isVersion(value) ? value : null);

// At most this many items of a list the core sends back with a refusal.
const MAX_LISTED = 50;

/** A list of plain values or `{...}` objects the core sent, cut to `MAX_LISTED`, or null. */
function listed(value) {
  return Array.isArray(value) ? value.slice(0, MAX_LISTED) : null;
}

/** A `{...}` object the core sent (a check), its lists cut to `MAX_LISTED`, or null. */
function checked(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const copy = {};
  for (const [key, item] of Object.entries(value)) copy[key] = Array.isArray(item) ? item.slice(0, MAX_LISTED) : item;
  return copy;
}

// The digest of the check the person saw: sha256 as lowercase hex (the core's own pattern),
// which the core compares with the version it would share now.
const SNAPSHOT = /^[0-9a-f]{64}$/;

/** `snapshot` of the window's options: absent, or a 64-hex string. False when it is neither. */
function snapshotOf(opts) {
  if (opts.snapshot === undefined) return undefined;
  return typeof opts.snapshot === 'string' && SNAPSHOT.test(opts.snapshot) ? opts.snapshot : false;
}

/**
 * The core's refusal as the window's `{error}`: its own code when it gave one, and its
 * `detail` when that is text (a failed tunnel's redacted last lines). The lists a refusal
 * explains itself with pass through, cut: `warnings` (`needs_ack`), `reasons`
 * (`scripts_refused`), and the new `check` of a page that changed since the person saw it
 * (`changed`). A request that ran out of time is `{error: 'timeout'}`.
 */
function refusal(error) {
  const body = error && error.payload && typeof error.payload === 'object' ? error.payload : {};
  if (error && error.code === 'timeout' && !error.status) return { error: 'timeout' };
  const code = typeof body.error === 'string' && body.error ? body.error : (error && error.message) || 'failed';
  const answer = error && error.status ? { error: code, status: error.status } : { error: code };
  if (typeof body.detail === 'string' && body.detail) answer.detail = body.detail.slice(0, MAX_DETAIL);
  // Why a tunnel failed, when the core names it (a short id, e.g. `rate_limited`).
  if (typeof body.reason === 'string' && /^[a-z_]{1,32}$/.test(body.reason)) answer.reason = body.reason;
  for (const key of ['warnings', 'reasons']) {
    const items = listed(body[key]);
    if (items) answer[key] = items;
  }
  const check = checked(body.check);
  if (check) answer.check = check;
  return answer;
}

/**
 * The options of `gallery:share`, checked and rebuilt: `{scope: 'lan'}` when none are given,
 * else `{scope, version, hours, scripts}` for the internet (`scripts` false unless the
 * window sent true), plus `snapshot`, the digest of the check the person saw, when the
 * window sent one. Answers `{error}` for anything else, so nothing the window did not mean
 * reaches the core.
 */
function shareOptions(opts) {
  if (opts === undefined || opts === null) return { scope: 'lan' };
  if (typeof opts !== 'object' || Array.isArray(opts)) return { error: 'bad options' };
  if (!SCOPES.has(opts.scope)) return { error: 'bad scope' };
  if (opts.scope === 'lan') return { scope: 'lan' };
  if (!HOURS.has(opts.hours)) return { error: 'bad hours' };
  const version = versionOf(opts.version);
  if (version === null) return { error: 'bad version' };
  if (opts.scripts !== undefined && typeof opts.scripts !== 'boolean') return { error: 'bad scripts' };
  const snapshot = snapshotOf(opts);
  if (snapshot === false) return { error: 'bad snapshot' };
  const options = { scope: 'internet', version, hours: opts.hours, scripts: opts.scripts === true };
  if (snapshot !== undefined) options.snapshot = snapshot;
  return options;
}

/**
 * The options of `gallery:share-update`, checked and rebuilt: `{acknowledged}`, false unless
 * the window sent true, plus `snapshot` when the window sent one. Answers `{error}` for
 * anything else.
 */
function updateOptions(opts) {
  if (opts === undefined || opts === null) return { acknowledged: false };
  if (typeof opts !== 'object' || Array.isArray(opts)) return { error: 'bad options' };
  if (opts.acknowledged !== undefined && typeof opts.acknowledged !== 'boolean') return { error: 'bad acknowledged' };
  const snapshot = snapshotOf(opts);
  if (snapshot === false) return { error: 'bad snapshot' };
  const options = { acknowledged: opts.acknowledged === true };
  if (snapshot !== undefined) options.snapshot = snapshot;
  return options;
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
  ipc.handle(
    'gallery:share',
    forPage((id, opts) => {
      const options = shareOptions(opts);
      if (options.error !== undefined) return options;
      return ask(() => core.sharePage(id, options));
    }),
  );
  ipc.handle(
    'gallery:unshare',
    forPage(async (id, scope) => {
      const which = scope === undefined || scope === null ? 'lan' : scope;
      if (!SCOPES.has(which)) return { error: 'bad scope' };
      const answer = await ask(() => core.unsharePage(id, which));
      return answer && answer.error !== undefined ? answer : { ok: true };
    }),
  );
  ipc.handle('gallery:share-check', forPage((id) => ask(() => core.publicShareCheck(id))));
  ipc.handle(
    'gallery:share-update',
    forPage((id, version, opts) => {
      const which = versionOf(version);
      if (which === null) return { error: 'bad version' };
      const options = updateOptions(opts);
      if (options.error !== undefined) return options;
      return ask(() => core.updatePublicShare(id, which, options));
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

module.exports = { register, exportName, pageFolder, webAddress, shareOptions, updateOptions, refusal };
