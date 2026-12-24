'use strict';

/**
 * Everything the renderer may reach.
 *
 * Each channel starts work or reports it. The token, the port and the core process stay in
 * the main process, so a bug in page script cannot drive the agent on its own.
 */

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { app, dialog, ipcMain } = require('electron');

const { currentBranch } = require('./git');
const { activityFromCoreEvent, createActivity, reduceActivity } = require('./updater/state');
const { Notifier } = require('./notifications');
const { StatusHub } = require('./status-hub');
const attachIpc = require('./attach-ipc');
const { CoreSupervisor } = require('./supervisor');

/**
 * The skills the person activated in the composer, as a clean list of names, or null when
 * there are none. Page script never drives the agent on its own; a non-string or empty name
 * is dropped here before it reaches the core.
 */
/** The composer's thinking level, or null for the session's own budget. */
const THINKING_LEVELS = new Set(['off', 'normal', 'long', 'free']);
function thinkingOf(value) {
  if (value === undefined || value === null) return null;
  if (!THINKING_LEVELS.has(value)) throw new Error('invalid thinking');
  return value;
}

function skillsOf(value) {
  if (value === undefined || value === null) return null;
  if (!Array.isArray(value)) throw new Error('invalid skills');
  const names = value.filter((name) => typeof name === 'string' && name);
  return names.length ? names : null;
}

/**
 * Show `/home/someone/work/thing` as `~/work/thing`. Done here, not in CSS: `direction: rtl`
 * (to keep a long path's tail visible) let bidi move the leading slash to the end, and the
 * window showed `home/user/…/desktop/`, a path that does not exist.
 */
function forDisplay(absolute) {
  const home = os.homedir();
  return absolute === home || absolute.startsWith(`${home}/`)
    ? `~${absolute.slice(home.length)}`
    : absolute;
}

/** The recent list for the project menu. Each entry gets `display`, its path shortened to
 * `~/…`. `path` stays exactly what the core gave, and is what opening or forgetting one
 * sends back. */
function withDisplay(projects) {
  return projects.map((entry) =>
    entry && typeof entry.path === 'string' ? { ...entry, display: forDisplay(entry.path) } : entry,
  );
}

/** A project root as the core spells it, symlinks resolved, so one folder reached under two
 * spellings is one project here too. One that does not resolve is kept as given: the core
 * says why it cannot be opened. */
function realRoot(root) {
  try {
    return fs.realpathSync(path.resolve(root));
  } catch {
    return root;
  }
}

/** The label of the model the core serves now (`GET /models`' `active`), or ''. */
async function servedModelLabel(core) {
  try {
    const { groups = [], active = null } = await core.models();
    for (const group of groups) {
      for (const model of group.models || []) if (model.id === active) return model.label || model.id;
    }
  } catch {
    // No catalog: the chip shows the model as unknown.
  }
  return '';
}

/** Phases that mean a turn has stopped, whatever the reason. */
const TERMINAL_PHASES = new Set(['done', 'interrupted', 'failed']);

/** A window session id or a conversation id as the core makes them. */
const SESSION_ID = /^[A-Za-z0-9_-]{1,128}$/;
const isId = (value) => typeof value === 'string' && SESSION_ID.test(value);

/** At most this many window sessions stay open in the core; past it, the one selected
 * longest ago that has nothing to show (no turn, question, unseen end or error) is closed.
 * Each open session holds an engine in the core. A choice, not a measurement. */
const MAX_OPEN_SESSIONS = 8;

/** A title the person typed, as the core stores it: one line, collapsed, at most 80. */
function cleanTitle(value) {
  if (typeof value !== 'string') return null;
  return value.replace(/\s+/g, ' ').trim().slice(0, 80);
}

/** Whether an activity record (updater/state.js) has a turn asked for or under way. A
 * scheduled resume alone is not work: its session shows the error that stopped it. */
function isWorking(record) {
  if (!record) return false;
  return Boolean(record.requested) || (record.phase !== null && record.phase !== undefined && !TERMINAL_PHASES.has(record.phase));
}

/**
 * One window session's marks for the sidebar, from its events: the questions that wait
 * (`asks`, key -> the event that asked), a finished turn the person has not seen (`unread`)
 * and a last turn that ended in an error (`error`), and when main saw that unseen end
 * (`endedAt`, ms; the sidebar of another project names it). Pure: `markEvent(marks, event,
 * {selected, now})` changes `marks`. The events are kept because the window draws a
 * session again from history, which holds only answered questions (`sessions:asks`).
 */
function createMarks() {
  return { asks: new Map(), unread: false, error: false, endedAt: null };
}

function markEvent(marks, event, { selected = false, now = Date.now() } = {}) {
  const unseen = () => {
    if (selected) return;
    marks.unread = true;
    marks.endedAt = now;
  };
  switch (event && event.type) {
    case 'approval_request':
      if (!event.auto && event.id) marks.asks.set(`approval:${event.id}`, event);
      break;
    case 'approval_resolved':
      marks.asks.delete(`approval:${event.id}`);
      break;
    case 'permission_request':
      if (event.id) marks.asks.set(`permission:${event.id}`, event);
      break;
    case 'permission_resolved':
      marks.asks.delete(`permission:${event.id}`);
      break;
    case 'budget_reached':
      if (event.id) marks.asks.set(`budget:${event.id}`, event);
      break;
    case 'budget_decision':
      marks.asks.delete(`budget:${event.id}`);
      break;
    case 'wake_started':
    case 'resume_started':
      marks.error = false;
      break;
    case 'phase':
      if (!TERMINAL_PHASES.has(event.phase)) marks.error = false;
      break;
    case 'turn_complete':
      marks.asks.clear();
      marks.error = event.stop_reason === 'provider_failure';
      unseen();
      break;
    case 'error':
      marks.asks.clear();
      marks.error = true;
      unseen();
      break;
    default:
      break;
  }
  return marks;
}

/** The events that can change a session's status: only they push the sidebar's state. */
const STATUS_EVENTS = new Set([
  'phase',
  'approval_request',
  'approval_resolved',
  'permission_request',
  'permission_resolved',
  'budget_reached',
  'budget_decision',
  'wake_started',
  'resume_started',
  'turn_complete',
  'error',
]);

/** `working | ask | unread | error | idle`, the most pressing first. */
function statusOf(marks, record) {
  if (marks && marks.asks.size) return 'ask';
  if (isWorking(record)) return 'working';
  if (marks && marks.error) return 'error';
  if (marks && marks.unread) return 'unread';
  return 'idle';
}

/**
 * `onAgentActivity` hears turns, phases and pending resumes (`{type: 'turn-requested' |
 * 'turn-request-failed' | 'turn-ended' | 'resume-scheduled' | 'resume-settled'}`,
 * `{type: 'phase', phase}`). The updater uses it to know the agent is idle before it restarts.
 *
 * `projectRoot`, when given, pins the one project this window opens (the old single-project
 * behaviour, kept for callers such as tests). The app does not pass it. `core:open` then
 * opens the most recently opened project (design 1f), or returns `{needsProject: true,
 * projects}` so the window shows the picker. `core:open-project` (also the picker's «Abrir»
 * and the header chip's switch) opens any path in the same core: one `cogito serve` holds
 * the window sessions of every project. The project left keeps its sessions that still work,
 * wait on the person or have an unseen end or error (`sessions:state`'s `elsewhere`); its
 * idle ones close and its shares stop.
 *
 * `browser` (browser/ipc.js), when given, answers the core's `browser_command` events, shows
 * the selected session's tabs, and closes a session's tabs when that session closes.
 * `gallery` (gallery/ipc.js), when given, closes its page views at the same moments.
 */
function register({
  core,
  window,
  projectRoot = null,
  tray,
  trayHost,
  onAgentActivity = () => {},
  isPackaged = false,
  supervision = {},
  graph = null,
  browser = null,
  gallery = null,
}) {
  const toRenderer = (channel, payload) => {
    if (!window.isDestroyed()) window.webContents.send(channel, payload);
  };

  // The context store's state (graph-keeper.js), for the header chip: pushed as it changes
  // and readable on load, since the first run can finish before the page is listening.
  // «Reintentar» asks the keeper again and answers with what it found.
  if (graph) {
    graph.on('state', (state) => toRenderer('graph:state', state));
    ipcMain.handle('graph:state', async () => graph.state);
    ipcMain.handle('graph:ensure', async () => graph.ensure({ announce: true }));
  }

  // The project the window shows. Null until one is open. Window sessions of other projects
  // can stay open beside its own (`elsewhere`), in the same core.
  let activeRoot = null;
  // A project being opened (its root), or null: another switch is refused meanwhile, and no
  // sidebar state is pushed (the answer carries the next one).
  let switching = null;
  // True while a core restart reopens the sessions (`reopenAll`): the only state pushed is
  // the one that tells the window the new ids (`remapped`). One sent before it would name
  // ids the window has never drawn, or none at all.
  let remapping = false;

  // What each window session is doing (updater/state.js's activity record, one per session
  // under `sessions`), so the sidebar can say which ones work and the updater waits for
  // them. Activity with no session (a model switch) is the record's own.
  let tracked = createActivity();
  const recordOf = (sid) => (sid && tracked.sessions ? tracked.sessions[sid] : null) || null;
  const anyWorking = () =>
    isWorking(tracked) || Object.values(tracked.sessions || {}).some((record) => isWorking(record));
  const notifyActivity = (activity) => {
    tracked = reduceActivity(tracked, activity);
    onAgentActivity(activity);
    if (activity && activity.session) pushState();
  };

  // Busy from the moment a turn is asked for, not from its first phase event: an update
  // must never restart in the gap between the two. The turn is the selected session's; a
  // client that keeps no list of sessions (an older one, a test's) has just the one, and
  // its activity is told as it always was.
  const requestingTurn = async (request, sid = openList().length ? core.sessionId : '') => {
    const own = (activity) => (sid ? { ...activity, session: sid } : activity);
    notifyActivity(own({ type: 'turn-requested' }));
    try {
      return await request();
    } catch (error) {
      notifyActivity(own({ type: 'turn-request-failed' }));
      throw error;
    } finally {
      // A first message names its conversation: the list is read again for its title.
      refreshConversationsSoon();
    }
  };

  // «Reintentar ahora» (from the window, a notification or the tray) asks for a turn too, of
  // the session it names, else the selected one.
  const resumeTurn = (sid) =>
    isId(sid) ? requestingTurn(() => core.resume(sid), sid) : requestingTurn(() => core.resume());

  // -- window sessions ---------------------------------------------------------------------
  // The project's conversations as the core last listed them (not archived), each session's
  // marks, and when each was last selected.
  let conversations = [];
  const marks = new Map();
  const selectedAt = new Map();
  // The sessions whose event stream is followed now, so a session shown again after a
  // project switch is never followed twice.
  const following = new Set();
  // Opens sent to the core and not answered yet: a sweep for orphans waits for them.
  let opensInFlight = 0;
  const marksOf = (sid) => {
    let entry = marks.get(sid);
    if (!entry) {
      entry = createMarks();
      marks.set(sid, entry);
    }
    return entry;
  };
  const openList = () => (typeof core.openSessions === 'function' ? core.openSessions() : []);
  const sessionsOpen = () => {
    const list = openList();
    if (list.length || !core.sessionId) return list;
    // A client with no list (an older one, a test's): its one session.
    return [{ id: core.sessionId, root: activeRoot, conversation: null, title: '' }];
  };
  const openEntry = (sid) => sessionsOpen().find((entry) => entry.id === sid) || null;
  /** Whether two project roots name the same folder. */
  const sameRoot = (a, b) => typeof a === 'string' && typeof b === 'string' && path.resolve(a) === path.resolve(b);
  /** Whether an open session belongs to the project the window shows. */
  const inActive = (entry) => !activeRoot || !entry || !entry.root || sameRoot(entry.root, activeRoot);
  // The titles of open sessions of other projects, kept as their project's list said when
  // the window left it, then as `GET /sessions` reads them (`refreshElsewhere`).
  const knownTitles = new Map();
  const conversationOf = (sid) => {
    const open = openEntry(sid);
    if (!open || !inActive(open)) return null;
    return conversations.find((entry) => entry.open === sid || (open.conversation && entry.id === open.conversation)) || null;
  };
  const titleOf = (sid) => {
    const listed = conversationOf(sid);
    if (listed && listed.title) return listed.title;
    if (knownTitles.get(sid)) return knownTitles.get(sid);
    const open = openEntry(sid);
    return (open && open.title) || '';
  };
  /** The name of the project an open session belongs to, for its notifications. */
  const projectOf = (sid) => {
    const open = openEntry(sid);
    return open && open.root ? path.basename(open.root) : activeRoot ? path.basename(activeRoot) : '';
  };

  /** What the sidebar draws: `{project, selected, sessions: [{id, conversation, title,
   * status}], conversations, elsewhere}`. `sessions` are the shown project's; `elsewhere` the
   * open sessions of other projects that are not idle, `{id, conversation, title, status,
   * project, projectRoot, endedAt?}` (`endedAt`: when main saw an unseen end, ISO).
   * `remapped` (old id -> new) after a core restart. */
  function snapshot(extra = {}) {
    const open = sessionsOpen();
    const elsewhere = [];
    for (const entry of open) {
      if (inActive(entry)) continue;
      const own = marks.get(entry.id);
      const status = statusOf(own, recordOf(entry.id));
      if (status === 'idle') continue;
      const row = {
        id: entry.id,
        conversation: entry.conversation || null,
        title: titleOf(entry.id),
        status,
        project: path.basename(entry.root),
        projectRoot: forDisplay(entry.root),
      };
      if (status === 'unread' && own && Number.isFinite(own.endedAt)) row.endedAt = new Date(own.endedAt).toISOString();
      elsewhere.push(row);
    }
    return {
      project: activeRoot ? path.basename(activeRoot) : '',
      selected: core.sessionId || null,
      sessions: open.filter(inActive).map((entry) => {
        const listed = conversationOf(entry.id);
        return {
          id: entry.id,
          conversation: (listed && listed.id) || entry.conversation || null,
          title: titleOf(entry.id),
          status: statusOf(marks.get(entry.id), recordOf(entry.id)),
        };
      }),
      conversations,
      elsewhere,
      ...extra,
    };
  }

  // Pushed whenever what it holds changes, never twice the same.
  let lastPushed = '';
  function pushState(extra = null) {
    if (!activeRoot || switching) return;
    if (remapping && !(extra && extra.remapped)) return;
    const state = snapshot(extra || {});
    const text = JSON.stringify(state);
    if (!extra && text === lastPushed) return;
    lastPushed = text;
    toRenderer('sessions:state', state);
  }

  /** Reads the project's conversations again (titles, last messages, which are open). */
  async function refreshConversations() {
    const root = activeRoot;
    if (!root || typeof core.listConversations !== 'function') return;
    try {
      const answer = await core.listConversations(root);
      if (root !== activeRoot) return;
      conversations = Array.isArray(answer && answer.conversations) ? answer.conversations : [];
    } catch {
      return; // an older core, or none: the list stays what it was
    }
    pushState();
  }
  let refreshTimer = null;
  function refreshConversationsSoon() {
    if (refreshTimer) return;
    refreshTimer = setTimeout(() => {
      refreshTimer = null;
      refreshConversations();
    }, 250);
    refreshTimer.unref?.();
  }

  /** Make `sid` the window's session: what it shows and what every window call acts on. A
   * session of another project is shown by opening that project (`showSession`). */
  function selectSession(sid) {
    if (!inActive(openEntry(sid))) return false;
    if (typeof core.select === 'function') {
      if (!core.select(sid)) return false;
    } else if (core.sessionId !== sid) {
      return false;
    }
    marksOf(sid).unread = false;
    selectedAt.set(sid, Date.now());
    // Browser tabs are the session's: the window shows its own, the others' stay hidden.
    // Pages are the project's: another session of it keeps them.
    if (browser) browser.sessionChanged(sid, activeRoot);
    if (gallery) gallery.sessionChanged(sid, activeRoot);
    // A question held while its session was in front is offered once it is not.
    notifier.offerHeld();
    pushState();
    return true;
  }

  /** Forget a window session that closed (here or in the core). */
  function forgetSession(sid) {
    marks.delete(sid);
    selectedAt.delete(sid);
    followedAgain.delete(sid);
    following.delete(sid);
    knownTitles.delete(sid);
    notifyActivity({ type: 'session-closed', session: sid });
    hub.forget(sid);
    // Its browser tabs close with it (kept over a core restart: `reopenAll`).
    if (browser) browser.sessionClosed(sid);
  }

  /** Past `MAX_OPEN_SESSIONS`, the idle session selected longest ago is closed. */
  async function closeIdleSurplus() {
    const open = openList();
    if (open.length <= MAX_OPEN_SESSIONS || typeof core.closeSession !== 'function') return;
    const idle = open
      .filter((entry) => entry.id !== core.sessionId)
      .filter((entry) => statusOf(marks.get(entry.id), recordOf(entry.id)) === 'idle')
      .sort((a, b) => (selectedAt.get(a.id) || 0) - (selectedAt.get(b.id) || 0));
    for (const entry of idle.slice(0, open.length - MAX_OPEN_SESSIONS)) await closeWindowSession(entry.id);
  }

  /** Close a window session in the core and forget it here. A close the core refused may
   * leave it there, holding its conversation: it is swept later (`sweepOrphans`). */
  async function closeWindowSession(sid) {
    try {
      await core.closeSession(sid);
    } catch {
      // the core is gone, or it still has the session
      sweepOrphansLater();
    }
    forgetSession(sid);
  }

  /** Open a window session on `conversation` ('new' or a root id) of the open project,
   * follow its events and select it. Answers `{id}`, or `{error, code}` (`switched`: the
   * window showed another project by the time it opened). */
  async function openWindowSession(conversation) {
    const root = activeRoot;
    if (!root) return { error: 'no project', code: 'no_project' };
    // The window may show another project by the time the open answers (a switch needs no
    // open when its session is still open): then nothing is selected here.
    const left = () => root !== activeRoot || Boolean(switching);
    const moved = { error: 'project changed', code: 'switched' };
    let sid;
    for (let attempt = 0; ; attempt += 1) {
      try {
        sid = await openOn(root, { conversation, select: false });
        break;
      } catch (error) {
        const holder = error && error.code === 'already_open' && error.payload && isId(error.payload.id) ? error.payload.id : null;
        // Already open in this core: that session is the answer.
        if (holder && stillOpen(holder)) {
          if (left()) return moved;
          if (selectSession(holder)) return { id: holder };
        } else if (holder && attempt === 0 && opensInFlight === 0) {
          // A window session nobody here holds has it (an open that timed out, which the
          // core finished later): it gives way, and the open is asked again.
          try {
            await core.closeSession(holder);
          } catch {
            // already gone
          }
          continue;
        }
        // The core may still finish an open that timed out: the session it makes is closed.
        if (error && error.code === 'timeout') sweepOrphansLater();
        return { error: (error && error.message) || 'failed', code: (error && error.code) || null };
      }
    }
    sid = sid || core.sessionId;
    if (left()) {
      // Idle in a project not shown: closed, as leaving that project closed the others.
      await closeWindowSession(sid);
      return moved;
    }
    ensureFollowed(sid);
    selectSession(sid);
    await closeIdleSurplus();
    await refreshConversations();
    return { id: sid };
  }

  /** `core.openSession`, counted while it is under way (`sweepOrphans`). */
  async function openOn(root, options) {
    opensInFlight += 1;
    try {
      return options ? await core.openSession(root, options) : await core.openSession(root);
    } finally {
      opensInFlight -= 1;
    }
  }

  /** Follow `sid`'s events unless its stream is followed already. */
  function ensureFollowed(sid) {
    if (sid && !following.has(sid)) follow(sid);
  }

  /** The titles of the open sessions of other projects as the core reads them now (a first
   * message names a new conversation), for «Otros proyectos» and their notifications. */
  async function refreshElsewhere() {
    if (typeof core.windowSessions !== 'function') return;
    let listed;
    try {
      listed = await core.windowSessions();
    } catch {
      return;
    }
    for (const entry of listed && Array.isArray(listed.sessions) ? listed.sessions : []) {
      if (!entry || !isId(entry.id) || typeof entry.title !== 'string' || !entry.title) continue;
      const open = openEntry(entry.id);
      if (open && !inActive(open)) knownTitles.set(entry.id, entry.title);
    }
    pushState();
  }
  let elsewhereTimer = null;
  function refreshElsewhereSoon() {
    if (elsewhereTimer) return;
    elsewhereTimer = setTimeout(() => {
      elsewhereTimer = null;
      refreshElsewhere();
    }, 250);
    elsewhereTimer.unref?.();
  }

  // After an open that timed out the core may still finish it, leaving a window session
  // nobody holds, with its conversation and engine. Swept a few times afterwards, never while
  // an open is under way. Before one core served every project, the core was restarted.
  const SWEEP_DELAYS_MS = [30_000, 120_000, 300_000];
  function sweepOrphansLater() {
    for (const delay of SWEEP_DELAYS_MS) setTimeout(() => sweepOrphans(), delay).unref?.();
  }
  async function sweepOrphans() {
    if (opensInFlight > 0 || typeof core.windowSessions !== 'function') return;
    let listed;
    try {
      listed = await core.windowSessions();
    } catch {
      return;
    }
    if (opensInFlight > 0) return;
    for (const entry of listed && Array.isArray(listed.sessions) ? listed.sessions : []) {
      if (!entry || !isId(entry.id) || stillOpen(entry.id)) continue;
      try {
        await core.closeSession(entry.id);
      } catch {
        // already gone
      }
    }
  }

  // The tray, the taskbar and system notifications follow the core's events from one place
  // (status-hub.js). The renderer gets the same events on `core:event`.
  const log = (message) => process.stderr.write(`[status] ${message}\n`);
  const focusWindow = () => (tray ? tray.showWindow() : window.show());
  let hub = null;
  const notifier = new Notifier({
    window,
    onAction: (spec, action) => hub.onAction(spec, action),
    log,
    isSelected: (sid) => core.sessionId === sid,
  });
  hub = new StatusHub({
    tray,
    notifier,
    core,
    resume: resumeTurn,
    // A notification names its session («<proyecto> · <título>», its own project's name)
    // and a click on it shows that session, opening its project when it is another.
    titleOf,
    projectOf,
    select: (sid) => showFromOutside(sid),
    // No project chosen yet (fresh install, or a folder picked later): tray and
    // notifications show an empty name until `openProject` below sets the real one. Never
    // the packaged build's install directory (an audit finding).
    project: projectRoot ? path.basename(projectRoot) : '',
    toRenderer,
    focusWindow,
    log,
  });
  if (tray) {
    // The tray names no session: the hub resumes the one whose turn stopped on the error
    // the tray shows, not whichever is selected.
    tray.onRetry = () => hub.onTrayAction('retry');
    tray.onAction = (id) => hub.onTrayAction(id);
  }
  // Quitting: nothing resumes behind the app on its way out (the core is stopped next), in
  // any of the open sessions. Ahead of index.js's own handler, registered earlier, whose
  // `core.stop()` forgets the sessions this needs to name.
  const onQuitFirst = typeof app.prependListener === 'function' ? app.prependListener.bind(app) : app.on.bind(app);
  onQuitFirst('before-quit', () => {
    const open = openList();
    if (!open.length) {
      Promise.resolve(core.sessionId ? core.cancelResume('quit') : null).catch(() => {});
      return;
    }
    for (const entry of open) Promise.resolve(core.cancelResume('quit', entry.id)).catch(() => {});
  });
  app.on('before-quit', () => {
    hub.stop();
    notifier.destroy();
  });

  // The stream ends only with the session or the core, so an open turn or a scheduled
  // resume will never report its end over it. Its session counts as idle from then on.
  const streamEnded = (sid) => {
    if (sid) {
      notifyActivity({ type: 'session-closed', session: sid });
      return;
    }
    notifyActivity({ type: 'turn-ended' });
    notifyActivity({ type: 'resume-settled' });
  };

  /** Whether `sid` is still a session this window follows. */
  const stillOpen = (sid) =>
    Boolean(sid) && (typeof core.isOpen === 'function' ? core.isOpen(sid) : core.sessionId === sid);

  // A stream that ends while the core and its session are still up is attached again: the
  // session's events wait in its queue meanwhile (`server/events.py`), so nothing is lost
  // but the one in flight, and a replayed event draws nothing twice (chat.js). Before, the
  // window stopped hearing the turn until the app was restarted. At most a few times a
  // minute per session, so a stream that keeps failing is still reported.
  const REATTACH_DELAY_MS = 1000;
  const REATTACH_WINDOW_MS = 60_000;
  const REATTACH_MAX = 5;
  const followedAgain = new Map();
  function followAgain(sessionId) {
    if (!stillOpen(sessionId)) return false;
    const now = Date.now();
    const recent = (followedAgain.get(sessionId) || []).filter((at) => now - at < REATTACH_WINDOW_MS);
    if (recent.length >= REATTACH_MAX) {
      followedAgain.set(sessionId, recent);
      return false;
    }
    recent.push(now);
    followedAgain.set(sessionId, recent);
    setTimeout(() => {
      if (stillOpen(sessionId)) ensureFollowed(sessionId);
    }, REATTACH_DELAY_MS);
    return true;
  }

  // Not awaited by its caller: it runs until the session closes (this project's core stops,
  // on quit or a later switch), so the handler can return and let the window render. A
  // failure is reported the same way a turn failure is.
  function attachStream() {
    // The session this stream follows: a browser answer goes back to it, whatever opens next.
    const sessionId = core.sessionId;
    if (browser) browser.sessionChanged(sessionId, activeRoot);
    if (gallery) gallery.sessionChanged(sessionId, activeRoot);
    selectedAt.set(sessionId, Date.now());
    ensureFollowed(sessionId);
    hub.start();
  }

  /** Follow one window session's events. Each goes to the window tagged with its session
   * (the core's events carry none), and to the hub and the updater as that session's. */
  function follow(sessionId) {
    // A client that keeps no list of sessions (an older one, a test's) has one session, and
    // the hub and the updater hear it as they always did.
    const tagged = openList().length > 0;
    const own = (activity) => (tagged ? { ...activity, session: sessionId } : activity);
    following.add(sessionId);
    // Its stream is over (and may be followed again from here on).
    const over = () => following.delete(sessionId);
    core
      .streamEvents((event) => {
        // The core asking the browser for something: main's to answer, not the window's.
        if (browser && browser.onCoreEvent(event, sessionId)) return;
        toRenderer('core:event', { ...event, session: sessionId });
        // Approvals and component permission requests both notify from the hub.
        hub.onEvent(event, tagged ? sessionId : '');
        markEvent(marksOf(sessionId), event, { selected: core.sessionId === sessionId });
        // Turns, phases and scheduled resumes, for the updater's idle check, in the order
        // `activityFromCoreEvent` gives, which never leaves an idle gap inside a turn.
        for (const activity of activityFromCoreEvent(event)) notifyActivity(own(activity));
        if (event.type === 'phase' && TERMINAL_PHASES.has(event.phase)) toRenderer('core:idle', { session: sessionId });
        // A turn's end changes the list: its last message, and a first one names it.
        if (event.type === 'turn_complete' || event.type === 'error') refreshConversationsSoon();
        if (STATUS_EVENTS.has(event.type)) {
          pushState();
          // A session of a project not shown: its title as the core reads it after a turn.
          // It stays open until the window leaves the project it shows next, or the cap
          // closes it once idle: between a turn's last phase and its end it reads idle for
          // a moment, and closing it then would lose the end the person has not seen.
          const ended = event.type === 'turn_complete' || event.type === 'error';
          if (ended && !inActive(openEntry(sessionId))) refreshElsewhereSoon();
        }
      }, sessionId)
      .then((how) => {
        over();
        if (how === 'ended' && followAgain(sessionId)) return;
        streamEnded(tagged ? sessionId : null);
      })
      .catch((error) => {
        over();
        // the session closed; not a failure
        if (error.name === 'AbortError') return streamEnded(tagged ? sessionId : null);
        const failed = () => {
          streamEnded(tagged ? sessionId : null);
          toRenderer('core:event', { type: 'error', message: `event stream: ${error.message}`, session: sessionId });
        };
        // A dead core takes its stream with it. The supervisor reports that on
        // `core:supervisor`; a second, vaguer error on top would only confuse.
        if (!supervisor) {
          if (!followAgain(sessionId)) failed();
          return;
        }
        supervisor.streamLost().then((accounted) => {
          if (accounted) return streamEnded(tagged ? sessionId : null);
          if (!followAgain(sessionId)) failed();
        });
      });
  }

  /** After a core restart: every conversation that was open, of every project, is opened
   * again on the new core on its own project, the one that was selected selected again, and
   * the window told which new id each old one has (`remapped`). What each showed in the
   * sidebar (an unseen end, an error) and its title carry over to its new id. No other
   * state goes out meanwhile (`remapping`): forgetting the old ids and opening the new ones
   * each change the list. `owed` is `reopening`, kept over a retry. */
  async function reopenAll(root, owed) {
    remapping = true;
    try {
      await reopenEach(root, owed);
    } finally {
      remapping = false;
    }
  }

  async function reopenEach(root, owed) {
    const { before, selected: wasSelected } = owed;
    // Their browser tabs wait for the new ids instead of closing with the old ones.
    if (browser) browser.holdSessions(before.map((entry) => entry.id));
    // Read once: a retry finds the old ids forgotten by the attempt before.
    if (!owed.carried) {
      owed.carried = new Map(
        before.map((entry) => [entry.id, { marks: marks.get(entry.id) || null, title: knownTitles.get(entry.id) || '' }]),
      );
    }
    const carried = owed.carried;
    // A retry on a core that stayed up: what the attempt before opened is closed there, not
    // only forgotten here, or it would keep its conversation and its reopen be refused.
    for (const entry of openList()) {
      if (!before.some((old) => old.id === entry.id)) await closeWindowSession(entry.id);
    }
    if (typeof core.forgetSessions === 'function') core.forgetSessions();
    for (const entry of before) forgetSession(entry.id);
    const remapped = {};
    let shown = null;
    for (const entry of before) {
      const own = entry.root || root;
      try {
        const sid = (await openOn(own, entry.conversation ? { conversation: entry.conversation } : {})) || core.sessionId;
        remapped[entry.id] = sid;
        const kept = carried.get(entry.id);
        if (kept && kept.marks) Object.assign(marksOf(sid), { unread: kept.marks.unread, error: kept.marks.error, endedAt: kept.marks.endedAt });
        if (kept && kept.title) knownTitles.set(sid, kept.title);
        if (sameRoot(own, root) && (entry.id === wasSelected || !shown)) shown = sid;
      } catch (error) {
        process.stderr.write(`[sessions] could not reopen ${entry.conversation || entry.id}: ${error && error.message}\n`);
        // The core may still finish an open that timed out: the session it makes is closed.
        if (error && error.code === 'timeout') sweepOrphansLater();
      }
    }
    // Nothing of the project shown could be reopened: its latest conversation, as on a
    // first open.
    if (!shown) shown = (await openFirst(root)).id || core.sessionId;
    const selected = shown;
    if (typeof core.select === 'function') core.select(selected);
    if (browser) {
      browser.remap(remapped);
      browser.sessionChanged(core.sessionId, root);
    }
    if (gallery) gallery.sessionChanged(core.sessionId, root);
    selectedAt.set(core.sessionId, Date.now());
    // The list read without pushing it: the window must learn the new ids (`remapped`)
    // before any state or event that names them, or it would take the new selected id for
    // a session it has never drawn.
    if (typeof core.listConversations === 'function') {
      try {
        const answer = await core.listConversations(root);
        if (Array.isArray(answer && answer.conversations)) conversations = answer.conversations;
      } catch {
        // the list stays what it was
      }
    }
    pushState({ remapped });
    for (const entry of openList()) ensureFollowed(entry.id);
    hub.start();
    // Each reopen recorded its own project as recent; the one shown goes last.
    touchRecent(root);
  }

  /** Record `root` as the most recent project (the next launch opens it). Best effort. */
  function touchRecent(root) {
    if (typeof core.touchProject !== 'function') return;
    Promise.resolve(core.touchProject(root)).catch(() => {});
  }

  // The sessions open when the core died, `{before, selected}`, and what each showed
  // (`carried`, set by the first attempt): kept until they are open on a new core, so a
  // restart that fails halfway is retried with the whole list, not the half it reopened.
  let reopening = null;

  // A core that reports its own exits (core.js's `Core`) is restarted when it dies unasked
  // (supervisor.js): every project's open sessions are reopened and their streams
  // reattached, so the renderer keeps getting `core:event`. The renderer is told on
  // `core:supervisor`.
  const supervisor =
    typeof core.on === 'function'
      ? new CoreSupervisor({
          core,
          recover: async () => {
            if (!reopening) reopening = { before: openList(), selected: core.sessionId };
            const { before } = reopening;
            const started = await core.start({ isPackaged });
            if (started && Number.isInteger(started.port)) corePort = started.port;
            const root = activeRoot;
            if (!root) {
              reopening = null;
              return; // nothing was open: a running core is enough
            }
            if (before.length) await reopenAll(root, reopening);
            else {
              await openOn(root);
              attachStream();
            }
            reopening = null;
          },
          report: (payload) => toRenderer('core:supervisor', payload),
          log: (message) => process.stderr.write(`[supervisor] ${message}\n`),
          ...supervision,
        })
      : null;

  // What `openProject` answered for the project the window shows. Null until one is open;
  // kept through a switch until the next project is open.
  let opened = null;

  // The port of the core the open sessions live in. A start that answers another port
  // brought up a new core (the supervisor gave up on the last one), where none of them exists.
  let corePort = null;

  /** `core.start`, dropping the sessions of a core that is gone. While the supervisor brings
   * the core back, nothing is started here: a core started now would be another one, and
   * the sessions the supervisor is about to reopen would be dropped. */
  async function startCore() {
    if (recovering()) return { model: core.model };
    const started = (await core.start({ isPackaged })) || {};
    const port = Number.isInteger(started.port) ? started.port : null;
    if (port !== null && corePort !== null && port !== corePort) {
      const stale = openList();
      if (typeof core.forgetSessions === 'function') core.forgetSessions();
      for (const entry of stale) forgetSession(entry.id);
    }
    if (port !== null) corePort = port;
    return started;
  }

  /** The project's conversations as the core lists them, or null without a list. */
  async function listOf(root) {
    if (typeof core.listConversations !== 'function') return null;
    try {
      const answer = await core.listConversations(root);
      return Array.isArray(answer && answer.conversations) ? answer.conversations : [];
    } catch {
      return null;
    }
  }

  /**
   * Open the conversation a project opens on: its newest that is not archived (the window
   * session already open on it, when one is), else a new one. A core without the list (an
   * older one) continues its latest, as before. Answers `{id, listed}`: the window session
   * and the project's list (null without one), which the caller keeps for the sidebar once
   * the project is the one shown.
   */
  async function openFirst(root) {
    const listed = await listOf(root);
    const chosen = listed === null ? null : listed.length && isId(listed[0].id) ? listed[0].id : 'new';
    if (!chosen) return { id: (await openOn(root)) || core.sessionId, listed };
    // Still open from before (it worked while the window showed another project).
    const mine = chosen !== 'new' ? openList().find((entry) => entry.conversation === chosen && sameRoot(entry.root, root)) : null;
    if (mine) return { id: mine.id, listed };
    try {
      return { id: (await openOn(root, { conversation: chosen })) || core.sessionId, listed };
    } catch (error) {
      const holder = error && error.code === 'already_open' && error.payload && isId(error.payload.id) ? error.payload.id : null;
      if (holder && stillOpen(holder)) return { id: holder, listed };
      // Its journal is in use by another program, went away since the list, cannot be read
      // back, or a window session nobody here holds has it: a new one.
      if (chosen !== 'new' && error && ['busy_elsewhere', 'no_conversation', 'unreadable', 'already_open'].includes(error.code)) {
        return { id: (await openOn(root, { conversation: 'new' })) || core.sessionId, listed };
      }
      throw error;
    }
  }

  /** The window session a project is shown on: `session` when it is open on that project,
   * else the one `openFirst` gives. Answers `{id, listed}`. */
  async function enterProject(root, session) {
    const held = isId(session) ? openList().find((entry) => entry.id === session && sameRoot(entry.root, root)) : null;
    if (held) return { id: held.id, listed: await listOf(root) };
    return openFirst(root);
  }

  /**
   * The window leaves `left` for the project shown now: its sessions that still work, wait on
   * the person, or have an unseen end or error stay open and followed (`elsewhere`); its idle
   * ones close, as the cap closes the idle one shown longest ago, and so does any idle one of
   * another project not shown. Every share of `left` stops, on the local network and over
   * the internet (README: links stop when the project changes).
   */
  async function leaveProject(left) {
    for (const entry of openList()) {
      if (inActive(entry) || statusOf(marks.get(entry.id), recordOf(entry.id)) !== 'idle') continue;
      await closeWindowSession(entry.id);
    }
    if (typeof core.stopProjectShares === 'function') {
      try {
        await core.stopProjectShares(left);
      } catch {
        // No core, or it did not answer in time: the links end with the core.
      }
    }
  }

  /**
   * Show `root` as the window's project, in the core that is running (started if it is
   * not): one core holds the window sessions of every project. `session`, an open session of
   * `root`, is the one shown; else its newest conversation (`openFirst`). Only once that
   * session is open does the window leave the project it showed (`leaveProject`), so a
   * project that fails to open leaves the one before exactly as it was (`error.restored`)
   * and the error is thrown. `hub.project` and `tray.setProject` move to the new name.
   *
   * Before one core served every project, a switch stopped the core and started another.
   * What that reset by itself is done here or holds per project in the core: the left
   * project's shares stop (`leaveProject`); its idle sessions close, and with the last of a
   * project's sessions go its Estella pool, its `.mcp.json` servers and their pool, its
   * terminals and its browser tabs; the gallery's views and the browser follow the session
   * shown; the explorer and the branch chip read the new folder; a stale core's sessions are
   * dropped (`startCore`).
   */
  async function openProject(root, { session = null } = {}) {
    const previous = activeRoot;
    // A restart the supervisor gave up on is not owed any more (a switch waits for one under
    // way, `recovering`): the sessions it listed belong to a core that is gone, and the
    // browser tabs held for them close.
    if (reopening && browser) browser.releaseHeld();
    reopening = null;
    let { model } = await startCore();
    // Opening a session selects it (core.js). Until the window has the answer it still shows
    // the session before, whose cards may be answered meanwhile: every window call stays
    // that session's until the switch is over.
    const shownBefore = core.sessionId;
    const keepShown = () => {
      if (shownBefore && typeof core.select === 'function' && stillOpen(shownBefore)) core.select(shownBefore);
    };
    let entered;
    try {
      entered = await enterProject(root, session);
    } catch (error) {
      keepShown();
      // The core may still finish an open that timed out: the session it makes is closed.
      if (error && error.code === 'timeout') sweepOrphansLater();
      // Nothing of the project shown was left: it is still open, as it was.
      error.restored = Boolean(previous) && Boolean(opened);
      throw error;
    }
    keepShown();
    const sid = entered.id;
    // The served model's own label from the catalog. The core's startup line names the
    // model it started on, which the welcome or the connection screen may have changed
    // since (QA 2026-10-11: the header named the old default after onboarding).
    model = (await servedModelLabel(core)) || model;
    const branch = await currentBranch(root);
    // The sessions of the project left are named as its list said, before the list goes.
    if (previous && !sameRoot(previous, root)) {
      for (const entry of openList()) if (inActive(entry)) knownTitles.set(entry.id, titleOf(entry.id));
    }
    activeRoot = root;
    // The project shown is the most recent, also when it is shown on a session still open.
    touchRecent(root);
    conversations = entered.listed || [];
    lastPushed = '';
    const name = path.basename(root);
    hub.project = name;
    if (tray && tray.setProject) tray.setProject(name);
    marksOf(sid).unread = false;
    knownTitles.delete(sid);
    if (previous && !sameRoot(previous, root)) await leaveProject(previous);
    opened = { project: name, projectRoot: forDisplay(root), model, branch };
    // The list again, now that one of its conversations is open (a new one joins it).
    await refreshConversations();
    // The switch is over: the window's calls act on the session it shows next.
    if (typeof core.select === 'function') core.select(sid);
    attachStream();
    // The sidebar's first state comes with the answer, so the window draws it at once.
    return { ...opened, sessions: snapshot() };
  }

  /**
   * `openProject`, one at a time. No sidebar state goes out while it runs; once it is over
   * the state is pushed again, whatever it holds. `announce`: main opened it by itself (a
   * notification's click), so the window is told the project (`sessions:project`) before
   * that state, and never takes a session of it for one of the project it shows.
   */
  async function switchTo(given, { announce = false, ...options } = {}) {
    const root = realRoot(given);
    switching = root;
    let answer = null;
    try {
      answer = await openProject(root, options);
      return answer;
    } finally {
      switching = null;
      if (answer && announce) toRenderer('sessions:project', answer);
      lastPushed = '';
      pushState();
    }
  }

  /** Whether the supervisor is bringing the core back: a switch waits for it. */
  const recovering = () => Boolean(supervisor && (supervisor.timer || supervisor.inFlight));
  /** Why a switch is refused now, or null: `code: 'recovering'` while the core is being
   * brought back, so the window says that and not that a project is opening. */
  const refusal = () => (recovering() ? { error: 'busy', code: 'recovering' } : switching ? { error: 'busy' } : null);

  /**
   * Show the open window session `sid`, of whichever project: selected at once when it is
   * the shown project's, else its project is opened on it. Answers `{selected}`, `{opened}`
   * (a switch: what `core:open-project` answers), or `{error, code}`.
   */
  async function showSession(sid, { announce = false } = {}) {
    const entry = openEntry(sid);
    if (!entry) return { error: 'not open', code: 'not_open' };
    if (inActive(entry)) return selectSession(sid) ? { selected: sid } : { error: 'not open', code: 'not_open' };
    const refused = refusal();
    if (refused) return { code: 'busy', ...refused };
    try {
      return { opened: await switchTo(entry.root, { session: sid, announce }) };
    } catch (error) {
      return { error: error.message, code: error.code || null, restored: Boolean(error.restored) };
    }
  }

  /** A notification's click: the session shown. One of another project opens it, the window
   * told first (`sessions:project`); the hub reveals the card it named once it is. */
  function showFromOutside(sid) {
    const entry = openEntry(sid);
    if (!entry || inActive(entry)) return selectSession(sid);
    return showSession(sid, { announce: true }).then((answer) => Boolean(answer && (answer.opened || answer.selected)));
  }

  // A reloaded window asks again for the project its core already has open. The core, its
  // sessions and their event streams (which send to this same webContents) are all still
  // live, so the window reattaches to them; restarting the core would kill a running turn
  // (QA 2026-10-11 bug 29). `running` tells the window the selected session's turn is under
  // way; `sessions` is the sidebar's state, every open session and the selected one.
  async function reattach() {
    const model = (await servedModelLabel(core)) || opened.model;
    const branch = await currentBranch(activeRoot);
    const selected = core.sessionId;
    const running = openList().length ? isWorking(recordOf(selected)) : anyWorking();
    return { ...opened, model, branch, running, sessions: snapshot() };
  }

  ipcMain.handle('core:open', async () => {
    if (opened && activeRoot) return reattach();
    if (projectRoot) return switchTo(projectRoot);
    await startCore();
    let projects = [];
    try {
      ({ projects = [] } = await core.listProjects());
    } catch {
      projects = [];
    }
    const candidate = projects.find((entry) => !entry.missing);
    if (!candidate) return { needsProject: true, projects: withDisplay(projects) };
    try {
      return await switchTo(candidate.path);
    } catch (error) {
      // The picker, saying why, instead of a broken window (QA 2026-10-11).
      return {
        needsProject: true,
        projects: withDisplay(projects),
        error: error.message,
        code: error.code || null,
        failed: candidate.path,
      };
    }
  });

  // The project picker (design 1f): the recent list, a native folder dialog, opening a
  // project (first launch or a switch) and dropping one that no longer exists.
  ipcMain.handle('core:list-projects', async () => {
    await startCore();
    try {
      const { projects = [] } = await core.listProjects();
      return { projects: withDisplay(projects) };
    } catch (error) {
      return { projects: [], error: error.message };
    }
  });

  ipcMain.handle('core:pick-folder', async () => {
    const result = await dialog.showOpenDialog(window, {
      title: 'Abrir carpeta',
      properties: ['openDirectory', 'createDirectory'],
    });
    if (!result || result.canceled || !result.filePaths || !result.filePaths[0]) {
      return { canceled: true };
    }
    return { path: result.filePaths[0] };
  });

  ipcMain.handle('core:open-project', async (_event, projectPath) => {
    if (typeof projectPath !== 'string' || !projectPath.trim()) {
      return { error: 'path must be a string' };
    }
    // Refused, not queued, while a project is opening or the core is being brought back:
    // the design never "switches later", and the window disables the control for the same
    // reason (this is the backstop). Sessions at work do not hold a switch: they go on in
    // the same core.
    const refused = refusal();
    if (refused) return refused;
    try {
      return await switchTo(projectPath);
    } catch (error) {
      // `restored`: the project open before is open again; false: no project is open.
      return { error: error.message, code: error.code || null, restored: Boolean(error.restored) };
    }
  });

  ipcMain.handle('core:forget-project', async (_event, projectPath) => {
    if (typeof projectPath !== 'string' || !projectPath.trim()) {
      return { error: 'path must be a string' };
    }
    const answer = await core.forgetProject(projectPath);
    return answer && Array.isArray(answer.projects) ? { ...answer, projects: withDisplay(answer.projects) } : answer;
  });

  // -- the sidebar's sessions (design «Sesiones», 2026-12-02) ------------------------------
  // The window names a conversation by its root id and a window session by its id; both are
  // checked for shape here, the core checks what they mean. Answers are data or `{error,
  // code}`, never a throw.

  /** The project's conversations, the archived ones with `{archived: true}`. */
  ipcMain.handle('sessions:list', async (_event, options) => {
    if (!activeRoot || typeof core.listConversations !== 'function') return { conversations: [] };
    const archived = Boolean(options && typeof options === 'object' && options.archived === true);
    try {
      const answer = await core.listConversations(activeRoot, { archived });
      const list = Array.isArray(answer && answer.conversations) ? answer.conversations : [];
      if (!archived) {
        conversations = list;
        pushState();
      }
      return { conversations: list };
    } catch (error) {
      return { conversations: [], error: error.message, code: error.code || null };
    }
  });

  // One at a time: a double press of «Nueva» opens one session, not two, and a second click
  // on the same conversation gets the first one's answer. Another one waits its turn, so the
  // last one asked for is the one selected.
  const opening = new Map();
  let lastOpen = Promise.resolve();
  const once = (target, fn) => {
    if (opening.has(target)) return opening.get(target);
    const run = lastOpen.then(fn).finally(() => opening.delete(target));
    opening.set(target, run);
    lastOpen = run.catch(() => {});
    return run;
  };

  /** «+ Nueva» (and Ctrl+N): a new conversation in this project, selected. */
  ipcMain.handle('sessions:new', async () => once('new', () => openWindowSession('new')));

  /** A conversation of the list: its open session is selected, else one is opened on it. */
  ipcMain.handle('sessions:open', async (_event, conversationId) => {
    if (!isId(conversationId)) return { error: 'bad conversation', code: 'bad_request' };
    const open = sessionsOpen().find((entry) => entry.conversation === conversationId && inActive(entry));
    if (open) {
      selectSession(open.id);
      return { id: open.id };
    }
    return once(conversationId, () => openWindowSession(conversationId));
  });

  /** Show another open session of the project shown: every window call acts on it from now
   * on. One of another project is `sessions:show`'s. */
  ipcMain.handle('sessions:select', async (_event, sid) => {
    if (!isId(sid) || !selectSession(sid)) return { error: 'not open', code: 'not_open' };
    return { selected: sid };
  });

  /** A row of «Otros proyectos» (or of this project): that session shown, its project
   * opened first when it is another. `{selected}`, `{opened}` or `{error, code}`. */
  ipcMain.handle('sessions:show', async (_event, sid) => {
    if (!isId(sid)) return { error: 'bad session', code: 'bad_request' };
    return showSession(sid);
  });

  /** The questions an open session still waits on (approvals, permissions, budget pauses),
   * as the core sent them, oldest first. The window asks when it draws a session from
   * history, which holds only answered ones: one of another project, or one whose view it
   * dropped, would otherwise show no card to answer. `{asks: [event]}`. */
  ipcMain.handle('sessions:asks', async (_event, sid) => {
    const own = isId(sid) ? marks.get(sid) : null;
    return { asks: own ? [...own.asks.values()] : [] };
  });

  /** The person's title for a conversation; '' gives it back its first message. */
  ipcMain.handle('sessions:rename', async (_event, conversationId, title) => {
    const clean = cleanTitle(title);
    if (!isId(conversationId) || clean === null) return { error: 'bad request', code: 'bad_request' };
    if (!activeRoot || typeof core.updateConversation !== 'function') return { error: 'no project', code: 'no_project' };
    try {
      const answer = await core.updateConversation(activeRoot, conversationId, { title: clean });
      await refreshConversations();
      return { conversation: answer };
    } catch (error) {
      return { error: error.message, code: error.code || null };
    }
  });

  /**
   * «Archivar» or «Restaurar». A conversation open here is closed; one that works is stopped
   * first (the window asked the person before). The selected one hands the window to
   * another open session, else to the project's newest, else a new one.
   */
  ipcMain.handle('sessions:archive', async (_event, conversationId, archived) => {
    if (!isId(conversationId) || typeof archived !== 'boolean') return { error: 'bad request', code: 'bad_request' };
    return takeOut(conversationId, archived, (root) => core.updateConversation(root, conversationId, { archived }));
  });

  // «Eliminar»: taken out like an archived one. The core erases it for good a moment later;
  // until then `sessions:undelete` («Deshacer») brings it back as it was.
  ipcMain.handle('sessions:delete', async (_event, conversationId) => {
    if (!isId(conversationId)) return { error: 'bad request', code: 'bad_request' };
    return takeOut(conversationId, true, (root) => core.deleteConversation(root, conversationId));
  });

  ipcMain.handle('sessions:undelete', async (_event, conversationId) => {
    if (!isId(conversationId)) return { error: 'bad request', code: 'bad_request' };
    return takeOut(conversationId, false, (root) => core.updateConversation(root, conversationId, { deleted: false }));
  });

  /** Take a conversation out of the list (or, with `out` false, bring one back): `mark`
   * tells the core. One the window has open is closed, and another takes its place. */
  async function takeOut(conversationId, out, mark) {
    if (!activeRoot || typeof core.updateConversation !== 'function') return { error: 'no project', code: 'no_project' };
    const root = activeRoot;
    const open = out ? sessionsOpen().find((entry) => entry.conversation === conversationId && inActive(entry)) : null;
    const wasSelected = Boolean(open) && open.id === core.sessionId;
    // The core refuses to archive a running conversation, so one that works is stopped and
    // closed first (closing cancels its turn at once). One at rest is closed only once the
    // core has archived it: a refusal then leaves it open as it was.
    const working = Boolean(open) && isWorking(recordOf(open.id));
    const close = async () => {
      try {
        await core.closeSession(open.id);
      } catch (error) {
        // The core may still have it: swept later.
        sweepOrphansLater();
        throw error;
      } finally {
        // core.js lets the session go even when the core answers with an error.
        forgetSession(open.id);
      }
    };
    let answer = null;
    try {
      if (working) {
        try {
          await core.interrupt(open.id);
        } catch {
          // Closing the session cancels its turn as well.
        }
        await close();
      }
      answer = await whenAtRest(() => mark(root));
    } catch (error) {
      if (root === activeRoot) {
        // The session closed for nothing comes back if the window showed it; the window is
        // never left without one.
        if (working && wasSelected) await openWindowSession(conversationId);
        if (!core.sessionId) await selectAnother(conversationId);
        await refreshConversations();
      }
      return { error: error.message, code: error.code || null };
    }
    if (open && !working) {
      try {
        await close();
      } catch {
        // Archived all the same; the core is failing and its supervisor takes it from here.
      }
    }
    if (root !== activeRoot) return { conversation: answer };
    await refreshConversations();
    if (wasSelected || !core.sessionId) {
      const handed = await selectAnother(conversationId);
      if (handed.error) {
        pushState();
        // Archived, but no session could take the window: said as such, not as a refusal.
        return { conversation: answer, selected: null, error: handed.error, code: handed.code };
      }
    }
    pushState();
    return { conversation: answer, selected: core.sessionId || null };
  }

  /** The core refuses to take out a conversation whose turn is still winding down (409
   * `running`): asked again for a few seconds. */
  async function whenAtRest(ask) {
    for (let attempt = 0; ; attempt += 1) {
      try {
        return await ask();
      } catch (error) {
        if (error && error.code === 'running' && attempt < 10) {
          await new Promise((resolve) => setTimeout(resolve, 300));
          continue;
        }
        throw error;
      }
    }
  }

  /** The window's session after one left it: the open one selected most recently, else the
   * project's newest conversation, else a new one. Answers `{id}` or `{error, code}`. */
  async function selectAnother(conversationId) {
    const next = openList()
      .filter(inActive)
      .sort((a, b) => (selectedAt.get(b.id) || 0) - (selectedAt.get(a.id) || 0))[0];
    if (next && selectSession(next.id)) return { id: next.id };
    const newest = conversations.find((entry) => !entry.archived && entry.id !== conversationId);
    if (newest) {
      const opened = await openWindowSession(newest.id);
      if (!opened.error) return opened;
    }
    return openWindowSession('new');
  }

  // `attachments` (design 1n) only when the message has any; without them both calls are
  // unchanged. A file the core refuses at send time (it changed since it was attached) comes
  // back as `{refused}`, never a throw.
  ipcMain.handle('core:send', async (_event, text, attachments, skills, thinking) => {
    const specs = attachIpc.attachmentsOf(attachments);
    const chosen = skillsOf(skills);
    const level = thinkingOf(thinking);
    if (!specs && !chosen && !level) {
      await requestingTurn(() => core.send(text));
      return { ok: true };
    }
    try {
      // Each argument is added only when it is set, so an attachments-only send is the call
      // it always was.
      await requestingTurn(() =>
        level
          ? core.send(text, specs, chosen, level)
          : chosen
            ? core.send(text, specs, chosen)
            : core.send(text, specs),
      );
    } catch (error) {
      const refused = attachIpc.refusalOf(error);
      if (refused) return { ok: false, refused };
      throw error;
    }
    return { ok: true };
  });

  ipcMain.handle('core:steer', async (_event, text, attachments, thinking) => {
    const specs = attachIpc.attachmentsOf(attachments);
    const level = thinkingOf(thinking);
    if (!specs && !level) return requestingTurn(() => core.steer(text));
    try {
      return await requestingTurn(() => (level ? core.steer(text, specs, level) : core.steer(text, specs)));
    } catch (error) {
      const refused = attachIpc.refusalOf(error);
      if (refused) return { queued: false, refused };
      throw error;
    }
  });

  ipcMain.handle('core:interrupt', async () => {
    await core.interrupt();
    return { ok: true };
  });

  ipcMain.handle('core:approve', async (_event, { id, allowed, scope }) =>
    core.approve(id, Boolean(allowed), scope === 'session' ? 'session' : ''),
  );

  ipcMain.handle('core:auto', async (_event, on) => core.setMode('auto', on === true));
  ipcMain.handle('core:plan', async (_event, on) => core.setMode('plan', on === true));
  ipcMain.handle('core:tests', async (_event, on) => core.setMode('tests', on === true));

  ipcMain.handle('core:rewind-dry-run', async (_event, pointId) => core.rewindDryRun(pointId));

  ipcMain.handle('core:rewind', async (_event, { pointId, keepConflicts, force }) =>
    core.rewind(pointId, { keepConflicts: Boolean(keepConflicts), force: Boolean(force) }),
  );

  ipcMain.handle('core:redo', async (_event, redoId) => core.redo(redoId));

  // History on open: the project's thread, a page at a time. The renderer never builds a
  // URL; only the cursor and the page size cross.
  ipcMain.handle('core:history', async (_event, options) => {
    const { before = null, limit = 60 } = options && typeof options === 'object' ? options : {};
    return core.history({
      // Only a cursor the core itself handed out: `<session id>:<seq>`.
      before: typeof before === 'string' && /^[A-Za-z0-9_-]{1,64}:\d{1,12}$/.test(before) ? before : null,
      limit: Number.isInteger(limit) ? limit : 60,
    });
  });

  // The rest of a tool row's detail, on demand. The renderer never builds a URL; only a ref
  // the core handed out crosses: two plain ids, `<session>/<artifact>`.
  ipcMain.handle('core:tool-detail', async (_event, ref) => {
    if (typeof ref !== 'string' || !/^[A-Za-z0-9_-]{1,64}\/[A-Za-z0-9_-]{1,64}$/.test(ref)) {
      return { error: 'not an artifact reference' };
    }
    return core.toolDetail(ref);
  });

  ipcMain.handle('core:models', async () => core.models());

  // The model picker. The core refuses while a turn runs and cancels a pending resume
  // itself (`resume_cancelled`, reason "model"). A switch may stop one local model server
  // and start another, so the updater treats it as work and no restart lands mid-switch.
  ipcMain.handle('core:switch-model', async (_event, modelId) => {
    if (typeof modelId !== 'string' || !modelId.trim() || modelId.length > 200) {
      return { error: 'model_id must be a model id' };
    }
    notifyActivity({ type: 'turn-requested' });
    try {
      return await core.switchModel(modelId);
    } catch (error) {
      // A refusal is an answer the window shows (the core's own body), never a throw.
      const body = error && error.payload && typeof error.payload === 'object' ? error.payload : {};
      return { ...body, error: body.error || (error && error.message) || 'failed', status: error && error.status };
    } finally {
      notifyActivity({ type: 'turn-ended' });
    }
  });

  // The tray's usage (design 2b).
  ipcMain.handle('core:usage', async () => core.usage());

  // The composer's commands (src/renderer/commands.js). A refusal is an answer, not a throw.
  const answered = async (ask) => {
    if (!core.sessionId) return { error: 'no session' };
    try {
      return await ask();
    } catch (error) {
      return { error: error.message, status: error.status || null };
    }
  };
  ipcMain.handle('commands:compact', () => answered(() => core.compact()));
  ipcMain.handle('commands:context', () => answered(() => core.contextParts()));
  ipcMain.handle('commands:changes', () => answered(() => core.workingChanges()));
  ipcMain.handle('commands:aside', (_event, id, question) => {
    if (typeof id !== 'string' || typeof question !== 'string') return { error: 'invalid' };
    return answered(() => core.aside(id, question));
  });
  // The roles (src/renderer/roles.js). The places need no session: they are configuration.
  const configured = async (ask) => {
    try {
      return await ask();
    } catch (error) {
      return { error: (error.payload && error.payload.error) || error.message, status: error.status || null };
    }
  };
  ipcMain.handle('roles:get', () => configured(() => core.roles()));
  ipcMain.handle('roles:assign', (_event, place, model) => {
    if (typeof place !== 'string' || typeof model !== 'string') return { error: 'invalid' };
    return configured(() => core.assignRole(place, model));
  });
  ipcMain.handle('roles:media', (_event, kind) => {
    if (typeof kind !== 'string') return { error: 'invalid' };
    return configured(() => core.mediaModels(kind));
  });
  ipcMain.handle('roles:voice', () => configured(() => core.roleVoice()));
  ipcMain.handle('roles:choose-voice', (_event, voice, speed) => {
    if (typeof voice !== 'string' || typeof speed !== 'number') return { error: 'voice and speed required' };
    return configured(() => core.chooseVoice(voice, speed));
  });
  ipcMain.handle('roles:talk', (_event, on) => configured(() => core.letTalk(on === true)));
  ipcMain.handle('voice:answer', (_event, sessionId, id, body) => {
    if (typeof sessionId !== 'string' || typeof id !== 'string' || !body || typeof body !== 'object') return { error: 'invalid' };
    return answered(() => core.answerVoice(sessionId, id, body));
  });
  ipcMain.handle('roles:sample', (_event, voice, speed) => {
    if (typeof voice !== 'string' || typeof speed !== 'number') return { error: 'voice and speed required' };
    return configured(() => core.sampleVoice(voice, speed));
  });
  ipcMain.handle('roles:audit', () => answered(() => core.auditChanges()));
  ipcMain.handle('roles:commit', (_event, message) => {
    if (typeof message !== 'string') return { error: 'invalid' };
    return answered(() => core.commitApproved(message));
  });
  ipcMain.handle('roles:made', (_event, callId, act) => {
    if (typeof callId !== 'string' || (act !== 'stop' && act !== 'again')) return { error: 'invalid' };
    return answered(() => core.made(callId, act));
  });
  ipcMain.handle('roles:warm', () => (core.sessionId ? answered(() => core.warm()) : { ok: false }));
  ipcMain.handle('roles:next', (_event, options) => {
    const { returns, mode } = options || {};
    return answered(async () => {
      if (Number.isInteger(returns)) await core.setGoal(returns);
      if (typeof mode === 'string') await core.setTurnMode(mode);
      return { ok: true };
    });
  });
  // `/export`: the page gives the text; where it goes is chosen in this dialog.
  ipcMain.handle('commands:export', async (_event, name, text) => {
    if (typeof name !== 'string' || typeof text !== 'string') return { error: 'invalid' };
    const safe = name.replace(/[\\/:*?"<>|\u0000-\u001f]+/g, ' ').trim().slice(0, 80) || 'conversacion';
    const picked = await dialog.showSaveDialog(window, {
      defaultPath: `${safe}.md`,
      filters: [{ name: 'Markdown', extensions: ['md'] }],
    });
    if (picked.canceled || !picked.filePath) return { canceled: true };
    try {
      await fs.promises.writeFile(picked.filePath, text, 'utf8');
    } catch (error) {
      return { error: error.message };
    }
    return { name: path.basename(picked.filePath) };
  });
  ipcMain.handle('core:resume', async () => resumeTurn());

  // Components, programs, saved decisions, search levels and permission answers.
  require('./components-ipc').register({ core });
  // Attachments (design 1n): the native file dialog and what a dropped or pasted file is.
  attachIpc.register({ core, window });
  // The welcome and the connection screen (design 1d-1e, «Conectar otro servicio…»).
  require('./connect-ipc').register({ core, window, isPackaged, notifyActivity });

  // The frame is drawn in the page, so its three controls come back over IPC. Close hides:
  // the core holds a model, and dropping it on a window close would cost a minute to undo.
  ipcMain.handle('window:close', () => (trayHost ? trayHost.closeWindow(window) : window.hide()));
  ipcMain.handle('window:minimize', () => window.minimize());
  ipcMain.handle('window:maximize', () =>
    window.isMaximized() ? window.unmaximize() : window.maximize(),
  );
  // What the drawn controls need: which side and style (the platform), and whether the
  // maximise button means «restore» right now. Changes arrive on `window:maximized`
  // (`followMaximized` below).
  ipcMain.handle('window:state', () => ({ platform: process.platform, maximized: window.isMaximized() }));

  // For anything else that must tell the person something outside the window. The
  // updater's "Actualización lista" goes through `notifier.notify({...})` like every notice.
  // The open project's real path, for the file explorer (explorer-ipc.js, registered by
  // index.js).
  const activeProjectRoot = () => activeRoot;
  return { notifier, hub, supervisor, activeProjectRoot };
}

/**
 * Send `window:maximized` (a boolean) whenever the window's maximised state may have
 * changed, so the drawn maximise button shows «restore» exactly when it should.
 *
 * The button is not the only way to change it. A double-click on the drawn title bar is
 * handled below the page on every platform: the `-webkit-app-region: drag` area hit-tests
 * as HTCAPTION (Electron v44.4.3 `WebContentsView::NonClientHitTest`), and on Linux
 * Chromium's `WindowEventFilterLinux::OnClickedCaption` toggles maximise there and marks
 * the event handled (main, read 2026-09-29), as Windows and macOS do natively. The
 * compositor, a keyboard shortcut and leaving full screen change it too. A button that
 * tracks only its own clicks goes stale; electron/electron#20070 (2019-09) reports exactly
 * that.
 */
function followMaximized(window) {
  const report = () => {
    if (!window.isDestroyed()) window.webContents.send('window:maximized', window.isMaximized());
  };
  for (const event of ['maximize', 'unmaximize', 'enter-full-screen', 'leave-full-screen']) {
    window.on(event, report);
  }
}

module.exports = { register, followMaximized, createMarks, markEvent, statusOf, MAX_OPEN_SESSIONS };
