'use strict';

/**
 * The artifacts' panes (design 2026-12-01): the gallery of the project's pages, and for each
 * page its bar and page area. A page is model-written HTML, so the renderer never draws it:
 * main paints it in a view of its own over the page area, and this module only says where the
 * area is.
 *
 * - The gallery: one row per page, newest first (title, HTML or SVG, version, when it was
 *   updated, «Compartido»). A row opens the page's tab (`deps.onOpen(id)`).
 * - A page's bar: the title, the version picker («Más reciente» or an older one), «Compartir»,
 *   «Exportar» and a «⋯» menu with «Mostrar en carpeta» and «Eliminar». Deleting asks inline
 *   («¿Eliminar este artefacto?») and goes through `deps.onRemove(id)`.
 * - «Compartir» opens a panel with two modes, «Tu red» and «Internet». «Tu red» is the link,
 *   «Copiar», the QR the core drew (`qr.bits`, one SVG `rect` per dark module, four modules of
 *   quiet zone) and «Dejar de compartir». «Internet» is `gallery-internet.js`: the check, the
 *   download of the tunnel, the link and its expiry. A page shared over the internet carries an
 *   «Internet» badge in its bar and its gallery row.
 * - A link the page tried to open is offered in a line under the bar («Abrir enlace»); a page
 *   that crashed, stopped answering or did not load says so over the area, with «Recargar».
 * - While a page tab is shown its area's rect (CSS px from the window's top left) goes to
 *   main with `api.bounds(id, rect)`: when shown, when the area changes size (debounced) and
 *   when the window resizes. `api.bounds(null, null)` hides the page while a menu or dialog is
 *   open over the window (`COVERS`, the browser tabs' rule: a native view paints above the
 *   DOM). `hide()` is leaving the tab for another. On creation and in `clear` the page is
 *   hidden once, whatever was sent before.
 *
 * Every model-chosen string (a title, a link) goes through `escapeControlChars` and reaches
 * the page by `textContent`, never as HTML.
 *
 * `api` is `window.cogito.gallery`. `deps`: `onOpen(id)`, `onRemove(id)` -> a promise of main's
 * answer, `onShareChange(id, shared)`, `installTunnel()` -> a promise of the component
 * installer's answer, `now()`. `windowRef` gives the timers and observers (the
 * tests' fakes).
 */

import { GALLERY } from './strings.js';
import { escapeControlChars } from './sanitize.js';
import { formatResumeDate } from './format.js';
import { PAGE_ID } from './tool-rows.js';
import { COVERS, RESIZE_MS, hostOf } from './browser-view.js';
import { createInternetShare } from './gallery-internet.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
/** The quiet zone round a QR code, in modules (ISO/IEC 18004's four). */
const QUIET_ZONE = 4;
/** The largest QR the core draws is version 40, 177 modules a side. */
const QR_MAX_SIZE = 177;
/** How long a «Copiado» or an export's result stays up. */
const FLASH_MS = 3000;
const MENU_WIDTH = 200;
/** How long «Abrir enlace» stays off after a link is offered: the notice moves the page view,
 * and a click aimed at the page must not land on it. A choice, not a measurement. */
const LINK_ARM_MS = 800;

function el(doc, tag, className, text) {
  const node = doc.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function svgEl(doc, tag) {
  return typeof doc.createElementNS === 'function' ? doc.createElementNS(SVG_NS, tag) : doc.createElement(tag);
}

/** A node's rect in whole CSS px, or null when it has no area. */
function rectOf(node) {
  const box = node.getBoundingClientRect();
  const rect = { x: Math.round(box.left), y: Math.round(box.top), width: Math.round(box.width), height: Math.round(box.height) };
  return rect.width > 0 && rect.height > 0 ? rect : null;
}

/** What a page is called: its title, or «Sin título». */
function titleOf(page) {
  return escapeControlChars((page && page.title) || '') || GALLERY.untitled;
}

/** «18:09» for today, «30 sept, 18:09» for another day, '' when unreadable. */
function whenLabel(iso, now) {
  const when = Date.parse(iso);
  if (!Number.isFinite(when)) return '';
  const date = new Date(when);
  const today = new Date(now);
  if (date.getFullYear() === today.getFullYear() && date.getMonth() === today.getMonth() && date.getDate() === today.getDate()) {
    return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
  }
  return formatResumeDate(iso);
}

/** The core's `qr`, `{size, bits}`, when its bits are exactly one `0` or `1` per module. */
function qrModel(qr) {
  if (!qr || typeof qr !== 'object') return null;
  const { size, bits } = qr;
  if (!Number.isInteger(size) || size < 1 || size > QR_MAX_SIZE) return null;
  if (typeof bits !== 'string' || bits.length !== size * size || /[^01]/.test(bits)) return null;
  return { size, bits };
}

/** The QR as an SVG: a `rect` for each dark module, inside a quiet zone. The ground and the
 * ink are the stylesheet's (always white and black, in either theme: scanners need it). */
function buildQr(doc, qr) {
  const total = qr.size + QUIET_ZONE * 2;
  const svg = svgEl(doc, 'svg');
  svg.setAttribute('class', 'gallery-qr');
  svg.setAttribute('viewBox', `0 0 ${total} ${total}`);
  svg.setAttribute('role', 'img');
  svg.setAttribute('aria-label', GALLERY.qr);
  svg.setAttribute('shape-rendering', 'crispEdges');
  for (let index = 0; index < qr.bits.length; index += 1) {
    if (qr.bits[index] !== '1') continue;
    const rect = svgEl(doc, 'rect');
    rect.setAttribute('x', String((index % qr.size) + QUIET_ZONE));
    rect.setAttribute('y', String(Math.floor(index / qr.size) + QUIET_ZONE));
    rect.setAttribute('width', '1');
    rect.setAttribute('height', '1');
    svg.append(rect);
  }
  return svg;
}

/** Plain data (summaries) compared by value, whatever the order of keys. */
function sameData(a, b) {
  if (a === b) return true;
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  const keys = Object.keys(a);
  if (keys.length !== Object.keys(b).length) return false;
  return keys.every((key) => Object.prototype.hasOwnProperty.call(b, key) && sameData(a[key], b[key]));
}

const isWebUrl = (url) => typeof url === 'string' && /^https?:\/\//i.test(url);

function createGalleryView({ api, play = () => {}, documentRef = document, windowRef = globalThis, deps = {} }) {
  const doc = documentRef;
  const win = windowRef;
  /** id -> the page's pane and what it knows (see `build`). */
  const pages = new Map();
  /** The summaries the gallery lists, newest first. */
  let summaries = [];
  /** The page on screen, or null. */
  let shown = null;
  let covered = false;
  /** The last bounds sent, so the same rect is not sent again. */
  let sent = null;
  let timer = null;
  let sizeObserver = null;
  let coverObservers = [];
  /** The «⋯» menu on the body, or null. */
  let menu = null;
  let menuOf = null;

  /** One of main's operations, as a promise of its answer that never rejects. */
  function call(name, ...args) {
    if (!api || typeof api[name] !== 'function') return Promise.resolve({ error: 'unavailable' });
    // Sent now, not on a later tick: `show` and `bounds` must reach main in the order given.
    try {
      return Promise.resolve(api[name](...args)).catch(() => ({ error: 'failed' }));
    } catch {
      return Promise.resolve({ error: 'failed' });
    }
  }

  const now = () => (deps.now ? deps.now() : Date.now());

  // ---------- where the page goes ----------
  function send(id, rect) {
    const key = id && rect ? `${id} ${rect.x} ${rect.y} ${rect.width} ${rect.height}` : '';
    if (key === sent) return;
    sent = key;
    call('bounds', id && rect ? id : null, id && rect ? rect : null);
  }

  /** Sends where the shown page goes now, or hides it. */
  function place() {
    win.clearTimeout(timer);
    timer = null;
    const page = shown ? pages.get(shown) : null;
    const visible = page && !covered && !page.state && page.area.isConnected !== false;
    const rect = visible ? rectOf(page.area) : null;
    send(rect ? shown : null, rect);
  }

  function schedule() {
    win.clearTimeout(timer);
    timer = win.setTimeout(place, RESIZE_MS);
  }

  function isCovered() {
    return Boolean(doc.querySelector && doc.querySelector(COVERS));
  }

  /** A menu or dialog opened or closed: the page goes away or comes back at once. */
  function recheck() {
    if (!shown) return;
    covered = isCovered();
    place();
  }

  function watch(page) {
    unwatch();
    if (typeof win.ResizeObserver === 'function') {
      sizeObserver = new win.ResizeObserver(schedule);
      sizeObserver.observe(page.area);
    }
    // Menus and popovers are added to the body and removed; dialogs are shown and hidden.
    if (typeof win.MutationObserver === 'function' && doc.body) {
      const children = new win.MutationObserver(recheck);
      children.observe(doc.body, { childList: true });
      const shownState = new win.MutationObserver(recheck);
      shownState.observe(doc.body, { subtree: true, attributes: true, attributeFilter: ['hidden', 'aria-modal'] });
      coverObservers = [children, shownState];
    }
    if (win.addEventListener) win.addEventListener('resize', schedule);
  }

  function unwatch() {
    if (sizeObserver) sizeObserver.disconnect();
    sizeObserver = null;
    for (const observer of coverObservers) observer.disconnect();
    coverObservers = [];
    if (win.removeEventListener) win.removeEventListener('resize', schedule);
  }

  // ---------- small lines under the bar ----------
  function flash(page, text) {
    page.flash.textContent = text;
    page.flash.hidden = !text;
    win.clearTimeout(page.flashTimer);
    page.flashTimer = text ? win.setTimeout(() => flash(page, ''), FLASH_MS) : null;
  }

  function drawState(page) {
    const state = page.state;
    page.stateBox.hidden = !state;
    page.stateText.textContent = state === 'failed' ? GALLERY.loadFailed : state ? GALLERY.unresponsive : '';
  }

  function setState(id, state) {
    const page = pages.get(id);
    if (!page) return;
    page.state = state === 'crashed' || state === 'unresponsive' || state === 'failed' ? state : null;
    drawState(page);
    if (shown === id) place();
  }

  function reloadPage(page) {
    play('click');
    page.state = null;
    drawState(page);
    call('reload', page.id);
    if (shown === page.id) place();
  }

  // ---------- version picker ----------
  function drawVersions(page) {
    const picker = page.picker;
    picker.textContent = '';
    const options = [[ 'latest', GALLERY.latest ]];
    const listed = page.detail && Array.isArray(page.detail.versions) ? page.detail.versions : [];
    for (const version of [...listed].sort((a, b) => b.n - a.n)) {
      if (!Number.isInteger(version.n) || version.n < 1) continue;
      options.push([String(version.n), GALLERY.versionOption(version.n, whenLabel(version.created, now()))]);
    }
    if (!options.some(([value]) => value === String(page.selected))) page.selected = 'latest';
    for (const [value, label] of options) {
      const option = el(doc, 'option', '', label);
      option.value = value;
      picker.append(option);
    }
    picker.value = String(page.selected);
    picker.hidden = options.length < 2;
  }

  /** The page's own record (its versions), read when it is shown and when a new one comes. */
  async function loadDetail(page) {
    const asked = (page.detailAsked += 1);
    const answer = await call('page', page.id);
    if (pages.get(page.id) !== page || asked !== page.detailAsked) return;
    if (!answer || answer.error || !Array.isArray(answer.versions)) return;
    page.detail = answer;
    drawVersions(page);
  }

  // ---------- share ----------
  /** The «Compartir» button is lit while the page is shared on either scope. */
  function paintShareButton(page) {
    const on = page.isShared || page.isPublic;
    page.shareButton.classList.toggle('is-shared', on);
    page.shareButton.setAttribute('aria-pressed', String(on));
  }

  /** The page is (not) shared on the local network. */
  function markShared(page, value) {
    page.isShared = Boolean(value);
    paintShareButton(page);
  }

  /** The page is (not) shared over the internet: the bar's badge and the button follow. */
  function markPublic(page, value) {
    page.isPublic = Boolean(value);
    page.badge.hidden = !page.isPublic;
    paintShareButton(page);
  }

  function closeShare(page) {
    page.net.leave();
    page.lanAsked += 1;
    page.share.hidden = true;
    page.share.textContent = '';
  }

  /** The panel's head: the two modes and ✕. A mode is off while something is being made. */
  function shareHead(page) {
    const head = el(doc, 'div', 'gallery-share-head');
    const modes = el(doc, 'div', 'gallery-modes');
    modes.setAttribute('role', 'radiogroup');
    modes.setAttribute('aria-label', GALLERY.modes);
    for (const [mode, label] of [
      ['lan', GALLERY.modeLan],
      ['internet', GALLERY.modeInternet],
    ]) {
      const picked = page.mode === mode;
      const option = el(doc, 'button', `gallery-mode-option${picked ? ' is-selected' : ''}`, label);
      option.type = 'button';
      option.setAttribute('role', 'radio');
      option.setAttribute('aria-checked', String(picked));
      option.disabled = Boolean(page.busy);
      option.addEventListener('click', () => {
        if (page.mode === mode) return;
        play('click');
        openMode(page, mode);
      });
      modes.append(option);
    }
    const close = el(doc, 'button', 'gallery-dismiss', '✕');
    close.type = 'button';
    close.setAttribute('aria-label', GALLERY.close);
    close.title = GALLERY.close;
    close.addEventListener('click', () => {
      play('close');
      closeShare(page);
    });
    head.append(modes, close);
    return { head, close };
  }

  function drawShareError(page, text) {
    page.share.textContent = '';
    const { head } = shareHead(page);
    const note = el(doc, 'div', 'gallery-share-error', text);
    note.setAttribute('role', 'alert');
    page.share.append(head, note);
    page.share.hidden = false;
  }

  function drawShareWait(page) {
    page.share.textContent = '';
    const { head } = shareHead(page);
    const note = el(doc, 'div', 'gallery-net-note', GALLERY.netPending);
    note.setAttribute('role', 'status');
    page.share.append(head, note);
  }

  function drawShare(page, info) {
    page.share.textContent = '';
    const { head } = shareHead(page);
    const scope = el(doc, 'div', 'gallery-share-scope', GALLERY.shareScope);
    const body = el(doc, 'div', 'gallery-share-body');
    const qr = qrModel(info.qr);
    if (qr) body.append(buildQr(doc, qr));
    const side = el(doc, 'div', 'gallery-share-side');
    side.append(el(doc, 'span', 'gallery-share-label', GALLERY.shareLink));
    const url = el(doc, 'span', 'gallery-share-url', escapeControlChars(info.url));
    url.title = escapeControlChars(info.url);
    side.append(url);
    const buttons = el(doc, 'div', 'gallery-share-buttons');
    const copy = el(doc, 'button', 'viewer-button gallery-copy', GALLERY.copy);
    copy.type = 'button';
    copy.addEventListener('click', async () => {
      play('click');
      const answer = await call('copy', info.url);
      copy.textContent = answer && answer.ok ? GALLERY.copied : GALLERY.copyFailed;
      win.setTimeout(() => {
        copy.textContent = GALLERY.copy;
      }, FLASH_MS / 2);
    });
    const stop = el(doc, 'button', 'viewer-button gallery-unshare', GALLERY.stopShare);
    stop.type = 'button';
    stop.addEventListener('click', async () => {
      play('click');
      stop.disabled = true;
      const answer = await call('unshare', page.id);
      stop.disabled = false;
      if (pages.get(page.id) !== page) return;
      if (answer && answer.error) {
        flash(page, GALLERY.shareFailed);
        return;
      }
      markShared(page, false);
      closeShare(page);
      if (deps.onShareChange) deps.onShareChange(page.id, false);
    });
    buttons.append(copy, stop);
    side.append(buttons);
    body.append(side);
    page.share.append(head, scope, body);
    page.share.hidden = false;
  }

  /** «Tu red»: the link on the local network, made when the panel shows it. */
  async function openLan(page) {
    const ask = (page.lanAsked += 1);
    const shown = !page.share.hidden;
    page.busy = true;
    if (shown) drawShareWait(page);
    page.shareButton.disabled = true;
    const answer = await call('share', page.id);
    page.shareButton.disabled = false;
    if (pages.get(page.id) !== page) return;
    page.busy = false;
    // The panel was closed, or another mode chosen, while it waited.
    if (ask !== page.lanAsked || page.mode !== 'lan') return;
    if (answer && !answer.error && isWebUrl(answer.url)) {
      markShared(page, true);
      drawShare(page, answer);
      if (deps.onShareChange) deps.onShareChange(page.id, true);
    } else {
      drawShareError(page, answer && answer.error === 'no_network' ? GALLERY.noNetwork : GALLERY.shareFailed);
    }
  }

  /** The panel shows `mode`: «Tu red» shares on the network, «Internet» asks the core first. */
  function openMode(page, mode) {
    page.net.leave();
    page.mode = mode;
    if (mode === 'internet') {
      page.lanAsked += 1;
      page.busy = false;
      page.share.hidden = false;
      page.net.open();
    } else openLan(page);
  }

  async function toggleShare(page) {
    if (!page.share.hidden) {
      play('close');
      closeShare(page);
      return;
    }
    play('click');
    openMode(page, page.mode || (page.isPublic ? 'internet' : 'lan'));
  }

  // ---------- export, reveal, delete ----------
  async function exportPage(page) {
    play('click');
    page.exportButton.disabled = true;
    const version = typeof page.selected === 'number' ? page.selected : undefined;
    const answer = await call('exportPage', page.id, version);
    page.exportButton.disabled = false;
    if (pages.get(page.id) !== page) return;
    if (answer && answer.canceled) return;
    flash(page, answer && answer.ok ? GALLERY.exported : GALLERY.exportFailed);
  }

  async function revealPage(page) {
    const answer = await call('reveal', page.id);
    if (pages.get(page.id) === page && answer && answer.error) flash(page, GALLERY.revealFailed);
  }

  function closeMenu(sound = false) {
    if (!menu) return;
    if (sound) play('close');
    const old = menu;
    const owner = menuOf;
    // Keyboard focus inside the menu would be lost with it: it goes back to the «⋯» button.
    const hadFocus = Boolean(doc.activeElement && old.contains(doc.activeElement));
    menu = null;
    menuOf = null;
    old.remove();
    if (owner && owner.moreButton) {
      owner.moreButton.setAttribute('aria-expanded', 'false');
      if (hadFocus && owner.moreButton.focus) owner.moreButton.focus();
    }
    recheck();
  }

  /** Arrow keys, Home and End move between the menu's items; Tab and Escape close it. */
  function menuKey(event) {
    if (!menu || !event) return;
    const items = [...(menu.children || [])];
    const at = items.indexOf(doc.activeElement);
    let target = null;
    if (event.key === 'Escape') {
      closeMenu(true);
      return;
    }
    if (event.key === 'Tab') {
      // Focus goes back to the button and Tab carries on from there.
      closeMenu();
      return;
    }
    if (!items.length) return;
    if (event.key === 'ArrowDown') target = items[at < 0 ? 0 : (at + 1) % items.length];
    else if (event.key === 'ArrowUp') target = items[at < 0 ? items.length - 1 : (at - 1 + items.length) % items.length];
    else if (event.key === 'Home') target = items[0];
    else if (event.key === 'End') target = items[items.length - 1];
    else return;
    if (event.preventDefault) event.preventDefault();
    if (target && target.focus) target.focus();
  }

  function openMenu(page) {
    closeMenu();
    play('open');
    const node = el(doc, 'div', 'menu gallery-menu');
    node.setAttribute('role', 'menu');
    const item = (label, run, danger = false) => {
      const button = el(doc, 'button', `menu-item gallery-menu-item${danger ? ' is-danger' : ''}`, label);
      button.type = 'button';
      button.setAttribute('role', 'menuitem');
      button.addEventListener('click', (event) => {
        if (event && event.stopPropagation) event.stopPropagation();
        closeMenu();
        run();
      });
      node.append(button);
    };
    item(GALLERY.reveal, () => {
      play('click');
      revealPage(page);
    });
    item(
      GALLERY.remove,
      () => {
        play('open');
        askRemove(page);
      },
      true,
    );
    const box = page.moreButton.getBoundingClientRect();
    const left = Math.max(4, Math.round(box.right) - MENU_WIDTH);
    node.style.left = `${left}px`;
    node.style.top = `${Math.round(box.bottom) + 2}px`;
    doc.body.append(node);
    menu = node;
    menuOf = page;
    page.moreButton.setAttribute('aria-expanded', 'true');
    recheck();
    const first = node.children && node.children[0];
    if (first && first.focus) first.focus({ focusVisible: false });
  }

  function askRemove(page) {
    const box = page.confirm;
    box.textContent = '';
    const question = el(doc, 'span', 'gallery-confirm-question', GALLERY.removeQuestion);
    const error = el(doc, 'span', 'gallery-confirm-error');
    error.hidden = true;
    error.setAttribute('role', 'alert');
    const cancel = el(doc, 'button', 'cc-button', GALLERY.cancel);
    cancel.type = 'button';
    const remove = el(doc, 'button', 'cc-button cc-button--danger gallery-remove', GALLERY.remove);
    remove.type = 'button';
    cancel.addEventListener('click', () => {
      play('close');
      box.hidden = true;
      box.textContent = '';
    });
    remove.addEventListener('click', async () => {
      play('click');
      remove.disabled = true;
      error.hidden = true;
      const answer = deps.onRemove ? await Promise.resolve(deps.onRemove(page.id)).catch(() => ({ error: 'failed' })) : { error: 'unavailable' };
      if (pages.get(page.id) !== page) return;
      remove.disabled = false;
      if (answer && !answer.error) return;
      error.textContent = answer && /trash/i.test(String(answer.error)) ? GALLERY.trashUnavailable : GALLERY.removeFailed;
      error.hidden = false;
    });
    box.append(question, error, cancel, remove);
    box.hidden = false;
    if (cancel.focus) cancel.focus({ focusVisible: false });
  }

  doc.addEventListener(
    'pointerdown',
    (event) => {
      if (!menu || menu.contains(event.target)) return;
      // Its own «⋯» closes it in the click that follows; closing here would reopen it.
      if (menuOf && menuOf.moreButton.contains(event.target)) return;
      closeMenu(true);
    },
    true,
  );
  doc.addEventListener('keydown', menuKey);

  // ---------- a page's pane ----------
  function makeButton(className, text, label) {
    const node = el(doc, 'button', className, text);
    node.type = 'button';
    if (label) {
      node.title = label;
      node.setAttribute('aria-label', label);
    }
    return node;
  }

  /** The notice goes: nothing is offered and the button's wait is over. */
  function dropLink(page) {
    win.clearTimeout(page.linkTimer);
    page.linkTimer = null;
    page.linkArmed = false;
    page.offered = null;
    page.link.hidden = true;
  }

  function build(id) {
    const root = el(doc, 'div', 'gallery-page');
    const bar = el(doc, 'div', 'viewer-bar gallery-bar');
    const page = {
      id,
      tab: { id },
      root,
      selected: 'latest',
      detail: null,
      detailAsked: 0,
      state: null,
      isShared: false,
      isPublic: false,
      mode: null,
      busy: false,
      lanAsked: 0,
      offered: null,
      flashTimer: null,
      linkTimer: null,
      linkArmed: false,
    };
    page.title = el(doc, 'span', 'viewer-path gallery-title');
    page.badge = el(doc, 'span', 'gallery-internet-badge', GALLERY.internet);
    page.badge.hidden = true;
    page.picker = el(doc, 'select', 'gallery-version');
    page.picker.setAttribute('aria-label', GALLERY.versionPicker);
    page.picker.title = GALLERY.versionPicker;
    page.picker.addEventListener('change', () => {
      const value = page.picker.value;
      page.selected = value === 'latest' ? 'latest' : Number(value);
      play('click');
      page.state = null;
      drawState(page);
      call('show', id, page.selected);
      if (shown === id) place();
    });
    page.shareButton = makeButton('viewer-button gallery-share-button', GALLERY.share);
    page.shareButton.setAttribute('aria-pressed', 'false');
    page.shareButton.addEventListener('click', () => toggleShare(page));
    page.exportButton = makeButton('viewer-button gallery-export', GALLERY.export);
    page.exportButton.addEventListener('click', () => exportPage(page));
    page.moreButton = makeButton('viewer-button gallery-more', '⋯', GALLERY.more);
    page.moreButton.setAttribute('aria-haspopup', 'menu');
    page.moreButton.setAttribute('aria-expanded', 'false');
    page.moreButton.addEventListener('click', (event) => {
      // The same click would close the menu again through the window's outside-press rule.
      if (event && event.stopPropagation) event.stopPropagation();
      if (menu && menuOf === page) closeMenu(true);
      else openMenu(page);
    });
    bar.append(page.title, page.badge, page.picker, page.shareButton, page.exportButton, page.moreButton);

    page.flash = el(doc, 'div', 'gallery-flash');
    page.flash.hidden = true;
    page.flash.setAttribute('role', 'status');

    page.link = el(doc, 'div', 'gallery-link');
    page.link.hidden = true;
    page.link.setAttribute('role', 'status');
    page.linkText = el(doc, 'span', 'gallery-link-text');
    page.openLink = makeButton('viewer-button gallery-link-open', GALLERY.openLink);
    page.openLink.addEventListener('click', () => {
      // A click that began before the notice settled is not the person's answer to it.
      if (!page.linkArmed) return;
      play('click');
      const url = page.offered;
      dropLink(page);
      if (url) call('openLink', url);
    });
    const dismiss = makeButton('gallery-dismiss', '✕', GALLERY.dismiss);
    dismiss.addEventListener('click', () => {
      play('close');
      dropLink(page);
    });
    page.link.append(page.linkText, page.openLink, dismiss);

    page.share = el(doc, 'div', 'gallery-share');
    page.share.hidden = true;
    page.net = createInternetShare(page, {
      doc,
      win,
      call,
      play,
      now,
      deps,
      qrModel,
      buildQr,
      whenLabel,
      head: shareHead,
      setBusy: (owner, busy) => {
        owner.busy = busy;
      },
      markPublic,
      flash,
      closePanel: closeShare,
      alive: (owner) => pages.get(owner.id) === owner,
    });
    page.confirm = el(doc, 'div', 'gallery-confirm');
    page.confirm.hidden = true;
    page.confirm.setAttribute('role', 'alertdialog');
    page.confirm.setAttribute('aria-label', GALLERY.removeQuestion);

    page.area = el(doc, 'div', 'gallery-area');
    page.stateBox = el(doc, 'div', 'gallery-state');
    page.stateBox.hidden = true;
    page.stateBox.setAttribute('role', 'status');
    page.stateText = el(doc, 'span', 'gallery-state-text');
    const reload = makeButton('cc-button gallery-reload', GALLERY.reload);
    reload.addEventListener('click', () => reloadPage(page));
    page.stateBox.append(page.stateText, reload);
    page.area.append(page.stateBox);

    root.append(bar, page.flash, page.link, page.share, page.confirm, page.area);
    return page;
  }

  function draw(page) {
    const name = titleOf(page.tab);
    page.title.textContent = name;
    page.title.title = name;
  }

  /** The pane for a page, made once. `tab`: `{title, format, version, shared}`. */
  function ensure(id, tab = null) {
    if (typeof id !== 'string' || !PAGE_ID.test(id)) return null;
    let page = pages.get(id);
    if (!page) {
      page = build(id);
      pages.set(id, page);
      drawVersions(page);
      draw(page);
    }
    if (tab) update(id, tab);
    return page;
  }

  /** New title, format, version or shared state for a page. */
  function update(id, patch) {
    const page = pages.get(id);
    if (!page || !patch) return;
    const { shared, public: isPublic, ...rest } = patch;
    page.tab = { ...page.tab, ...rest, id };
    draw(page);
    if (shared !== undefined) markShared(page, shared);
    if (isPublic !== undefined) markPublic(page, isPublic);
  }

  /** The page is on screen (its pane is in the viewer): main shows it over the area. The
   * keyboard inside the page is main's, so there is nothing to do with a `focus` request. */
  function show(id) {
    const page = pages.get(id);
    if (!page) return;
    shown = id;
    watch(page);
    covered = isCovered();
    loadDetail(page);
    call('show', id, page.selected).then((answer) => {
      if (answer && answer.error && pages.get(id) === page && shown === id) setState(id, 'failed');
    });
    place();
  }

  /** No page on screen: it hides. */
  function hide() {
    const had = shown;
    shown = null;
    covered = false;
    unwatch();
    win.clearTimeout(timer);
    timer = null;
    closeMenu();
    sent = '';
    if (had) call('hide');
    send(null, null);
  }

  /** The model published a new version: the picker learns it, and a page on «Más reciente»
   * loads it. */
  function published(id, version) {
    const page = pages.get(id);
    if (!page) return;
    if (Number.isInteger(version)) page.tab = { ...page.tab, version };
    page.state = null;
    drawState(page);
    // Main keeps a hidden page's view alive and does not load it again on show, so a page on
    // «Más reciente» is reloaded now, shown or not (main does nothing without a view).
    if (page.selected === 'latest') call('reload', id);
    if (shown === id) {
      loadDetail(page);
      place();
    } else page.detail = null;
    // A live internet link may now have a newer version to offer.
    page.net.published();
  }

  /** `page_share_ended`: the core ended a page's internet share (it expired, or the tunnel
   * stopped). */
  function shareEnded(id, reason) {
    const page = pages.get(id);
    if (page) page.net.ended(reason);
  }

  /** The component installer's events, for a page waiting on the tunnel's download. */
  function tunnelInstall(event) {
    for (const page of pages.values()) page.net.installEvent(event);
  }

  /** A link the page tried to open: offered, never opened without the person. */
  function linkOffered(id, url) {
    const page = pages.get(id);
    if (!page || !isWebUrl(url)) return;
    // The same address again is the same notice: its wait keeps running.
    if (page.offered === url && !page.link.hidden) return;
    page.offered = url;
    page.linkArmed = false;
    page.openLink.disabled = true;
    win.clearTimeout(page.linkTimer);
    page.linkTimer = win.setTimeout(() => {
      page.linkTimer = null;
      page.linkArmed = true;
      page.openLink.disabled = false;
    }, LINK_ARM_MS);
    page.linkText.textContent = GALLERY.linkNotice(escapeControlChars(hostOf(url) || url));
    page.link.title = escapeControlChars(url);
    page.link.hidden = false;
  }

  function dispose(id) {
    const page = pages.get(id);
    if (!page) return;
    if (menuOf === page) closeMenu();
    if (shown === id) hide();
    page.net.dispose();
    win.clearTimeout(page.flashTimer);
    win.clearTimeout(page.linkTimer);
    page.root.remove();
    pages.delete(id);
  }

  // ---------- the gallery ----------
  const gallery = el(doc, 'div', 'gallery');
  const galleryBar = el(doc, 'div', 'viewer-bar');
  const galleryName = el(doc, 'span', 'viewer-path gallery-heading', GALLERY.tab);
  const galleryCount = el(doc, 'span', 'viewer-meta');
  galleryBar.append(galleryName, galleryCount);
  const list = el(doc, 'ul', 'gallery-list');
  const empty = el(doc, 'div', 'gallery-empty', GALLERY.empty);
  gallery.append(galleryBar, list, empty);

  /** id -> the row's button, for the rows drawn now. */
  let rowButtons = new Map();
  /** The day the rows were drawn: a time label reads «today» only on that day. */
  let drawnDay = '';

  function rowOf(summary) {
    const item = el(doc, 'li', 'gallery-item');
    const row = el(doc, 'button', 'gallery-row');
    row.type = 'button';
    const name = titleOf(summary);
    row.title = name;
    row.append(el(doc, 'span', `gallery-row-badge gallery-row-badge--${summary.kind === 'svg' ? 'svg' : 'html'}`, GALLERY.kinds[summary.kind] || ''));
    const main = el(doc, 'span', 'gallery-row-main');
    main.append(el(doc, 'span', 'gallery-row-title', name));
    const when = whenLabel(summary.updated, now());
    const meta = [GALLERY.version(summary.version), when].filter(Boolean).join(' · ');
    main.append(el(doc, 'span', 'gallery-row-meta', meta));
    row.append(main);
    if (summary.public) row.append(el(doc, 'span', 'gallery-row-internet', GALLERY.internet));
    if (summary.shared) row.append(el(doc, 'span', 'gallery-row-shared', GALLERY.shared));
    row.addEventListener('click', () => {
      play('click');
      if (deps.onOpen) deps.onOpen(summary.id);
    });
    item.append(row);
    rowButtons.set(summary.id, row);
    return item;
  }

  /** The list the gallery shows, newest first, drawn again keeping the reader's place. */
  function setPages(next) {
    const cleaned = Array.isArray(next) ? next.filter((entry) => entry && typeof entry.id === 'string' && PAGE_ID.test(entry.id)) : [];
    const day = new Date(now()).toDateString();
    // Nothing changed: the rows stay as they are, so focus (and a screen reader's place) stays.
    if (drawnDay === day && sameData(cleaned, summaries)) {
      markSharedPages();
      return;
    }
    summaries = cleaned;
    drawnDay = day;
    const scroll = list.scrollTop || 0;
    let focusedId = null;
    for (const [id, button] of rowButtons) if (doc.activeElement === button) focusedId = id;
    rowButtons = new Map();
    list.replaceChildren(...summaries.map(rowOf));
    empty.hidden = summaries.length > 0;
    galleryCount.textContent = summaries.length ? GALLERY.count(summaries.length) : '';
    list.scrollTop = scroll;
    const again = focusedId && rowButtons.get(focusedId);
    if (again && again.focus) again.focus();
    markSharedPages();
  }

  function markSharedPages() {
    // A page whose pane is built learns its shared state here, so «Compartir» says the truth.
    for (const entry of summaries) {
      if (!pages.has(entry.id)) continue;
      markShared(pages.get(entry.id), Boolean(entry.shared));
      markPublic(pages.get(entry.id), Boolean(entry.public));
    }
  }

  // Nothing was sent yet, so this goes out: every page hidden.
  send(null, null);

  return {
    ensure,
    update,
    element: (id) => (pages.has(id) ? pages.get(id).root : null),
    listElement: () => gallery,
    setPages,
    show,
    hide,
    recheck,
    published,
    shareEnded,
    tunnelInstall,
    linkOffered,
    setState,
    dispose,
    clear() {
      // Sent again even when the last bounds already hid the page.
      sent = null;
      hide();
      for (const id of [...pages.keys()]) dispose(id);
      setPages([]);
      sent = null;
      send(null, null);
    },
    has: (id) => pages.has(id),
    shown: () => shown,
    menuOpen: () => Boolean(menu),
  };
}

export { createGalleryView, qrModel, buildQr, whenLabel, titleOf, QUIET_ZONE };
