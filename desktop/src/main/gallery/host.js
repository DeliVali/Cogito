'use strict';

/**
 * The gallery's pages in the app's window: one WebContentsView per open page, owned here.
 *
 * A page is model-written HTML, so it runs only in a sandboxed view with no preload and no
 * node, on a partition of its own per project (never the browser tabs' or the UI's: a
 * session has one webRequest listener, and the browser's would let a page reach the web).
 * That partition serves `cogito-page:` by asking the core with the token held in main, and
 * loads nothing else but data:, blob:, about: and https to the allowed hosts (scheme.js).
 * Permissions and devices are denied and downloads cancelled. The partition's proxy is one
 * nothing listens on, bypassed only for the allowed hosts, and WebRTC may send no UDP outside
 * a proxy, so a page's peer connection reaches no STUN or TURN server (webRequest never sees
 * it, and CSP connect-src does not cover it). Pages raise no alert or confirm dialog.
 *
 * A page stays on its own origin. An http(s) address it tries to open or go to is offered
 * to the window (`onLink`), and only an offered address may be opened in the system browser
 * (`openLink`). At most `MAX_VIEWS` views live: the shown one and the most recently shown
 * hidden ones, muted; the oldest hidden one is closed, so a gallery costs no more than three
 * renderers however many pages it has.
 *
 * Contract: cogito-lab research/2026-12-01-artifacts/DESIGN.md, section 8.
 */

const crypto = require('node:crypto');

const { TAB_PREFERENCES, cleanUserAgent } = require('../browser/host');
const { shortcutOf } = require('../browser/shortcuts');
const scheme = require('./scheme');

const MAX_VIEWS = 3;
/** Chromium's net error for a navigation that was cancelled or replaced: not a failure. */
const ERR_ABORTED = -3;
const DEFAULT_RECT = { x: 0, y: 0, width: 1280, height: 800 };
/** The newest addresses a page offered, any of which the window may open. */
const MAX_OFFERED = 50;
/** One page may offer an address at most this often; a page that loops gets no more. */
const OFFER_MS = 250;
/** The core's answer for one file: no file of a version is larger (DESIGN section 2). */
const FILE_TIMEOUT_MS = 60_000;

/**
 * Every view's preferences: the browser tabs' (sandbox, isolation, no node, no webview), and
 * no JavaScript dialogs. A page has no debugger to dismiss one, and a native alert, even from
 * a hidden view, takes the focus from the app's window.
 */
const PAGE_PREFERENCES = Object.freeze({ ...TAB_PREFERENCES, disableDialogs: true });

/** A proxy on the discard port, where nothing listens: what goes through it fails. */
const DEAD_PROXY = 'http://127.0.0.1:9';
/** WebRTC sends UDP only through a proxy, which a page's partition never has. */
const WEBRTC_POLICY = 'disable_non_proxied_udp';

/** The core's headers a page response keeps. */
const PASSED_HEADERS = ['content-type', 'content-length', 'etag', 'cache-control', 'content-security-policy', 'referrer-policy'];

/** The partition of a project's pages. */
function partitionFor(root) {
  const digest = crypto.createHash('sha256').update(String(root)).digest('hex');
  return `persist:cogito-pages-${digest.slice(0, 16)}`;
}

/** An empty answer for anything that is not a page file. */
function notFound() {
  return new Response(null, {
    status: 404,
    headers: { 'Content-Security-Policy': scheme.PAGE_CSP, 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer' },
  });
}

/** `headers` (a Headers or a plain object) as a lower-cased lookup. */
function headerOf(headers, name) {
  if (!headers) return null;
  if (typeof headers.get === 'function') return headers.get(name);
  for (const key of Object.keys(headers)) if (key.toLowerCase() === name) return headers[key];
  return null;
}

class PageHost {
  /**
   * `electron`: `{WebContentsView, session}` (a fake in the lab). `core` answers
   * `pageFile(id, version, path, {ifNoneMatch, method})` and holds `sessionId`. `getRoot()`
   * is the open project. `onState({id, state})` and `onLink({id, url})` reach the window.
   */
  constructor({ window, electron, core, getRoot, onState = () => {}, onLink = () => {}, log = () => {}, platform = process.platform }) {
    this.window = window;
    this.electron = electron;
    this.core = core;
    this.getRoot = getRoot;
    this.onState = onState;
    this.onLink = onLink;
    this.log = log;
    this.platform = platform;
    this.views = new Map(); // page id -> {id, view, wc, version, used}
    this.byContents = new Map(); // webContents id -> page id
    this.prepared = new Map(); // session -> project root
    this.proxied = new Map(); // session -> {done, ok, promise}: its dead proxy is set
    this.hardened = new WeakSet();
    this.current = null;
    this.area = null;
    this.rect = { ...DEFAULT_RECT };
    this.used = 0;
    this.offered = [];
    this.lastOffer = new Map(); // page id -> time of its last offer
    // A reloaded window draws «Hilo» again: no page may stay painted over it.
    const ui = window.webContents;
    if (ui && typeof ui.on === 'function') {
      ui.on('did-start-navigation', (details) => {
        if (details && details.isMainFrame && !details.isSameDocument) this.setBounds(null, null);
      });
      ui.on('did-navigate', () => this.setBounds(null, null));
    }
  }

  // -- the partition ----------------------------------------------------------------------

  /** The project's partition, hardened once. */
  sessionFor(root) {
    const ses = this.electron.session.fromPartition(partitionFor(root));
    if (this.prepared.has(ses)) return ses;
    this.prepared.set(ses, root);
    this.proxied.set(ses, this.deadProxy(ses));
    ses.setUserAgent(cleanUserAgent(ses.getUserAgent()));
    ses.protocol.handle(scheme.SCHEME, (request) => this.serve(request, root));
    ses.webRequest.onBeforeRequest((details, callback) => {
      const page = this.byContents.get(details.webContentsId) || null;
      callback({ cancel: !scheme.allowRequest(details.url, details.resourceType, page) });
    });
    ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
    ses.setPermissionCheckHandler(() => false);
    if (typeof ses.setDevicePermissionHandler === 'function') ses.setDevicePermissionHandler(() => false);
    for (const event of ['select-hid-device', 'select-serial-port', 'select-usb-device']) {
      ses.on(event, (e, _details, callback) => {
        e.preventDefault();
        callback();
      });
    }
    // A page saves nothing: export is the window's, through the core.
    ses.on('will-download', (e) => e.preventDefault());
    return ses;
  }

  /**
   * Sends the partition's traffic to a proxy nothing listens on, except the allowed hosts,
   * which still load directly. A TCP TURN server or anything else proxied then fails. A page
   * loads only once this is set; if it cannot be set, no page of the partition loads.
   */
  deadProxy(ses) {
    const gate = { done: false, ok: false, promise: null };
    let pending;
    try {
      pending = Promise.resolve(
        ses.setProxy({ mode: 'fixed_servers', proxyRules: DEAD_PROXY, proxyBypassRules: scheme.ALLOWED_HOSTS.join(',') }),
      );
    } catch (error) {
      pending = Promise.reject(error);
    }
    gate.promise = pending.then(
      () => {
        gate.done = true;
        gate.ok = true;
        return true;
      },
      (error) => {
        this.log(`page proxy: ${error && error.message}`);
        gate.done = true;
        return false;
      },
    );
    return gate;
  }

  /** Loads `url` in `entry` once its partition's proxy is set, unless a newer version was asked. */
  load(entry, ses, url) {
    const version = entry.version;
    const go = (ok) => {
      if (entry.wc.isDestroyed() || entry.version !== version) return;
      if (!ok) return this.state(entry.id, 'failed');
      entry.wc.loadURL(url).catch(() => {});
    };
    const gate = this.proxied.get(ses);
    if (!gate) return go(false);
    if (gate.done) return go(gate.ok);
    gate.promise.then(go);
  }

  /** Whether `contents` shows one of the gallery's pages. */
  owns(contents) {
    return Boolean(contents && contents.session && this.prepared.has(contents.session));
  }

  /**
   * One file of a page, from the core's route 3: its status, the headers a page needs and
   * the body as it streams. Only a project still open is served; anything else is a 404.
   */
  async serve(request, root) {
    try {
      const target = scheme.parsePageUrl(request.url);
      const method = String(request.method || 'GET').toUpperCase();
      if (!target || (method !== 'GET' && method !== 'HEAD')) return notFound();
      if (this.getRoot() !== root || !this.core.sessionId) return notFound();
      const ifNoneMatch = request.headers && typeof request.headers.get === 'function' ? request.headers.get('if-none-match') : null;
      const answer = await this.core.pageFile(target.id, target.version, target.path, {
        ifNoneMatch: ifNoneMatch || null,
        method,
        timeoutMs: FILE_TIMEOUT_MS,
      });
      if (!answer || (answer.status !== 200 && answer.status !== 304)) {
        if (answer && answer.body && typeof answer.body.cancel === 'function') answer.body.cancel().catch(() => {});
        return notFound();
      }
      const headers = new Headers();
      for (const name of PASSED_HEADERS) {
        const value = headerOf(answer.headers, name);
        if (value !== null && value !== undefined && value !== '') headers.set(name, String(value));
      }
      if (!headers.has('content-security-policy')) headers.set('content-security-policy', scheme.PAGE_CSP);
      if (!headers.has('referrer-policy')) headers.set('referrer-policy', 'no-referrer');
      headers.set('x-content-type-options', 'nosniff');
      const bodyless = answer.status === 304 || method === 'HEAD';
      if (bodyless && answer.body && typeof answer.body.cancel === 'function') answer.body.cancel().catch(() => {});
      return new Response(bodyless ? null : answer.body, { status: answer.status, headers });
    } catch (error) {
      this.log(`page file: ${error && error.message}`);
      return notFound();
    }
  }

  // -- views ------------------------------------------------------------------------------

  /** What every page view gets. Idempotent. */
  harden(contents, id) {
    if (this.hardened.has(contents)) return;
    this.hardened.add(contents);
    contents.setWebRTCIPHandlingPolicy(WEBRTC_POLICY);
    contents.setWindowOpenHandler((details) => {
      this.offer(id, details && details.url);
      return { action: 'deny' };
    });
    const stay = (e, url, isMainFrame) => {
      if (scheme.sameOrigin(url, id)) return;
      // A frame inside the page may hold data:, blob: and about: documents (its CSP decides).
      if (isMainFrame === false && /^(data|blob|about):/i.test(String(url || ''))) return;
      e.preventDefault();
      this.offer(id, url);
    };
    contents.on('will-navigate', (e, url) => stay(e, (e && e.url) || url, true));
    contents.on('will-frame-navigate', (e) => stay(e, e.url, e.isMainFrame !== false));
    contents.on('will-redirect', (e, url) => stay(e, (e && e.url) || url, !(e && e.isMainFrame === false)));
    contents.on('will-attach-webview', (e) => e.preventDefault());
    contents.on('certificate-error', (e, _url, _error, _certificate, callback) => {
      e.preventDefault();
      callback(false);
    });
    contents.on('select-bluetooth-device', (e, _devices, callback) => {
      e.preventDefault();
      callback('');
    });
    // A page's «leave this page?» never holds a close or a reload.
    contents.on('will-prevent-unload', (e) => e.preventDefault());
    // The app's own shortcuts still work while a page has the focus (as in browser tabs).
    contents.on('before-input-event', (e, input) => this.shortcut(e, input));
  }

  /** Hands one of the app's shortcuts typed in a page to the window, as if typed there. */
  shortcut(e, input) {
    const keys = shortcutOf(input, this.platform);
    if (!keys) return;
    e.preventDefault();
    const ui = this.window.webContents;
    if (this.window.isDestroyed() || ui.isDestroyed()) return;
    ui.focus();
    ui.send('browser:shortcut', keys);
  }

  /** Tells the window a page tried to reach `url`, when it is an http(s) address. */
  offer(id, url) {
    const href = scheme.offerable(url);
    if (!href) return;
    const now = Date.now();
    if (now - (this.lastOffer.get(id) || 0) < OFFER_MS) return;
    this.lastOffer.set(id, now);
    this.offered = this.offered.filter((u) => u !== href);
    this.offered.push(href);
    if (this.offered.length > MAX_OFFERED) this.offered.shift();
    this.onLink({ id, url: href });
  }

  /** Whether `url` is an address a page offered. */
  wasOffered(url) {
    return typeof url === 'string' && this.offered.includes(url);
  }

  state(id, value) {
    this.onState({ id, state: value });
  }

  /** A new view for page `id`, closing the oldest hidden view past the limit. */
  create(id, root) {
    while (this.views.size >= MAX_VIEWS) {
      const oldest = [...this.views.values()].filter((v) => v.id !== this.current && v.id !== id).sort((a, b) => a.used - b.used)[0];
      if (!oldest) break;
      this.close(oldest.id);
    }
    const ses = this.sessionFor(root);
    const view = new this.electron.WebContentsView({ webPreferences: { ...PAGE_PREFERENCES, session: ses } });
    const wc = view.webContents;
    const entry = { id, view, wc, ses, version: null, used: 0 };
    this.views.set(id, entry);
    this.byContents.set(wc.id, id);
    this.harden(wc, id);
    if (typeof wc.setAudioMuted === 'function') wc.setAudioMuted(true);
    wc.on('render-process-gone', () => this.state(id, 'crashed'));
    wc.on('unresponsive', () => this.state(id, 'unresponsive'));
    wc.on('responsive', () => this.state(id, 'ready'));
    wc.on('did-finish-load', () => this.state(id, 'ready'));
    wc.on('did-fail-load', (_e, code, _description, _url, isMainFrame) => {
      if (isMainFrame === false || code === ERR_ABORTED) return;
      this.state(id, 'failed');
    });
    wc.once('destroyed', () => {
      if (this.views.get(id) === entry) this.forget(entry);
    });
    view.setBounds(this.rect);
    view.setVisible(false);
    this.window.contentView.addChildView(view);
    return entry;
  }

  /** Shows page `id` at `version` (`'latest'` or a number) where the window's area is. */
  show(id, version = 'latest') {
    if (!scheme.isPageId(id) || !scheme.isVersion(version)) return { error: 'bad page' };
    const root = this.getRoot();
    if (!root) return { error: 'no project' };
    let entry = this.views.get(id);
    if (!entry || entry.wc.isDestroyed()) entry = this.create(id, root);
    this.used += 1;
    entry.used = this.used;
    if (entry.version !== version) {
      entry.version = version;
      this.load(entry, entry.ses, scheme.pageUrl(id, version));
    }
    this.current = id;
    this.layout();
    return { ok: true };
  }

  /** No page is shown. */
  hide() {
    this.current = null;
    this.layout();
    return { ok: true };
  }

  /**
   * The window's area for page `id` (CSS px of the window's page, scaled by its zoom as the
   * browser tabs are); null hides every page.
   */
  setBounds(id, rect) {
    if (!id || !rect) {
      this.area = null;
    } else {
      const zoom = typeof this.window.webContents.getZoomFactor === 'function' ? this.window.webContents.getZoomFactor() : 1;
      this.rect = {
        x: Math.round(rect.x * zoom),
        y: Math.round(rect.y * zoom),
        width: Math.max(0, Math.round(rect.width * zoom)),
        height: Math.max(0, Math.round(rect.height * zoom)),
      };
      this.area = this.rect;
      this.current = id;
    }
    this.layout();
    return { ok: true };
  }

  /** The current page in the area, every other one hidden and muted. */
  layout() {
    const shown = this.area && this.current ? this.current : null;
    for (const entry of this.views.values()) {
      if (entry.wc.isDestroyed()) continue;
      const visible = entry.id === shown;
      entry.view.setBounds(this.rect);
      entry.view.setVisible(visible);
      if (typeof entry.wc.setAudioMuted === 'function') entry.wc.setAudioMuted(!visible);
    }
  }

  reload(id) {
    const entry = this.views.get(id);
    if (entry && !entry.wc.isDestroyed()) entry.wc.reload();
    return { ok: true };
  }

  forget(entry) {
    this.views.delete(entry.id);
    this.byContents.delete(entry.wc.id);
    this.lastOffer.delete(entry.id);
    try {
      this.window.contentView.removeChildView(entry.view);
    } catch {
      // the window is gone
    }
  }

  close(id) {
    const entry = this.views.get(id);
    if (!entry) return { ok: true };
    this.forget(entry);
    if (this.current === id) this.current = null;
    if (!entry.wc.isDestroyed()) entry.wc.close();
    return { ok: true };
  }

  closeAll() {
    for (const id of [...this.views.keys()]) this.close(id);
    this.current = null;
    this.offered = [];
  }

  /** A deleted page's storage goes with it: its origin's data in the project's partition. */
  async clearStorage(id) {
    const root = this.getRoot();
    if (!root || !scheme.isPageId(id)) return;
    const ses = this.sessionFor(root);
    try {
      await ses.clearStorageData({ origin: `${scheme.SCHEME}://${id}` });
    } catch (error) {
      this.log(`clear storage: ${error && error.message}`);
    }
  }
}

module.exports = { PageHost, MAX_VIEWS, PAGE_PREFERENCES, DEAD_PROXY, WEBRTC_POLICY, partitionFor };
