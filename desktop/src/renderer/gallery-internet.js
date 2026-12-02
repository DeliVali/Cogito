'use strict';

/**
 * Sharing a page over the internet (design 2026-12-01, TUNNEL.md): the «Internet» half of the
 * share panel that `gallery-view.js` keeps. One of these per page pane; it owns the state of
 * that page's internet share and draws it into the pane's share panel.
 *
 * States: `idle`, `checking` (the core is reading the page), `blocked` (a password field),
 * `ready` (the facts, the warnings, the duration and the button), `downloading` (cloudflared
 * is being fetched through the component installer, its progress arrives as the
 * `component_install_*` events), `creating`, `live`, `ended` (expired or the tunnel stopped)
 * and `failed` (its detail is behind «Detalle técnico»).
 *
 * What a visitor gets: the page without its JavaScript, unless the person ticks the box for
 * this share (its code could then send what visitors type to any server and show their
 * address), which the core refuses for a page with WebRTC, clipboard or ClickFix markers
 * (`script_risks`). A newer version is checked like a first share: its warnings and blockers
 * are shown before «Compartir vN», and only warnings the person saw are acknowledged.
 *
 * A check carries a `snapshot`, the id of what it read. A share or update sends it back, and
 * the core answers 409 `changed` with a new check when the page changed since: that check is
 * drawn with a line saying so and nothing is sent until the next click. A page that connects to
 * other servers by itself (`preconnect`) is blocked like one with a password field.
 *
 * The window only asks: «Compartir por internet» is a click, never a model's or a page's
 * doing, and what is shared is the version the check named. Nothing a core answer or a page
 * holds reaches the DOM but through `textContent`, escaped.
 *
 * `env` is what the pane gives it: `doc`, `win`, `call(name, ...args)` (main's operations, a
 * promise that never rejects), `play`, `now()`, `deps` (`installTunnel()`, `onShareChange`),
 * `qrModel`, `buildQr`, `whenLabel`, `head(page)` -> `{head, close}`, `setBusy(page, busy)`,
 * `markPublic(page, isPublic)`, `flash(page, text)`, `closePanel(page)` and `alive(page)`.
 */

import { GALLERY } from './strings.js';
import { escapeControlChars } from './sanitize.js';
import { formatSize, progressText, progressPercent } from './components.js';

/** How often an open live panel asks again for the openings and the newest version. A choice. */
const POLL_MS = 30_000;
/** The most warnings the panel lists (the core sends at most 10). */
const MAX_WARNINGS = 10;
/** The longest technical detail drawn. */
const MAX_DETAIL = 600;
const HOURS = [1, 24];
const COMPONENT = 'cloudflared';
/** The most reasons or hosts the panel lists, and the longest line of one. */
const MAX_LINES = 10;
const MAX_LINE = 120;

function el(doc, tag, className, text) {
  const node = doc.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

const isHttps = (url) => typeof url === 'string' && /^https:\/\//i.test(url);

/** The core's `Public`, `{url, qr, expires, version, views}`, or null when it cannot be drawn. */
function cleanPublic(raw) {
  if (!raw || typeof raw !== 'object' || !isHttps(raw.url)) return null;
  if (typeof raw.expires !== 'string' || !Number.isFinite(Date.parse(raw.expires))) return null;
  if (!Number.isInteger(raw.version) || raw.version < 1) return null;
  return {
    url: raw.url,
    qr: raw.qr,
    expires: raw.expires,
    version: raw.version,
    views: Number.isInteger(raw.views) && raw.views >= 0 ? raw.views : 0,
    scripts: raw.scripts === true,
    ready: raw.ready !== false,
  };
}

/** The core's `[{kind, file, line, sample}]`, the usable ones. */
function cleanWarnings(raw) {
  return (Array.isArray(raw) ? raw : [])
    .filter((entry) => entry && typeof entry === 'object' && typeof entry.file === 'string' && Number.isInteger(entry.line))
    .slice(0, MAX_WARNINGS)
    .map((entry) => ({
      kind: typeof entry.kind === 'string' ? entry.kind : '',
      file: entry.file,
      line: entry.line,
      sample: typeof entry.sample === 'string' ? entry.sample : '',
    }));
}

/** A list of strings (reasons, hosts), cut and escaped. */
function cleanLines(raw) {
  return (Array.isArray(raw) ? raw : [])
    .filter((entry) => typeof entry === 'string' && entry)
    .slice(0, MAX_LINES)
    .map((entry) => escapeControlChars(entry).slice(0, MAX_LINE));
}

/** Why a page's JavaScript is refused, in the person's words: the core sends fixed ids
 * (`webrtc`, `clipboard`, `clickfix`); an id this build does not know is left out. */
function riskLines(raw) {
  return (Array.isArray(raw) ? raw : [])
    .filter((entry) => typeof entry === 'string' && Object.hasOwn(GALLERY.netRisks, entry))
    .slice(0, MAX_LINES)
    .map((entry) => GALLERY.netRisks[entry]);
}

/** The id of what a check read (`snapshot`), kept as the core sent it: a share or an update
 * sends it back, and the core refuses when the page changed since. Null when it is not one. */
function cleanSnapshot(raw) {
  if (typeof raw === 'string' && raw && raw.length <= 200) return raw;
  return Number.isInteger(raw) && raw >= 0 ? raw : null;
}

/** The core's share check, or null when it is an error, has no version or has no snapshot (a
 * check that cannot be sent back cannot be acted on). */
function cleanCheck(raw) {
  if (!raw || typeof raw !== 'object' || raw.error) return null;
  if (!Number.isInteger(raw.version) || raw.version < 1) return null;
  const snapshot = cleanSnapshot(raw.snapshot);
  if (snapshot === null) return null;
  const tunnel = raw.tunnel && typeof raw.tunnel === 'object' ? raw.tunnel : {};
  const installed = tunnel.installed === true;
  const warnings = cleanWarnings(raw.warnings);
  return {
    version: raw.version,
    snapshot,
    blocked: typeof raw.blocked === 'string' && raw.blocked ? raw.blocked : null,
    warnings,
    installed,
    // The switch in Herramientas decides: a tunnel declined there is not available, installed or not.
    available: tunnel.available === true,
    declined: tunnel.declined === true,
    scripts: raw.scripts === true,
    scriptRisks: riskLines(raw.script_risks),
    cdnBlocked: cleanLines(raw.cdn_blocked),
    size: Number.isInteger(tunnel.size) && tunnel.size >= 0 ? tunnel.size : null,
    active: cleanPublic(raw.active),
  };
}

/** Why a page cannot be shared over the internet, in the person's words, by the core's id. */
const BLOCKED_KEYS = { password_field: ['netBlockedPassword', 'netUpdateBlocked'], preconnect: ['netBlockedPreconnect', 'netUpdateBlockedPreconnect'] };
function blockedText(code, forUpdate) {
  const keys = Object.hasOwn(BLOCKED_KEYS, code) ? BLOCKED_KEYS[code] : null;
  if (!keys) return forUpdate ? GALLERY.netUpdateBlockedOther : GALLERY.netBlockedOther;
  return GALLERY[keys[forUpdate ? 1 : 0]];
}

/** A technical detail the core or main sent, escaped and cut, or ''. */
function detailText(value) {
  return typeof value === 'string' ? escapeControlChars(value).slice(0, MAX_DETAIL) : '';
}

function createInternetShare(page, env) {
  const doc = env.doc;
  const win = env.win;
  const net = {
    state: 'idle',
    /** Bumped by every check, creation and end: an answer from an earlier one is dropped. */
    ask: 0,
    check: null,
    hours: 1,
    /** The box «Permitir el JavaScript de la página»: ticked by default (the person's choice,
     * 2026-12-01), then as the person leaves it; it only counts when the page has script and
     * nothing refuses it. */
    scripts: true,
    /** The page changed since the person looked: a share or update was refused and the check
     * drawn is the new one. Cleared by the next look or click. */
    changed: false,
    live: null,
    progress: { downloaded: 0, total: 0 },
    failure: null,
    reason: null,
    detailOpen: false,
  };
  let pollTimer = null;

  const visible = () => !page.share.hidden && page.mode === 'internet';

  function stopPoll() {
    win.clearTimeout(pollTimer);
    pollTimer = null;
  }

  function setLive(live) {
    net.live = live;
    env.markPublic(page, Boolean(live));
  }

  function set(state) {
    net.state = state;
    env.setBusy(page, state === 'creating' || state === 'downloading');
    redraw();
  }

  // ---------- the answers ----------
  function fail(message, detail = '') {
    stopPoll();
    net.ask += 1;
    net.failure = { message, detail: detailText(detail) };
    net.detailOpen = false;
    set('failed');
  }

  /** A check's answer, or a poll's. */
  function apply(answer) {
    const check = cleanCheck(answer);
    if (!check) {
      fail(GALLERY.netCheckFailed, answer && answer.error);
      return;
    }
    net.check = check;
    if (check.active) {
      setLive(check.active);
      set('live');
      schedulePoll();
    } else {
      setLive(null);
      set(check.blocked ? 'blocked' : 'ready');
    }
  }

  async function runCheck(changed = false) {
    stopPoll();
    net.changed = changed;
    const ask = (net.ask += 1);
    set('checking');
    const answer = await env.call('shareCheck', page.id);
    if (ask !== net.ask || !env.alive(page)) return;
    apply(answer);
  }

  function schedulePoll() {
    stopPoll();
    pollTimer = win.setTimeout(poll, POLL_MS);
  }

  /** An open live panel learns the openings and the newest version; a share the core no
   * longer holds is an ended one. */
  async function poll() {
    pollTimer = null;
    if (net.state !== 'live' || !visible()) return;
    const ask = net.ask;
    const answer = await env.call('shareCheck', page.id);
    if (ask !== net.ask || net.state !== 'live' || !env.alive(page)) return;
    const check = cleanCheck(answer);
    if (!check) {
      // Not knowing is not an ending: ask again later.
      schedulePoll();
      return;
    }
    net.check = check;
    if (check.active) {
      setLive(check.active);
      redraw();
      schedulePoll();
      return;
    }
    const over = net.live && Date.parse(net.live.expires) <= env.now();
    ended(over ? 'expired' : 'tunnel_stopped');
    // The tab's mark and the gallery row follow at once, as after «Dejar de compartir».
    if (env.deps.onShareChange) env.deps.onShareChange(page.id, false);
  }

  /** The core refused because the page changed since the person looked (409 `changed`): draw
   * the check it sent, say so, and send nothing until the next click. Without a usable check
   * the page is looked at again. Returns true when the check it sent was drawn. */
  function adoptChanged(answer) {
    // The person's tick stays as they left it: a page that changed never turns it back on.
    net.changed = true;
    const check = cleanCheck(answer && answer.check);
    if (!check) return false;
    net.check = check;
    return true;
  }

  function ended(reason) {
    stopPoll();
    net.ask += 1;
    net.changed = false;
    setLive(null);
    net.reason = typeof reason === 'string' ? reason : 'other';
    set('ended');
  }

  // ---------- the actions ----------
  async function create() {
    const check = net.check;
    if (!check) return;
    stopPoll();
    const ask = (net.ask += 1);
    net.changed = false;
    set('creating');
    const scripts = scriptsOn(check);
    const answer = await env.call('share', page.id, {
      scope: 'internet',
      version: check.version,
      hours: net.hours,
      scripts,
      snapshot: check.snapshot,
    });
    if (ask !== net.ask || !env.alive(page)) return;
    const live = answer && !answer.error ? cleanPublic(answer) : null;
    if (live) {
      setLive(live);
      set('live');
      schedulePoll();
      if (env.deps.onShareChange) env.deps.onShareChange(page.id, true);
      return;
    }
    const code = answer && typeof answer.error === 'string' ? answer.error : '';
    if (code === 'password_field' || code === 'preconnect') {
      net.check = { ...check, blocked: code };
      set('blocked');
    } else if (code === 'changed') {
      if (!adoptChanged(answer)) runCheck(true);
      else if (net.check.active) {
        setLive(net.check.active);
        set('live');
        schedulePoll();
      } else set(net.check.blocked ? 'blocked' : 'ready');
    } else if (code === 'tunnel_missing') runCheck();
    else if (code === 'too_many') fail(GALLERY.netFailedTooMany);
    else if (code === 'unknown_version') fail(GALLERY.netFailedVersion);
    else if (code === 'unavailable') fail(GALLERY.netFailedUnavailable);
    else if (code === 'computer_active') fail(GALLERY.netFailedComputer);
    else if (code === 'scripts_refused') {
      // The core read the page again and says its JavaScript cannot be allowed: ask what it found.
      net.scripts = false;
      env.flash(page, GALLERY.netScriptsRefusedFlash);
      runCheck();
    }
    else if (answer && answer.reason === 'rate_limited') fail(GALLERY.netFailedRateLimited, answer.detail || '');
    else fail(GALLERY.netFailed, (answer && (answer.detail || answer.error)) || '');
  }

  /** Whether this share would carry the page's JavaScript: only when the page has some, none
   * of it is refused, and the person ticked the box. */
  const scriptsOn = (check) => Boolean(net.scripts && check.scripts && !check.scriptRisks.length);

  async function download() {
    net.progress = { downloaded: 0, total: (net.check && net.check.size) || 0 };
    const ask = (net.ask += 1);
    set('downloading');
    const install = env.deps.installTunnel;
    const answer = install ? await Promise.resolve(install()).catch(() => ({ error: 'failed' })) : { error: 'unavailable' };
    if (ask !== net.ask || !env.alive(page) || net.state !== 'downloading') return;
    // Already being installed (the tools window began it): its events are the ones to follow.
    const busy = answer && answer.status === 409 && /busy/i.test(String(answer.error));
    if (answer && answer.error && !busy) fail(GALLERY.netFailedDownload, answer.error);
  }

  /** The component installer's events, app-wide: only a page waiting on the download follows. */
  function installEvent(event) {
    if (!event || event.id !== COMPONENT || net.state !== 'downloading') return;
    switch (event.type) {
      case 'component_install_started':
        if (Number.isFinite(event.size_bytes)) net.progress = { downloaded: 0, total: event.size_bytes };
        redraw();
        break;
      case 'component_install_progress':
        if (Number.isFinite(event.downloaded) && Number.isFinite(event.total)) net.progress = { downloaded: event.downloaded, total: event.total };
        redraw();
        break;
      case 'component_installed':
        if (net.check) net.check = { ...net.check, installed: true, available: true };
        create();
        break;
      case 'component_install_failed':
        fail(GALLERY.netFailedDownload, event.error || event.kind || '');
        break;
      default:
        break;
    }
  }

  async function updateVersion(button) {
    const check = net.check;
    if (!check) return;
    env.play('click');
    button.disabled = true;
    // The warnings drawn above the button are the ones this click acknowledges.
    const acknowledged = check.warnings.length > 0;
    net.changed = false;
    const answer = await env.call('shareUpdate', page.id, check.version, { acknowledged, snapshot: check.snapshot });
    if (!env.alive(page)) return;
    const live = answer && !answer.error ? cleanPublic(answer) : null;
    if (live) {
      setLive(live);
      redraw();
      return;
    }
    button.disabled = false;
    const code = answer && typeof answer.error === 'string' ? answer.error : '';
    if (code === 'needs_ack') {
      // The core found warnings that were not on screen: show them, and ask for another click.
      net.check = { ...check, warnings: cleanWarnings(answer.warnings) };
      redraw();
      env.flash(page, GALLERY.netNeedsAck);
    } else if (code === 'password_field' || code === 'preconnect') {
      net.check = { ...check, blocked: code };
      redraw();
      env.flash(page, blockedText(code, true));
    } else if (code === 'changed') {
      // Another look is owed: the new check is drawn, nothing is sent until the next click.
      if (adoptChanged(answer)) redraw();
      else {
        net.changed = true;
        poll();
      }
    } else if (code === 'scripts_refused') env.flash(page, GALLERY.netScriptsRefusedFlash);
    else if (code === 'computer_active') env.flash(page, GALLERY.netFailedComputer);
    else env.flash(page, GALLERY.netUpdateFailed);
  }

  async function stop(button) {
    env.play('click');
    button.disabled = true;
    const answer = await env.call('unshare', page.id, 'internet');
    if (!env.alive(page)) return;
    button.disabled = false;
    if (answer && answer.error) {
      env.flash(page, GALLERY.netStopFailed);
      return;
    }
    stopPoll();
    net.ask += 1;
    net.changed = false;
    setLive(null);
    net.state = 'idle';
    env.closePanel(page);
    if (env.deps.onShareChange) env.deps.onShareChange(page.id, false);
  }

  // ---------- drawing ----------
  function choice(label, selected, onPick) {
    const button = el(doc, 'button', `gallery-net-choice${selected ? ' is-selected' : ''}`, label);
    button.type = 'button';
    button.setAttribute('role', 'radio');
    button.setAttribute('aria-checked', String(selected));
    button.addEventListener('click', () => {
      if (!selected) onPick();
    });
    return button;
  }

  function list(className, lines) {
    const box = el(doc, 'ul', className);
    for (const line of lines) box.append(el(doc, 'li', 'gallery-net-line', line));
    return box;
  }

  function note(text, role = 'status') {
    const node = el(doc, 'div', 'gallery-net-note', text);
    node.setAttribute('role', role);
    return node;
  }

  /** A boxed list: the warnings, the reasons for a refusal, the hosts that will not load. */
  function warnBox(title, lines) {
    const warn = el(doc, 'div', 'gallery-net-warn');
    warn.setAttribute('role', 'alert');
    warn.append(el(doc, 'span', 'gallery-net-warn-title', title));
    warn.append(list('gallery-net-warn-list', lines));
    return warn;
  }

  function warningLines(warnings) {
    return warnings.map((entry) =>
      [
        GALLERY.netWarnKinds[entry.kind] || GALLERY.netWarnKind,
        escapeControlChars(GALLERY.netWarnAt(entry.file, entry.line)),
        escapeControlChars(entry.sample),
      ]
        .filter(Boolean)
        .join(' · '),
    );
  }

  /** What a version is checked for, drawn before it is shared: the secrets it seems to hold and
   * the files that will not load. */
  function drawFindings(body, check) {
    if (check.warnings.length) body.append(warnBox(GALLERY.netWarnTitle, warningLines(check.warnings)));
    if (check.cdnBlocked.length) body.append(warnBox(GALLERY.netCdnBlocked, check.cdnBlocked));
  }

  /** The box for the page's JavaScript, only for a page that has some. */
  function drawScripts(body, check) {
    if (!check.scripts) return;
    if (check.scriptRisks.length) {
      body.append(warnBox(GALLERY.netScriptsRefused, check.scriptRisks));
      return;
    }
    const label = el(doc, 'label', 'gallery-net-scripts');
    const box = el(doc, 'input', 'gallery-net-scripts-box');
    box.type = 'checkbox';
    box.checked = net.scripts;
    box.addEventListener('change', () => {
      net.scripts = Boolean(box.checked);
      redraw();
    });
    label.append(box, el(doc, 'span', 'gallery-net-scripts-text', GALLERY.netScripts));
    body.append(label, el(doc, 'div', 'gallery-net-scripts-warn', GALLERY.netScriptsWarn));
  }

  function drawReady(body) {
    const check = net.check;
    const facts = [GALLERY.netFactAnyone, GALLERY.netFactCloudflare, GALLERY.netFactPinned(check.version), GALLERY.netFactStops];
    if (!scriptsOn(check)) facts.push(GALLERY.netFactNoScript);
    body.append(list('gallery-net-facts', facts));
    drawFindings(body, check);
    drawScripts(body, check);
    const duration = el(doc, 'div', 'gallery-net-duration');
    duration.append(el(doc, 'span', 'gallery-net-label', GALLERY.netDuration));
    const group = el(doc, 'div', 'gallery-net-choices');
    group.setAttribute('role', 'radiogroup');
    group.setAttribute('aria-label', GALLERY.netDuration);
    for (const hours of HOURS) {
      group.append(
        choice(GALLERY.netHours[hours], net.hours === hours, () => {
          env.play('click');
          net.hours = hours;
          redraw();
        }),
      );
    }
    duration.append(group);
    body.append(duration);
    if (!check.available) body.append(el(doc, 'div', 'gallery-net-hint', check.declined || check.installed ? GALLERY.netOff : GALLERY.netNotAvailable));
    else if (!check.installed) body.append(el(doc, 'div', 'gallery-net-hint', GALLERY.netNeedsDownload));
    const go = el(doc, 'button', 'viewer-button gallery-net-go', check.installed ? GALLERY.netShare : GALLERY.netDownloadShare(check.size === null ? '' : formatSize(check.size)));
    go.type = 'button';
    go.disabled = !check.available;
    go.addEventListener('click', () => {
      env.play('click');
      if (check.installed) create();
      else download();
    });
    body.append(go);
  }

  function drawDownloading(body) {
    const { downloaded, total } = net.progress;
    body.append(note(GALLERY.netDownloading));
    if (total > 0) {
      const bar = el(doc, 'div', 'gallery-net-bar');
      bar.setAttribute('role', 'progressbar');
      bar.setAttribute('aria-valuemin', '0');
      bar.setAttribute('aria-valuemax', '100');
      const percent = Math.round(progressPercent(downloaded, total));
      bar.setAttribute('aria-valuenow', String(percent));
      const fill = el(doc, 'div', 'gallery-net-bar-fill');
      fill.style.width = `${percent}%`;
      bar.append(fill);
      body.append(bar, el(doc, 'div', 'gallery-net-hint', progressText(downloaded, total)));
    }
  }

  function drawLive(body) {
    const live = net.live;
    body.append(el(doc, 'div', 'gallery-net-scope', GALLERY.netLive));
    const row = el(doc, 'div', 'gallery-share-body');
    const qr = env.qrModel(live.qr);
    if (qr) row.append(env.buildQr(doc, qr));
    const side = el(doc, 'div', 'gallery-share-side');
    side.append(el(doc, 'span', 'gallery-share-label', GALLERY.shareLink));
    const url = el(doc, 'span', 'gallery-share-url', escapeControlChars(live.url));
    url.title = escapeControlChars(live.url);
    side.append(url);
    const when = env.whenLabel(live.expires, env.now());
    const facts = [
      when ? GALLERY.netExpires(when) : '',
      live.views > 0 ? GALLERY.netOpened(live.views) : GALLERY.netOpenedNone,
      GALLERY.netSharing(live.version),
      live.scripts ? GALLERY.netScriptsOn : GALLERY.netFactNoScript,
      live.ready ? '' : GALLERY.netNotReady,
    ].filter(Boolean);
    side.append(list('gallery-net-facts', facts));
    const newer = net.check && net.check.version > live.version ? net.check.version : 0;
    if (newer) {
      side.append(el(doc, 'div', 'gallery-net-hint', GALLERY.netNewer(newer)));
      // Its warnings and blockers come before the button that shares it.
      if (net.changed) side.append(note(GALLERY.netChanged));
      if (net.check.blocked) side.append(note(blockedText(net.check.blocked, true), 'alert'));
      else if (live.scripts && net.check.scriptRisks.length) {
        // This share runs scripts and the newer version's are refused: no button, the reasons.
        side.append(warnBox(GALLERY.netNewerScriptsRefused, net.check.scriptRisks));
      } else {
        drawFindings(side, net.check);
        const update = el(doc, 'button', 'viewer-button gallery-net-update', GALLERY.netShareNewer(newer));
        update.type = 'button';
        update.addEventListener('click', () => updateVersion(update));
        side.append(update);
      }
    }
    const buttons = el(doc, 'div', 'gallery-share-buttons');
    const copy = el(doc, 'button', 'viewer-button gallery-copy', GALLERY.copy);
    copy.type = 'button';
    copy.addEventListener('click', async () => {
      env.play('click');
      const answer = await env.call('copy', live.url);
      copy.textContent = answer && answer.ok ? GALLERY.copied : GALLERY.copyFailed;
      win.setTimeout(() => {
        copy.textContent = GALLERY.copy;
      }, 1500);
    });
    const stopButton = el(doc, 'button', 'viewer-button gallery-unshare', GALLERY.stopShare);
    stopButton.type = 'button';
    stopButton.addEventListener('click', () => stop(stopButton));
    buttons.append(copy, stopButton);
    side.append(buttons);
    row.append(side);
    body.append(row);
  }

  function retryButton(label) {
    const button = el(doc, 'button', 'viewer-button gallery-net-retry', label);
    button.type = 'button';
    button.addEventListener('click', () => {
      env.play('click');
      runCheck();
    });
    return button;
  }

  function drawFailed(body) {
    const failure = net.failure || { message: GALLERY.netFailed, detail: '' };
    body.append(note(failure.message, 'alert'));
    if (failure.detail) {
      const toggle = el(doc, 'button', 'gallery-net-toggle', GALLERY.netTechnical);
      toggle.type = 'button';
      toggle.setAttribute('aria-expanded', String(net.detailOpen));
      const detail = el(doc, 'pre', 'gallery-net-detail', failure.detail);
      detail.hidden = !net.detailOpen;
      toggle.addEventListener('click', () => {
        env.play(net.detailOpen ? 'close' : 'open');
        net.detailOpen = !net.detailOpen;
        toggle.setAttribute('aria-expanded', String(net.detailOpen));
        detail.hidden = !net.detailOpen;
      });
      body.append(toggle, detail);
    }
    body.append(retryButton(GALLERY.netRetry));
  }

  function draw() {
    page.share.textContent = '';
    const { head } = env.head(page);
    const body = el(doc, 'div', 'gallery-net');
    switch (net.state) {
      case 'checking':
        body.append(note(GALLERY.netChecking));
        break;
      case 'blocked':
        if (net.changed) body.append(note(GALLERY.netChanged));
        body.append(note(blockedText(net.check && net.check.blocked, false)));
        break;
      case 'ready':
        if (net.changed) body.append(note(GALLERY.netChanged));
        drawReady(body);
        break;
      case 'downloading':
        drawDownloading(body);
        break;
      case 'creating':
        body.append(note(GALLERY.netPending));
        break;
      case 'live':
        if (net.live) drawLive(body);
        break;
      case 'ended':
        body.append(note(GALLERY.netEnded[net.reason] || GALLERY.netEnded.other));
        body.append(retryButton(GALLERY.netShareAgain));
        break;
      case 'failed':
        drawFailed(body);
        break;
      default:
        break;
    }
    page.share.append(head, body);
  }

  function redraw() {
    if (visible()) draw();
  }

  return {
    /** The panel opened (or switched) to «Internet». */
    open() {
      if (net.state === 'downloading' || net.state === 'creating' || net.state === 'ended' || net.state === 'failed') {
        redraw();
        return;
      }
      if (net.state === 'live') {
        redraw();
        poll();
        return;
      }
      runCheck();
    },
    /** The panel closed or went to «Tu red»: nothing is asked while it is not on screen. */
    leave() {
      stopPoll();
      // Closing the panel on «Descargar y compartir» cancels the share that would follow the
      // download: the download goes on, and nothing is made public without the panel open.
      if (net.state === 'checking' || net.state === 'downloading') {
        net.ask += 1;
        net.state = 'idle';
        env.setBusy(page, false);
      }
    },
    installEvent,
    /** `page_share_ended`: the core ended the share by itself. */
    ended(reason) {
      ended(reason);
      env.flash(page, GALLERY.netEnded[net.reason] || GALLERY.netEnded.other);
    },
    /** A newer version was published: a live panel asks again. */
    published() {
      if (net.state === 'live' && visible()) poll();
    },
    dispose() {
      stopPoll();
      net.ask += 1;
      net.state = 'idle';
    },
    state: () => net.state,
  };
}

export { createInternetShare, cleanCheck, cleanPublic, POLL_MS, COMPONENT };
