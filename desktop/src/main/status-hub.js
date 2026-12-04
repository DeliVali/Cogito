'use strict';

/**
 * Routes the core's events to everything outside the window: the tray icon and its usage
 * menu (design 2b), the Windows taskbar, and system notifications (2c). It imports no
 * Electron (tray, notifier, core client and timers are passed in), so `cogito-lab` can
 * drive it with fakes.
 *
 * - `phase`: the tray's five states (`shared/phase-map.js`); "done" settles back to idle.
 * - `tool_start`: the status line's detail ("Trabajando · npm test").
 * - `approval_request`: a permission notification, except for one the automatic mode
 *   already allowed (`auto: true`); `approval_resolved` withdraws it.
 * - `permission_request` (a component's, design 4b): the same notification;
 *   `permission_resolved` withdraws it.
 * - `turn_complete`: "Tarea lista" only for a turn that ended with `end_turn`. A turn the
 *   person interrupted or an internal error stopped gets nothing, because
 *   design 2c has no text for those. The window shows what happened.
 * - `service_error`: the tray goes red, with «Límite de uso alcanzado» / «La API no
 *   respondió» and «Reintentar ahora». Retry resumes the same turn (`POST /resume`) from the
 *   main process, so it works with the window closed. `context_overflow` reads «No cabe en
 *   el contexto» with «Cambiar modelo» instead, since the same request would be refused again.
 * - `resume_started`: withdraws the notification and sets the tray back to working.
 * - `GET /usage` is polled (often while working, rarely at rest) and also right after a turn
 *   ends, the served model changes (`model_changed`), or per-minute headroom crosses 10 %
 *   (`rate_limit_near`, design 2e: a menu row, no icon, no notification).
 *
 * Several window sessions can work at once (`onEvent(event, session)`), of one project or of
 * several in the same core. Each keeps its own tray state, and the tray shows the most urgent
 * of them all (error > permission > working > done > idle). A notification names its session
 * («<proyecto> · <título>», `projectOf(session)` and `titleOf(session)`), its key is that
 * session's, and its buttons act on that session; a click shows it first (`select(session)`,
 * which may answer a Promise while another project opens; the card is revealed after it). An
 * event with no session is the window's one session, as before.
 */

const { PHASE_TO_TRAY_STATE, DONE_SETTLE_MS } = require('../shared/phase-map');
const {
  permissionNotification,
  componentPermissionNotification,
  doneNotification,
  serviceErrorNotification,
} = require('./notify-policy');

const TERMINAL_PHASES = new Set(['done', 'interrupted', 'failed']);
const POLL_BUSY_MS = 5000;
const POLL_IDLE_MS = 30000;
/** Tray states from least to most urgent: the tray shows the highest any session is in. */
const URGENCY = ['idle', 'done', 'working', 'permission', 'error'];

/** The most urgent of `states`. */
function aggregateState(states) {
  let best = 'idle';
  for (const state of states) {
    if (URGENCY.indexOf(state) > URGENCY.indexOf(best)) best = state;
  }
  return best;
}

function toolDetail(event) {
  const target = event.target || {};
  if (target.command) return target.command;
  if (Array.isArray(target.paths) && target.paths.length) return target.paths[0];
  return event.name || '';
}

class StatusHub {
  constructor({
    tray,
    notifier,
    core,
    resume = null,
    project = '',
    toRenderer = () => {},
    focusWindow = () => {},
    timers = { setTimeout, clearTimeout },
    now = () => Date.now(),
    log = (message) => process.stderr.write(`[status] ${message}\n`),
    titleOf = () => '',
    projectOf = null,
    select = () => {},
  }) {
    this.tray = tray;
    this.notifier = notifier;
    this.core = core;
    // How «Reintentar ahora» resumes. ipc.js passes one that also tells the updater a turn
    // is starting.
    this.resume = resume || ((session) => (session ? this.core.resume(session) : this.core.resume()));
    this.project = project;
    this.toRenderer = toRenderer;
    this.focusWindow = focusWindow;
    this.timers = timers;
    this.now = now;
    this.log = log;
    // The title of a session's conversation, the name of its project (the window's own
    // without one), and making a session the window's one.
    this.titleOf = titleOf;
    this.projectOf = projectOf;
    this.select = select;
    this.state = 'idle';
    this.turnFiles = 0;
    /** session -> `{state, settle, turnFiles, since, detail, asks}` (`since`: when it
     * entered `state`; `detail`: its tool or command for the status line; `asks`: the keys
     * of its questions' notifications); '' is the window's one session. */
    this.sessions = new Map();
    /** The status line's detail as the tray shows it now. */
    this.detail = '';
    this._settle = null;
    this._poll = null;
    this._stopped = false;
    if (tray && tray.setProject) tray.setProject(project);
  }

  // -- tray state -------------------------------------------------------------------------

  _session(session) {
    const key = typeof session === 'string' ? session : '';
    let entry = this.sessions.get(key);
    if (!entry) {
      entry = { state: 'idle', settle: null, turnFiles: 0, since: 0, detail: '', asks: new Set() };
      this.sessions.set(key, entry);
    }
    return entry;
  }

  /** The status line names the tool or command of a session in the state the tray shows
   * (the most urgent), the one that entered it last among those that have one. Each
   * session keeps its own, so one session's events never clear or replace another's. */
  _showDetail() {
    let detail = '';
    let since = -Infinity;
    for (const entry of this.sessions.values()) {
      if (entry.state !== this.state || !entry.detail || entry.since < since) continue;
      detail = entry.detail;
      since = entry.since;
    }
    if (detail === this.detail) return;
    this.detail = detail;
    this.tray.setDetail(detail);
  }

  /** One session's status line detail (`entry`, its record here). */
  _setDetail(entry, detail) {
    entry.detail = detail;
    this._showDetail();
  }

  /** One session's tray state; the tray gets the most urgent of all of them. */
  setState(state, session = '') {
    const key = typeof session === 'string' ? session : '';
    const entry = this._session(key);
    if (entry.settle) {
      this.timers.clearTimeout(entry.settle);
      entry.settle = null;
    }
    if (state !== entry.state) entry.since = this.now();
    entry.state = state;
    this.state = aggregateState([...this.sessions.values()].map((each) => each.state));
    this.tray.setState(this.state);
    this._showDetail();
    if (state === 'done') {
      entry.settle = this.timers.setTimeout(() => {
        entry.settle = null;
        if (this.sessions.get(key) === entry) this.setState('idle', key);
      }, DONE_SETTLE_MS);
    }
    this._settle = entry.settle;
  }

  /** A window session closed: its state no longer counts, and its notifications go, its
   * questions' too (shown or held): the answer that would withdraw them never comes. */
  forget(session) {
    const entry = this.sessions.get(session);
    if (!entry) return;
    if (entry.settle) this.timers.clearTimeout(entry.settle);
    this.sessions.delete(session);
    for (const key of [`turn:${session}`, `service-error:${session}`, ...entry.asks]) this.notifier.withdraw(key);
    this.state = aggregateState([...this.sessions.values()].map((each) => each.state));
    this.tray.setState(this.state);
    this._showDetail();
  }

  /** The window session whose tray state is the error, the one stopped last when several
   * are; '' when none is or the client keeps no sessions. */
  failedSession() {
    let found = '';
    let since = -Infinity;
    for (const [key, entry] of this.sessions) {
      if (!key || entry.state !== 'error' || entry.since < since) continue;
      found = key;
      since = entry.since;
    }
    return found;
  }

  /** What a notification of `session` needs to name it: its own project's name, which is
   * another than the window's for a session of a project not shown. */
  _context(session) {
    if (!session) return {};
    let title = '';
    let project = this.project;
    try {
      title = this.titleOf(session) || '';
      if (typeof this.projectOf === 'function') project = this.projectOf(session) || this.project;
    } catch {
      title = title || '';
    }
    return { session, project, title };
  }

  /** Shows a notification (the notifier skips it while the window is in front). Never throws. */
  _notify(spec) {
    try {
      Promise.resolve(this.notifier.notify(spec)).catch((error) => this.log(`notify: ${error.message}`));
    } catch (error) {
      this.log(`notify: ${error.message}`);
    }
  }

  // -- events ---------------------------------------------------------------------------------

  onEvent(event, session = '') {
    const own = this._session(session);
    const context = this._context(session);
    const project = context.project !== undefined ? context.project : this.project;
    switch (event.type) {
      case 'phase': {
        this.setState(PHASE_TO_TRAY_STATE[event.phase] || 'idle', session);
        if (TERMINAL_PHASES.has(event.phase)) {
          this._setDetail(own, '');
        }
        break;
      }
      case 'tool_start':
        this._setDetail(own, toolDetail(event));
        break;
      case 'tool_end':
        // Clear «Trabajando · {cmd}» as soon as the call ends, so it never shows a finished
        // command (2026-09-29 UX audit). A following `tool_start` sets it again.
        this._setDetail(own, '');
        break;
      case 'approval_request': {
        this._setDetail(own, event.command || '');
        // The composer's automatic mode already allowed it: nothing waits for the person.
        if (event.auto) break;
        const spec = permissionNotification(event, project, context);
        own.asks.add(spec.key);
        this._notify(spec);
        break;
      }
      case 'approval_resolved':
        own.asks.delete(`approval:${event.id}`);
        this.notifier.withdraw(`approval:${event.id}`);
        break;
      case 'permission_request': {
        const spec = componentPermissionNotification(event, context);
        own.asks.add(spec.key);
        this._notify(spec);
        break;
      }
      case 'permission_resolved':
        own.asks.delete(`permission:${event.id}`);
        this.notifier.withdraw(`permission:${event.id}`);
        break;
      case 'turn_changes':
        own.turnFiles = Number(event.total_files) || 0;
        this.turnFiles = own.turnFiles;
        break;
      case 'service_error':
        this.setState('error', session);
        this._notify(serviceErrorNotification(event, this.now(), context));
        this.refreshUsage();
        break;
      case 'rate_limit_near':
        this.refreshUsage();
        break;
      case 'resume_started':
        this.notifier.withdraw(session ? `service-error:${session}` : 'service-error');
        this.setState('working', session);
        break;
      case 'model_changed':
        // The tray's usage menu names the model and its service (design 2b).
        this.refreshUsage();
        break;
      case 'turn_complete': {
        const files = own.turnFiles;
        own.turnFiles = 0;
        this.turnFiles = 0;
        if (event.stop_reason === 'end_turn') {
          this._notify(doneNotification(project, files, context));
        }
        this.refreshUsage();
        break;
      }
      case 'error':
        own.turnFiles = 0;
        this.turnFiles = 0;
        this.setState('error', session);
        break;
      default:
        break;
    }
    if (event.type === 'phase' || event.type === 'turn_complete') this._schedulePoll();
  }

  /**
   * The tray menu's own actions (`tray-menu.js` ids): «Reintentar ahora» and «Cambiar modelo».
   */
  onTrayAction(id) {
    switch (id) {
      case 'retry': {
        // The tray names no session: the one whose turn stopped on the error it shows.
        const failed = this.failedSession();
        this.onAction(failed ? { session: failed } : null, 'retry');
        break;
      }
      case 'change-model':
        this.onAction(null, 'change-model');
        break;
      default:
        break;
    }
  }

  /** Handles a notification or tray button. A spec with its own `onAction` (the updater's
   * «Actualización lista») handles itself. */
  onAction(spec, action) {
    // Never act on a button the notification did not offer. A permission shown cut or
    // incomplete has no Permitir; asking for one anyway only opens the window at the card.
    // A notification of one session opens the window on that session.
    const session = spec && typeof spec.session === 'string' ? spec.session : '';
    if ((action === 'allow' || action === 'deny') && !(spec && (spec.actions || []).some((a) => a.id === action))) {
      this.focusWindow();
      this._reveal(session, spec);
      return;
    }
    if (spec && typeof spec.onAction === 'function') {
      try {
        spec.onAction(action);
      } catch (error) {
        this.log(`notification action: ${error.message}`);
      }
      return;
    }
    // Each answer goes to the session that asked; without one, to the selected session.
    if ((action === 'allow' || action === 'deny') && spec && spec.permissionId) {
      const decision = action === 'allow' ? 'allow_session' : 'deny';
      const answer = session
        ? this.core.answerPermission(spec.permissionId, decision, session)
        : this.core.answerPermission(spec.permissionId, decision);
      Promise.resolve(answer).catch((error) => this.log(`permission from a notification: ${error.message}`));
    } else if (action === 'allow' || action === 'deny') {
      const answer = session
        ? this.core.approve(spec.approvalId, action === 'allow', '', session)
        : this.core.approve(spec.approvalId, action === 'allow');
      Promise.resolve(answer).catch((error) => this.log(`approve from a notification: ${error.message}`));
    } else if (action === 'retry') {
      Promise.resolve(session ? this.resume(session) : this.resume()).catch((error) =>
        this.log(`resume: ${error.message}`),
      );
    } else if (action === 'change-model') {
      // «Cambiar modelo»: the picker is the window's model menu.
      this.focusWindow();
      this.toRenderer('app:open-model-menu');
    } else if (action === 'open' || action === 'view-changes') {
      this.focusWindow();
      this._reveal(session, spec);
    }
  }

  /** Shows `session` (when given), then reveals the card the notification named. Showing
   * one of another project opens that project first: the card is revealed once it is. */
  _reveal(session, spec) {
    const reveal = () => this.toRenderer('app:reveal', spec ? spec.reveal : undefined);
    let shown = null;
    try {
      shown = session ? this.select(session) : null;
    } catch (error) {
      this.log(`select: ${error.message}`);
    }
    if (shown && typeof shown.then === 'function') {
      shown.then(reveal, (error) => {
        this.log(`select: ${error && error.message}`);
        reveal();
      });
      return;
    }
    reveal();
  }

  // -- usage ------------------------------------------------------------------------------------

  async refreshUsage() {
    try {
      this.tray.setUsage(await this.core.usage());
    } catch (error) {
      this.log(`usage: ${error.message}`);
    }
  }

  _schedulePoll() {
    if (this._stopped) return;
    if (this._poll) this.timers.clearTimeout(this._poll);
    const busy = this.state === 'working' || this.state === 'permission';
    this._poll = this.timers.setTimeout(async () => {
      this._poll = null;
      await this.refreshUsage();
      this._schedulePoll();
    }, busy ? POLL_BUSY_MS : POLL_IDLE_MS);
  }

  /** Once the core is open: the first usage read and polling. */
  async start() {
    this._schedulePoll();
    try {
      const usage = await this.core.usage();
      this.tray.setUsage(usage);
    } catch (error) {
      this.log(`on open: ${error.message}`);
    }
  }

  stop() {
    this._stopped = true;
    for (const timer of [this._poll, this._settle]) if (timer) this.timers.clearTimeout(timer);
    for (const entry of this.sessions.values()) if (entry.settle) this.timers.clearTimeout(entry.settle);
    this._poll = null;
    this._settle = null;
  }
}

module.exports = { StatusHub, POLL_BUSY_MS, POLL_IDLE_MS, aggregateState };
