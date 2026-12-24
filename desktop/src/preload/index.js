'use strict';

/**
 * The context bridge. This is everything the page can call.
 *
 * Listeners are wrapped instead of passed through, so the renderer gets the event payload
 * and never the Electron `IpcRendererEvent`. That event carries a `sender`, which would
 * give page script a way back into the main process.
 */

const { contextBridge, ipcRenderer, webUtils } = require('electron');

/** Diseño's state as main passed it on this window's command line
 * (`--cogito-appearance=<json>`, src/main/appearance.js `pageArgument`): only the four
 * fields the page draws with, each of its own type, or `{}`. renderer/theme.js checks the
 * values again before any reaches CSS. */
function initialAppearance() {
  const prefix = '--cogito-appearance=';
  const argument = (process.argv || []).find((arg) => typeof arg === 'string' && arg.startsWith(prefix));
  if (!argument) return {};
  try {
    const value = JSON.parse(argument.slice(prefix.length));
    const out = {};
    for (const key of ['effective', 'font', 'mono']) {
      if (typeof value[key] === 'string') out[key] = value[key];
    }
    if (typeof value.glass === 'boolean') out.glass = value.glass;
    return out;
  } catch {
    return {};
  }
}

contextBridge.exposeInMainWorld('cogito', {
  // `{project, projectRoot, model, branch}`, or `{needsProject: true, projects}` when
  // nothing usable was last opened (design 1f). See the comment in src/main/ipc.js.
  open: () => ipcRenderer.invoke('core:open'),
  // `attachments` (design 1n), `[{path} | {text}]`, and `skills` (the composer's picker),
  // `["name", …]`, each passed as null when the message has none. `thinking` (the composer's
  // thinking control) is "off", "normal", "long" or "free", or null where it is hidden.
  send: (text, attachments, skills, thinking) =>
    ipcRenderer.invoke(
      'core:send',
      text,
      attachments && attachments.length ? attachments : null,
      skills && skills.length ? skills : null,
      thinking || null,
    ),
  // `thinking` goes only with a steer that falls back to a new turn (the turn ended first).
  steer: (text, attachments, thinking) =>
    thinking
      ? ipcRenderer.invoke('core:steer', text, attachments && attachments.length ? attachments : null, thinking)
      : attachments && attachments.length
        ? ipcRenderer.invoke('core:steer', text, attachments)
        : ipcRenderer.invoke('core:steer', text),
  interrupt: () => ipcRenderer.invoke('core:interrupt'),
  approve: (id, allowed, scope) => ipcRenderer.invoke('core:approve', { id, allowed, scope }),
  // The composer's automatic mode (`POST /sessions/{id}/auto`): `{ok: true}` once the core
  // took it, `{ok: false}` otherwise.
  setAuto: (on) => ipcRenderer.invoke('core:auto', on === true),
  // The composer's plan mode (`POST /sessions/{id}/plan`), answered the same way.
  setPlan: (on) => ipcRenderer.invoke('core:plan', on === true),
  // The project's tests at the end of a turn (`POST /sessions/{id}/tests`), the same way.
  setTests: (on) => ipcRenderer.invoke('core:tests', on === true),
  rewindDryRun: (pointId) => ipcRenderer.invoke('core:rewind-dry-run', pointId),
  rewind: (pointId, { keepConflicts = false, force = false } = {}) =>
    ipcRenderer.invoke('core:rewind', { pointId, keepConflicts, force }),
  redo: (redoId) => ipcRenderer.invoke('core:redo', redoId),
  history: ({ before = null, limit = 60 } = {}) => ipcRenderer.invoke('core:history', { before, limit }),
  // The rest of a tool row's detail: its `detail.ref`, never a path or a URL.
  toolDetail: (ref) => ipcRenderer.invoke('core:tool-detail', ref),
  models: () => ipcRenderer.invoke('core:models'),
  // The model picker: `{changed, model}`, or `{error, ...}` for a switch that did not happen.
  switchModel: (modelId) => ipcRenderer.invoke('core:switch-model', modelId),
  usage: () => ipcRenderer.invoke('core:usage'),
  // The composer's `/` commands that need the core or a file (src/renderer/commands.js).
  commands: {
    compact: () => ipcRenderer.invoke('commands:compact'),
    context: () => ipcRenderer.invoke('commands:context'),
    changes: () => ipcRenderer.invoke('commands:changes'),
    aside: (id, question) => ipcRenderer.invoke('commands:aside', id, question),
    export: (name, text) => ipcRenderer.invoke('commands:export', name, text),
  },
  // The roles (src/renderer/roles.js): which model takes each place, `/audit`, the commit of
  // what the Verifier approved, and how the next turn goes.
  roles: {
    get: () => ipcRenderer.invoke('roles:get'),
    assign: (place, model) => ipcRenderer.invoke('roles:assign', place, model),
    media: (kind) => ipcRenderer.invoke('roles:media', kind),
    voice: () => ipcRenderer.invoke('roles:voice'),
    chooseVoice: (voice, speed) => ipcRenderer.invoke('roles:choose-voice', voice, speed),
    sample: (voice, speed) => ipcRenderer.invoke('roles:sample', voice, speed),
    // Whether the model may talk to the person and hear them; `answer` is what the window's
    // speakers or microphone gave (voice-io.js).
    talk: (on) => ipcRenderer.invoke('roles:talk', on),
    answer: (sessionId, id, body) => ipcRenderer.invoke('voice:answer', sessionId, id, body),
    audit: () => ipcRenderer.invoke('roles:audit'),
    commit: (message) => ipcRenderer.invoke('roles:commit', message),
    next: (options) => ipcRenderer.invoke('roles:next', options),
    warm: () => ipcRenderer.invoke('roles:warm'),
    // «Detener» and «Regenerar» on what `generate` made: act is 'stop' or 'again'.
    made: (callId, act) => ipcRenderer.invoke('roles:made', callId, act),
  },
  resume: () => ipcRenderer.invoke('core:resume'),
  // The project's sessions (design «Sesiones», src/main/ipc.js): its conversations, named by
  // their root id, and the window sessions open on them, named by their id. `onState` hears
  // `{project, selected, sessions: [{id, conversation, title, status}], conversations,
  // elsewhere, remapped?}` whenever it changes; `status` is working, ask, unread, error or
  // idle; `elsewhere` lists the open sessions of other projects that are not idle. Every
  // other call acts on the selected session. `show(sessionId)` shows any open session,
  // opening its project when it is another (`{opened}`, as `projects.open` answers);
  // `onProject` hears a project main opened itself (a notification's click). `asks(sessionId)`
  // gives the questions a session still waits on, as the core sent them (`{asks}`).
  sessions: {
    list: (options) => ipcRenderer.invoke('sessions:list', { archived: Boolean(options && options.archived) }),
    new: () => ipcRenderer.invoke('sessions:new'),
    open: (conversationId) => ipcRenderer.invoke('sessions:open', conversationId),
    select: (sessionId) => ipcRenderer.invoke('sessions:select', sessionId),
    show: (sessionId) => ipcRenderer.invoke('sessions:show', sessionId),
    asks: (sessionId) => ipcRenderer.invoke('sessions:asks', sessionId),
    rename: (conversationId, title) => ipcRenderer.invoke('sessions:rename', conversationId, title),
    archive: (conversationId, archived) => ipcRenderer.invoke('sessions:archive', conversationId, archived !== false),
    delete: (conversationId) => ipcRenderer.invoke('sessions:delete', conversationId),
    undelete: (conversationId) => ipcRenderer.invoke('sessions:undelete', conversationId),
    onState: (handler) => ipcRenderer.on('sessions:state', (_event, state) => handler(state)),
    onProject: (handler) => ipcRenderer.on('sessions:project', (_event, opened) => handler(opened)),
  },
  // The project picker (design 1f). See the comment on `openProject` in src/main/ipc.js.
  projects: {
    list: () => ipcRenderer.invoke('core:list-projects'),
    pickFolder: () => ipcRenderer.invoke('core:pick-folder'),
    open: (path) => ipcRenderer.invoke('core:open-project', path),
    forget: (path) => ipcRenderer.invoke('core:forget-project', path),
  },
  // The welcome and the connection screen (design 1d-1e), see src/main/connect-ipc.js. A
  // Cogito Motoris folder and config are picked in the main process's own dialogs. A link
  // is named, never given as a URL.
  welcome: {
    get: () => ipcRenderer.invoke('welcome:get'),
    set: (values) => ipcRenderer.invoke('welcome:set', values),
  },
  connect: {
    providers: () => ipcRenderer.invoke('connect:providers'),
    apiModels: (values) => ipcRenderer.invoke('connect:api-models', values),
    pickMotorisFolder: () => ipcRenderer.invoke('connect:pick-motoris-folder'),
    pickMotorisConfig: () => ipcRenderer.invoke('connect:pick-motoris-config'),
    motorisInstall: () => ipcRenderer.invoke('connect:motoris-install'),
    motorisRunning: (values) => ipcRenderer.invoke('connect:motoris-running', values),
    save: (values) => ipcRenderer.invoke('connect:save', values),
    activate: (modelId) => ipcRenderer.invoke('connect:activate', modelId),
    openLink: (which) => ipcRenderer.invoke('connect:open-link', which),
  },
  // The services connected with a key (src/renderer/keys.js).
  services: {
    list: () => ipcRenderer.invoke('services:list'),
    local: () => ipcRenderer.invoke('services:local'),
    addLocal: (url, model) => ipcRenderer.invoke('services:add-local', url, model),
    detect: (key) => ipcRenderer.invoke('services:detect', key),
    connect: (key, service) => ipcRenderer.invoke('services:connect', key, service),
    models: (id) => ipcRenderer.invoke('services:models', id),
    add: (id, model) => ipcRenderer.invoke('services:add', id, model),
    remove: (entryId) => ipcRenderer.invoke('services:remove', entryId),
    disconnect: (id) => ipcRenderer.invoke('services:disconnect', id),
  },
  // Attachments (design 1n), see src/main/attach-ipc.js. The page never reads a file: it
  // names one and the core says what it is. `pathOf` is where a dropped or pasted `File` is
  // on disk ('' when it is not a file on disk). Electron removed `File.path` in 32.
  attach: {
    pick: () => ipcRenderer.invoke('attach:pick'),
    inspect: (spec) => ipcRenderer.invoke('attach:inspect', spec),
    pathOf: (file) => {
      try {
        return webUtils.getPathForFile(file) || '';
      } catch {
        return '';
      }
    },
  },
  // The file explorer and viewer (design 1a, 1p), see src/main/explorer-ipc.js. Paths are
  // relative to the open project; the main process resolves and checks every one.
  explorer: {
    list: (rel) => ipcRenderer.invoke('explorer:list', rel),
    marks: () => ipcRenderer.invoke('explorer:marks'),
    read: (rel) => ipcRenderer.invoke('explorer:read', rel),
    revealValues: (rel) => ipcRenderer.invoke('explorer:reveal-values', rel),
    newFile: (dir, name) => ipcRenderer.invoke('explorer:new-file', dir, name),
    newFolder: (dir, name) => ipcRenderer.invoke('explorer:new-folder', dir, name),
    rename: (rel, name) => ipcRenderer.invoke('explorer:rename', rel, name),
    duplicate: (rel) => ipcRenderer.invoke('explorer:duplicate', rel),
    move: (rel, dir) => ipcRenderer.invoke('explorer:move', rel, dir),
    copyInto: (dir, sources) => ipcRenderer.invoke('explorer:copy-into', dir, sources),
    remove: (rel) => ipcRenderer.invoke('explorer:delete', rel),
    undo: (id) => ipcRenderer.invoke('explorer:undo', id),
    reveal: (rel) => ipcRenderer.invoke('explorer:reveal', rel),
    openSystem: (rel) => ipcRenderer.invoke('explorer:open-system', rel),
    copyPath: (rel, relative) => ipcRenderer.invoke('explorer:copy-path', rel, relative),
    absolute: (rel) => ipcRenderer.invoke('explorer:absolute', rel),
    filesUnder: (rel) => ipcRenderer.invoke('explorer:files-under', rel),
    watch: () => ipcRenderer.invoke('explorer:watch'),
    onChanged: (handler) => ipcRenderer.on('explorer:changed', () => handler()),
    onTrashFailed: (handler) => ipcRenderer.on('explorer:trash-failed', (_event, info) => handler(info)),
  },
  // Terminal tabs beside «Hilo» (src/main/terminal-ipc.js): the core's shells, named by tab
  // id. What a shell prints arrives on `onEvent` (`terminal_data` and the rest).
  terminal: {
    list: () => ipcRenderer.invoke('terminal:list'),
    open: (options) => ipcRenderer.invoke('terminal:open', options || {}),
    get: (id) => ipcRenderer.invoke('terminal:get', id),
    input: (id, data) => ipcRenderer.invoke('terminal:input', id, data),
    resize: (id, cols, rows) => ipcRenderer.invoke('terminal:resize', id, cols, rows),
    close: (id) => ipcRenderer.invoke('terminal:close', id),
    // A link in a terminal's output: the system browser, http(s) only (main checks).
    openLink: (url) => ipcRenderer.invoke('terminal:open-link', url),
  },
  // Browser tabs beside «Hilo» (src/main/browser/): main owns each tab's page and draws it
  // over the rect `bounds` names; null hides every page. Each tab is a window session's; every
  // call acts on the shown session's. `onTabs` hears one session's whole list, `{session,
  // tabs: [{id, title, url, loading, canBack, canForward, favicon?, failed?}]}`, whenever it
  // changes.
  browser: {
    list: () => ipcRenderer.invoke('browser:list'),
    bounds: (id, rect) => ipcRenderer.invoke('browser:bounds', id || null, rect || null),
    // The address bar's text, as typed: main makes it an address or answers `{error}`.
    navigate: (id, text) => ipcRenderer.invoke('browser:navigate', id, text),
    back: (id) => ipcRenderer.invoke('browser:back', id),
    forward: (id) => ipcRenderer.invoke('browser:forward', id),
    reload: (id) => ipcRenderer.invoke('browser:reload', id),
    stop: (id) => ipcRenderer.invoke('browser:stop', id),
    close: (id) => ipcRenderer.invoke('browser:close', id),
    open: (url) => (url ? ipcRenderer.invoke('browser:new', url) : ipcRenderer.invoke('browser:new')),
    onTabs: (handler) => ipcRenderer.on('browser:tabs', (_event, payload) => handler(payload)),
    // An app shortcut pressed while a page had the keyboard, `{key, code, ctrl, meta, shift,
    // alt}`: main kept it from the page and focused the window.
    onShortcut: (handler) => ipcRenderer.on('browser:shortcut', (_event, shortcut) => handler(shortcut)),
  },
  // Artefactos (src/main/gallery/): the project's pages. Main owns each page's view and
  // draws it over the rect `bounds` names (null hides it); the core's routes are reached
  // there, with the token the page never sees. `onLink` hears `{id, url}`, an address a
  // page tried to open, which only `openLink` may open; `onState` hears `{id, state}`.
  gallery: {
    list: () => ipcRenderer.invoke('gallery:list'),
    page: (id) => ipcRenderer.invoke('gallery:page', id),
    show: (id, version) => ipcRenderer.invoke('gallery:show', id, version === undefined || version === null ? 'latest' : version),
    hide: () => ipcRenderer.invoke('gallery:hide'),
    bounds: (id, rect) => ipcRenderer.invoke('gallery:bounds', id || null, rect || null),
    reload: (id) => ipcRenderer.invoke('gallery:reload', id),
    close: (id) => ipcRenderer.invoke('gallery:close', id),
    remove: (id) => ipcRenderer.invoke('gallery:delete', id),
    // `opts` absent shares on the local network; `{scope: 'internet', version, hours,
    // scripts}` shares that version over the internet (hours 1 or 24), its scripts running
    // for visitors only with `scripts: true`. `scope` of unshare likewise. `shareUpdate`'s
    // `{acknowledged: true}` says the person saw that version's warnings. Both take
    // `snapshot`, the digest of the check the person saw (main checks it is 64 hex).
    share: (id, opts) =>
      opts === undefined || opts === null ? ipcRenderer.invoke('gallery:share', id) : ipcRenderer.invoke('gallery:share', id, opts),
    unshare: (id, scope) =>
      scope === undefined || scope === null ? ipcRenderer.invoke('gallery:unshare', id) : ipcRenderer.invoke('gallery:unshare', id, scope),
    shareCheck: (id) => ipcRenderer.invoke('gallery:share-check', id),
    shareUpdate: (id, version, opts) =>
      opts === undefined || opts === null
        ? ipcRenderer.invoke('gallery:share-update', id, version)
        : ipcRenderer.invoke('gallery:share-update', id, version, opts),
    exportPage: (id, version) =>
      version === undefined || version === null
        ? ipcRenderer.invoke('gallery:export', id)
        : ipcRenderer.invoke('gallery:export', id, version),
    copy: (url) => ipcRenderer.invoke('gallery:copy', url),
    reveal: (id) => ipcRenderer.invoke('gallery:reveal', id),
    openLink: (url) => ipcRenderer.invoke('gallery:open-link', url),
    onLink: (handler) => ipcRenderer.on('gallery:link', (_event, link) => handler(link)),
    onState: (handler) => ipcRenderer.on('gallery:state', (_event, state) => handler(state)),
  },
  onReveal: (handler) => ipcRenderer.on('app:reveal', (_event, what) => handler(what)),
  // «Cambiar modelo» from the tray or a notification: open the model menu.
  onOpenModelMenu: (handler) => ipcRenderer.on('app:open-model-menu', () => handler()),
  // The component catalog (design 4a/4b/4e), see src/main/components-ipc.js.
  components: {
    list: () => ipcRenderer.invoke('components:list'),
    install: (id) => ipcRenderer.invoke('components:install', id),
    retry: (id) => ipcRenderer.invoke('components:retry', id),
    cancel: (id) => ipcRenderer.invoke('components:cancel', id),
    ignore: (id) => ipcRenderer.invoke('components:ignore', id),
    decline: (id) => ipcRenderer.invoke('components:decline', id),
    setEnabled: (id, enabled) => ipcRenderer.invoke('components:set-enabled', { id, enabled }),
    programs: () => ipcRenderer.invoke('components:programs'),
    programHelp: (id) => ipcRenderer.invoke('components:program-help', id),
    copyCommand: (id) => ipcRenderer.invoke('components:copy-command', id),
    openOfficial: (id) => ipcRenderer.invoke('components:open-official', id),
    decisions: () => ipcRenderer.invoke('components:decisions'),
    reactivate: (id, what) => ipcRenderer.invoke('components:reactivate', { id, what }),
    searchLevels: () => ipcRenderer.invoke('components:search-levels'),
    answerPermission: (id, decision) => ipcRenderer.invoke('components:answer-permission', { id, decision }),
  },
  // Conexiones: the MCP servers (core/cogito/server/connections.py).
  connections: {
    list: () => ipcRenderer.invoke('connections:list'),
    set: (name, values) => ipcRenderer.invoke('connections:set', { name, values }),
    add: (name, command) => ipcRenderer.invoke('connections:add', { name, command }),
    // What a pasted text would add; nothing is saved or run.
    read: (command) => ipcRenderer.invoke('connections:read', command),
    remove: (name) => ipcRenderer.invoke('connections:remove', name),
    restore: (name) => ipcRenderer.invoke('connections:restore', name),
    retry: (name) => ipcRenderer.invoke('connections:retry', name),
    discover: () => ipcRenderer.invoke('connections:discover'),
    import: (keys) => ipcRenderer.invoke('connections:import', keys),
    login: (name) => ipcRenderer.invoke('connections:login', name),
  },
  // Habilidades: the Agent Skills the composer's picker lists (core/cogito/server/skills.py).
  skills: {
    list: () => ipcRenderer.invoke('skills:list'),
  },
  // Diseño (src/main/appearance.js): `get` and `set(patch)` answer the state, `{theme,
  // follow, day, night, font, mono, size, glass, effective, nature, dark}`; `set` takes any of
  // those keys, or a theme id. `fonts` lists what can be chosen, and `onChanged` hears every
  // change, the desktop's own while following it (renderer/theme.js applies them).
  appearance: {
    // The state main gave this window when it made it, so the page draws in its theme from
    // the start (`initialAppearance` below).
    initial: initialAppearance(),
    get: () => ipcRenderer.invoke('appearance:get'),
    set: (patch) => ipcRenderer.invoke('appearance:set', patch),
    fonts: () => ipcRenderer.invoke('appearance:fonts'),
    onChanged: (handler) => {
      const listener = (_event, state) => handler(state);
      ipcRenderer.on('appearance:changed', listener);
      return () => ipcRenderer.removeListener('appearance:changed', listener);
    },
  },
  // Every event carries `session`, the window session whose stream it came from.
  onEvent: (handler) => ipcRenderer.on('core:event', (_event, payload) => handler(payload)),
  onIdle: (handler) => ipcRenderer.on('core:idle', (_event, payload) => handler(payload || {})),
  // The core died and is being restarted (src/main/supervisor.js): `{state: 'restarting',
  // attempt, max, code, signal, retryInMs}`, `{state: 'restarted', attempt}` or
  // `{state: 'gave-up', attempts, code, signal}`. Events keep arriving on `onEvent` after it.
  // The context store (src/main/graph-keeper.js): its state now, «Reintentar» (starts it if
  // it is down, answers with what it found) and each change as it happens. `{state:
  // 'unknown' | 'starting' | 'ready' | 'down', reason?, detail?}`.
  graphState: () => ipcRenderer.invoke('graph:state'),
  graphEnsure: () => ipcRenderer.invoke('graph:ensure'),
  onGraphState: (handler) => ipcRenderer.on('graph:state', (_e, payload) => handler(payload)),
  onCoreSupervisor: (handler) => ipcRenderer.on('core:supervisor', (_e, payload) => handler(payload)),
  window: {
    // Which platform's controls to draw (side and style). A sandboxed preload's `process`
    // keeps `platform` (Electron 44.4.3 `process.md`, "Sandbox").
    platform: process.platform,
    close: () => ipcRenderer.invoke('window:close'),
    minimize: () => ipcRenderer.invoke('window:minimize'),
    maximize: () => ipcRenderer.invoke('window:maximize'),
    // `{platform, maximized}` now. `onMaximizedChange` hears every later change, including
    // a double-click on the title bar, which the system handles, not the page.
    state: () => ipcRenderer.invoke('window:state'),
    onMaximizedChange: (handler) => ipcRenderer.on('window:maximized', (_e, value) => handler(Boolean(value))),
    // The window was shown again (from the tray) or restored from minimised.
    onShown: (handler) => ipcRenderer.on('window:shown', () => handler()),
  },
  // Automatic updates (src/main/updater/). The page only asks and reports choices. The main
  // process decides what gets downloaded, verified and installed.
  update: {
    get: () => ipcRenderer.invoke('update:get'),
    onState: (handler) => ipcRenderer.on('update:state', (_event, state) => handler(state)),
    restartNow: () => ipcRenderer.invoke('update:restart', 'now'),
    restartWhenDone: () => ipcRenderer.invoke('update:restart', 'when-done'),
    // «Al salir»: cancels a pending deferred restart back to `ready`. See
    // `updater/state.js`'s `defer-to-quit`.
    deferToQuit: () => ipcRenderer.invoke('update:defer-to-quit'),
    retry: () => ipcRenderer.invoke('update:retry'),
    cardSeen: () => ipcRenderer.invoke('update:card-seen'),
    copyCommand: () => ipcRenderer.invoke('update:copy-command'),
    takeOutcome: () => ipcRenderer.invoke('update:take-outcome'),
  },
});
