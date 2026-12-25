'use strict';

/**
 * Every fixed Spanish string the renderer shows, in one table. UI copy belongs to the app,
 * never the model (CONTRIBUTING.md), and no other module holds a Spanish literal inline.
 *
 * Sources: the design canvas (`COGITO v2.dc.html`, section 1o "Etiquetas del hilo", and
 * 1a/1l for the tool-row and changes-card instances), `app-phase-b-contract.md`'s "Thread
 * labels" section, and the core's SSE docstring (`core/cogito/server/app.py`) for the event
 * shapes this copy answers. Where none of those covers a case, the string is marked GUESS.
 */

/** Running (gerund), finished (past, third person) and not-done (`failed`) verb forms per
 * tool name. `read`, `edit`, `shell` (-> "Ejecutó") and `grep` (-> "Buscó") come from the
 * design's four examples. `write`, `glob`, `recall`, `ask`, `check` and every `failed` form
 * are GUESSES by analogy; the design shows none of them. A `failed` form says the call did
 * not do its job («No escribió hello.py»), since a refused or rejected write wrote nothing.
 * A shell call that ran and exited non-zero keeps «Ejecutó»: it did run. */
const VERBS = {
  read: { gerund: 'Leyendo', past: 'Leyó', failed: 'No pudo leer' },
  edit: { gerund: 'Editando', past: 'Editó', failed: 'No editó' },
  write: { gerund: 'Escribiendo', past: 'Escribió', failed: 'No escribió' },
  shell: { gerund: 'Ejecutando', past: 'Ejecutó', failed: 'No se ejecutó' },
  grep: { gerund: 'Buscando', past: 'Buscó', failed: 'No pudo buscar' },
  glob: { gerund: 'Buscando archivos', past: 'Buscó archivos', failed: 'No pudo buscar archivos' },
  recall: { gerund: 'Buscando en la conversación', past: 'Buscó en la conversación', failed: 'No pudo buscar en la conversación' },
  ask: { gerund: 'Consultando los documentos', past: 'Consultó los documentos', failed: 'No pudo consultar los documentos' },
  ask_document: { gerund: 'Consultando el documento', past: 'Consultó el documento', failed: 'No pudo consultar el documento' },
  check: { gerund: 'Revisando', past: 'Revisó', failed: 'No pudo revisar' },
  // The web tools. The colon is part of the verb: «Buscó: zipfile append mode», «Leyó:
  // docs.python.org» (the person's wording, 2026-10-12).
  // `off`: the person turned the web off in Búsqueda, so nothing was searched or read.
  web_search: { gerund: 'Buscando:', past: 'Buscó:', failed: 'No se pudo buscar:', off: 'No buscó:' },
  web_fetch: { gerund: 'Leyendo:', past: 'Leyó:', failed: 'No se pudo leer:', off: 'No leyó:' },
  // `mcp_find` searches the MCP servers' tools (its query is the row's target); `skill`
  // loads a skill's instructions.
  mcp_find: { gerund: 'Buscando herramientas:', past: 'Buscó herramientas:', failed: 'No pudo buscar herramientas:' },
  skill: { gerund: 'Cargando una skill', past: 'Cargó una skill', failed: 'No pudo cargar la skill' },
  // A line typed into a terminal tab after the person's «Ejecutar», and a read of its screen.
  run_in_terminal: { gerund: 'Ejecutando en la terminal:', past: 'Ejecutó en la terminal:', failed: 'No se ejecutó en la terminal:' },
  read_terminal: { gerund: 'Leyendo la terminal', past: 'Leyó la terminal', failed: 'No pudo leer la terminal' },
  // A subagent the model handed a question to (`delegate`). While it works, its row names the
  // call it is making; its task is the row's tooltip. `done`: it has answered while others
  // the same step started still work, and the rows end together.
  delegate: { gerund: 'Subagente:', past: 'Subagente investigó:', failed: 'El subagente no terminó:', done: 'Subagente terminó:' },
  // The model's own task list (`todo`): the row opens to the list as it wrote it.
  todo: { gerund: 'Actualizando la lista de tareas', past: 'Actualizó la lista de tareas', failed: 'No pudo actualizar la lista de tareas' },
  // Music written as an LMMS project (`lmms`); its file is the row's target.
  lmms: { gerund: 'LMMS:', past: 'LMMS:', failed: 'LMMS falló:' },
  // Music written as an FL Studio project (`flstudio`); its file is the row's target.
  flstudio: { gerund: 'FL Studio:', past: 'FL Studio:', failed: 'FL Studio falló:' },
  // FL Studio's plugins listed, searched, installed or removed (`fl_plugins`); a search's
  // words are the row's target.
  fl_plugins: { gerund: 'Plugins de FL Studio:', past: 'Plugins de FL Studio:', failed: 'Plugins de FL Studio falló:' },
  // The project open in a running FL Studio, read or changed live (`fl_live`).
  fl_live: { gerund: 'FL Studio en vivo:', past: 'FL Studio en vivo:', failed: 'FL Studio en vivo falló:' },
  // A 3D model built in Blender (`blender`); its .blend file is the row's target.
  blender: { gerund: 'Blender:', past: 'Blender:', failed: 'Blender falló:' },
  // A game made in Godot (`godot`); its project's folder is the row's target, when the call
  // names one.
  godot: { gerund: 'Godot', past: 'Godot', failed: 'Godot falló' },
  // Video edited in OpenShot (`video`); its .osp project is the row's target.
  video: { gerund: 'OpenShot:', past: 'OpenShot:', failed: 'OpenShot falló:' },
  // A recording studied for its style (`study_song`); the audio file is the row's target.
  study_song: { gerund: 'Estudiando la canción:', past: 'Estudió la canción:', failed: 'No pudo estudiar la canción:' },
  // Pixel art made or changed in Aseprite (`aseprite`); the sprite's file is the row's target.
  aseprite: { gerund: 'Aseprite:', past: 'Aseprite:', failed: 'Aseprite falló:' },
  // Cogito's extension put into the person's Aseprite (`aseprite_connect`), after their yes.
  aseprite_connect: { gerund: 'Instalando la extensión en Aseprite', past: 'Instaló la extensión en Aseprite', failed: 'No instaló la extensión en Aseprite' },
  // A page the model publishes into the project's artifacts (`artifact`); the finished row
  // names its title and opens the page's tab (render-tool-rows.js).
  artifact: { gerund: 'Publicando', past: 'Publicó', failed: 'No pudo publicar', consulted: 'Consultó los artefactos' },
  // Not a model tool: the core's build gate, which compiles what the turn changed before
  // it accepts the answer (`loop/engine.py`, `_BUILD_GATE_UI_NAME`).
  build: { gerund: 'Compilando', past: 'Compiló', failed: 'Compiló' },
  // Not one either: the project's own tests, run before a turn that changed code ends
  // (`_TESTS_UI_NAME`). Its command is the row's target.
  tests: { gerund: 'Corriendo las pruebas:', past: 'Corrió las pruebas:', failed: 'Corrió las pruebas:' },
};

/** Any other tool: its own name, never «Ejecutó», which says something ran. */
const DEFAULT_VERB = { gerund: 'Usando', past: 'Usó', failed: 'No pudo usar' };

/** The right-hand note of a row: a search's counts, the build gate's errors, a call that
 * was not allowed to run. GUESS: no design source; the register of «64 líneas». */
const ROW_NOTES = {
  matches: (matches, files) =>
    `${matches} coincidencia${matches === 1 ? '' : 's'} en ${files} archivo${files === 1 ? '' : 's'}`,
  noMatches: 'sin coincidencias',
  results: (n) => `${n} resultado${n === 1 ? '' : 's'}`,
  noResults: 'sin resultados',
  files: (n) => (n === 0 ? 'ningún archivo' : `${n} archivo${n === 1 ? '' : 's'}`),
  compileErrors: (n) => `${n} error${n === 1 ? '' : 'es'} de compilación`,
  /** The tests at the end of a turn: what failed, how many of those already did, and what
   * passed when the runner says. */
  testsFailed: (n) => `${n} falla${n === 1 ? '' : 'n'}`,
  testsOld: (n, all) => `${n === all ? '' : `${n} `}ya fallaba${n === 1 ? '' : 'n'}`,
  testsPassed: (n) => (n === null ? 'todas pasan' : `${n} pasa${n === 1 ? '' : 'n'}`),
  testsRelated: 'solo las de lo que cambió',
  testsTimeout: 'no terminaron a tiempo',
  denied: 'no permitido',
  /** A web call while the web level in Búsqueda is off. */
  webOff: 'web apagada',
  /** A call that needs a component the person was just offered, or is installing. */
  install: 'por instalar',
  /** How many tool calls a subagent made. */
  calls: (n) => `${n} llamada${n === 1 ? '' : 's'}`,
  /** A subagent's calls that its opened row no longer lists. */
  earlierCalls: (n) => `… ${n} anterior${n === 1 ? '' : 'es'}`,
  /** A command left running in the background because it listens on a port (a server). */
  background: (ports) => (ports ? `sigue en segundo plano · puerto ${ports}` : 'sigue en segundo plano'),
};

/** "Leyó 2 archivos": the grouped label for consecutive finished reads (design 1a). */
function readGroupLabel(count) {
  return `Leyó ${count} archivo${count === 1 ? '' : 's'}`;
}

/** The line of a piece of work (work-line.js): an area, then what it did, as one sentence. */
const WORK = {
  development: 'Desarrollo',
  research: 'Investigación',
  working: 'en curso',
  waiting: 'requiere permiso',
  stopped: 'se detuvo',
  failed: 'terminó con error',
  planned: 'cerró el plan',
  changed: (name, n) => `modificó ${name || `${n} archivos`}`,
  read: (name, n) => `leyó ${name || `${n} archivos`}`,
  pages: (name, n) => `consultó ${name || `${n} páginas`}`,
  searchedWeb: 'buscó en internet',
  searched: 'buscó en el proyecto',
  researched: 'reunió información',
  ran: (n) => (n === 1 ? 'ejecutó un comando' : `ejecutó ${n} comandos`),
  used: (n) => (n === 1 ? 'usó una herramienta' : `usó ${n} herramientas`),
  models: (n) => `${n} modelos`,
  and: ' y ',
};

/** "3 archivos": a bare path count, used when `target.paths` has more than one entry
 * (tool-rows.js's `targetLabel`). */
function pathCountLabel(count) {
  return `${count} archivo${count === 1 ? '' : 's'}`;
}

/** The core's sentinel for a path outside the project (`server/app.py`). `tool_start` and
 * `tool_end` send the literal string `<outside project>` instead of an absolute path;
 * `turn_changes` prefixes the display path with it (`<outside project>/secrets.env`). Both
 * forms map to the same Spanish label. */
const OUTSIDE_PROJECT_SENTINEL = '<outside project>';
const OUTSIDE_PROJECT_LABEL = 'fuera del proyecto';

/** "Interrumpido · src/checkout.ts · El cambio a medias no se guardó": a cancelled call on
 * one line, with the label, the target (when there is one) and, for an edit, the
 * no-partial-write note. `target` and `note` are optional. Never includes the core's
 * `tool_end.error` text (e.g. `"cancelled"`): that field explains the outcome to the
 * model and is not meant for a person. */
function cancelledLabel(target, note) {
  const parts = ['Interrumpido'];
  if (target) parts.push(target);
  if (note) parts.push(note);
  return parts.join(' · ');
}

const CANCELLED_EDIT_NOTE = 'No se guardó el cambio';
/** Design: cancelled rows are drawn grey and dashed, with a ■ (stop square) in place of
 * the running spinner or the finished arrow. */
const CANCELLED_ICON = '■';

/** Shown instead of the gerund while a call's approval is pending. The call has started
 * (`tool_start` always comes before the `approval_request` that gates it) but is not
 * running yet. GUESS: no design source; the wording follows the amber card's "necesita tu
 * permiso". */
const WAITING_APPROVAL = 'Requiere permiso';

/** The approval card's copy: buttons (design 1a: "Rechazar"/"Permitir"), the shortcuts
 * footer (design 1o), and the question built from the facts the core sends with
 * `approval_request` (`cli._window_approver`: `action`, `items`, `recovery`, `within`,
 * `listed`, `outside`; see `decisions.js`'s `askCard`). The core's own `summary` is English
 * and only shown when a core sends none of these. */
const APPROVAL_BUTTONS = { allow: 'Permitir', deny: 'Rechazar' };
const SHORTCUT_APPROVE = '↵ Permitir · Esc Rechazar';
// With a button focused Enter does what that button says, so only Esc is the card's own.
const SHORTCUT_REJECT = 'Esc Rechazar';
const ASK_COPY = {
  title: 'Requiere permiso',
  recoverable: 'va a la papelera',
  notRecoverable: 'no se puede deshacer',
  // A shimmed truncate saves what the file held before emptying it.
  copySaved: 'se guarda una copia en la papelera',
  // A move without overwriting destroys nothing.
  nothingLost: 'no se borra nada',
  unresolvedPrefix: 'no se pudo resolver',
  plural: (count, one, many) => `${count} ${count === 1 ? one : many}`,
  files: ['archivo', 'archivos'],
  folders: ['carpeta', 'carpetas'],
  items: ['elemento', 'elementos'],
  // A folder's contents: «1 archivo», «1000 o más archivos» when the count stopped.
  held: (entries, capped) => (capped ? `${entries} o más archivos` : `${entries} ${entries === 1 ? 'archivo' : 'archivos'}`),
  remove: (what) => `borrar ${what}`,
  removeFolder: (name, held) => `borrar la carpeta ${name} (${held})`,
  overwrite: (what) => `sobrescribir ${what}`,
  move: (what) => `mover ${what}`,
  and: ' y ',
  outside: ' fuera del proyecto',
  // `git clean`, `find -delete`: what it destroys is not named in the command.
  command: 'ejecutar un comando que borra o descarta archivos que no nombra',
  // Annotations on a path line.
  folder: (held) => `carpeta, ${held}`,
  link: 'enlace',
  overwritten: 'se sobrescribe',
  within: (path) => `lo que coincida dentro de ${path}`,
  listed: 'Borraría:',
  listedMore: (count) => `… y ${count} más`,
  // Shown when this window's `approve()` call could not be delivered (the request was
  // resolved elsewhere, or the turn ended). A local fallback for the one case where no
  // `approval_resolved` echo will come to draw the pill.
  noLongerWaiting: 'Ya no requiere respuesta',
  // A tool from an MCP server that may change something (`action: "external_tool"`).
  external: (label) => `usar ${label}`,
  externalNote: 'puede cambiar algo fuera de la conversación',
};

/** Decision pill copy (design 1o), each with its icon. The design pairs "Omitiste" with ✕,
 * but that reads as an active rejection, which a timeout, interrupt or skip is not, so only
 * "Rechazado" gets ✕ here (changed after review). `chosen`/`reverted` are the multi-choice
 * and rewind pills from the same reference, kept here so the mapping stays in one place. */
const PILLS = {
  allowed: { label: 'Permitido', tone: 'green', icon: '✓' },
  denied: { label: 'Rechazado', tone: 'grey', icon: '✕' },
  chosen: { label: 'Elegiste', tone: 'blue', icon: '✓' },
  // Also used for an approval resolved by timeout or interruption (reason "timeout" /
  // "interrupted", `allowed: null`); see decisions.js's `pillFor`. Grey with no icon: it is
  // neither a rejection nor a choice.
  skipped: { label: 'Omitiste', tone: 'grey', icon: '' },
  // The turn was stopped («Detener») while the card waited: nobody chose, the person stopped.
  stopped: { label: 'Detenido', tone: 'grey', icon: '' },
  reverted: { label: 'Volviste', tone: 'blue', icon: '↺' },
  // A line the person let the model run in a terminal tab (`action: "run_in_terminal"`).
  ran: { label: 'Ejecutaste', tone: 'green', icon: '✓' },
  // Allowed by the composer's automatic mode, without a card (`reason: "auto"`).
  auto: { label: 'Automático', tone: 'green', icon: '✓' },
};

/** The "Cambios de este turno" card (design 1l), and the core's
 * `too_large`/`binary`/`truncated` file states (`server/app.py`). */
const CHANGES_CARD = {
  fileCount: (n) => `${n} archivo${n === 1 ? '' : 's'}`,
  tests: 'Pruebas',
  checks: 'Comprobaciones',
  passed: (n, all) => `${n} de ${all}`,
  expandMore: (n) => `${n} línea${n === 1 ? '' : 's'} más`,
  // The core truncates once a turn's accumulated diff bytes cross ~256 KB (its
  // docstring), so the text says why it was cut, not only that it was.
  truncatedByServer: 'Se recortó por tamaño',
  binaryNote: 'Archivo binario',
  emptyNote: 'Archivo vacío',
  unchangedNote: 'Sin cambios en el texto',
  tooLargeNote: (beforeKB, afterKB) => `Demasiado grande para mostrar (${beforeKB} KB → ${afterKB} KB)`,
  // GUESS: the mockup has no shell-made change. For a shell-only turn the core sends
  // {"total_files":0,"files":[],"shell_changes_unknown":true}, and the card says so
  // rather than staying silent.
  shellChangesUnknown: 'Los cambios hechos por comandos no se muestran',
};

/** A finished tool row opened onto what its call produced (design 1a, 1l). «Clic para
 * expandir · N líneas más» and «Mostrar menos» are 1l's (`dfMore.label`). The rest is new,
 * fixed and short: the remainder is loading, failed to load, or is only partly here. */
const TOOL_DETAIL = {
  expandMore: CHANGES_CARD.expandMore,
  showLess: 'Mostrar menos',
  loading: 'Cargando…',
  loadFailed: 'No se pudo cargar el resto',
  // A row's picture (the `blender` tool's views) that could not be fetched.
  imageFailed: 'No se pudo cargar la imagen',
  partial: (shown, total) => `${shown} de ${total} líneas`,
  // A read's file length (design 1a «· 64 líneas», 2f «212 líneas»).
  lines: (n) => `${n} línea${n === 1 ? '' : 's'}`,
};

/**
 * Error copy (contract "Thread labels" section, v3 wording) for the error states this
 * renderer shows: the core could not be reached (session open failed, or a turn's request
 * failed outright). There is no retry loop yet, so no countdown, only the contract's
 * headline. An unclassified mid-turn error has no design text, so its card shows only the
 * core's message, with no headline of the app's own.
 *
 * There is no `noResponse`, `usageLimit`, `folderMissing` or `action` entry: the `error`
 * SSE event carries only a free-text `message`, so nothing could select them. A provider
 * failure already has its own card (`SERVICE_ERROR`). Add them when the core sends a
 * structured error code.
 */
const ERROR_COPY = {
  offline: 'Sin conexión',
  // The core died under the window and the app is restarting it (main/supervisor.js).
  // No design source: fixed system texts in the handoff's forms (gerund while under way,
  // past once done), never the agent's first person.
  coreRestarting: 'El núcleo se cerró · reiniciando',
  coreRestarted: 'Cogito se reinició',
  coreGaveUp: 'El núcleo se cerró y no se pudo reiniciar',
  // `code` / `signal`, as the operating system reported the exit.
  coreExit: (code, signal) => (signal ? `señal ${signal}` : code != null ? `código de salida ${code}` : ''),
};

/** The composer (design 1l/1a: idle placeholder, "+ adjuntar", "Enviar ↵"; design 1m,
 * "Hablarle mientras trabaja", for the busy placeholder and "■ Detener"). `hint` is a GUESS
 * (the mockup has no line under the composer) in the app's shortcut notation, and lists
 * only the two shortcuts (UX-01). It must not explain the UI:
 * `specs/design/2026-09-28-cogito-v2-mvp/README.md` rules that out ("Nada de ayudas ... :
 * el comportamiento lo explica la propia interfaz"), and the approval card teaches
 * permissions the one time they come up.
 *
 * Enviar's label never changes. While a turn runs it sends a steer instead of a new turn
 * (design 1m: "Enviar nunca detiene"); "■ Detener" is the only control that stops anything.
 */
const COMPOSER = {
  // One short invitation, not a manual (the person, 2026-10-12): copy describes a state or
  // invites, it never tells the person how to use the app.
  placeholder: 'Mensaje o / para comandos',
  // While a turn runs: the same invitation, shorter. Sending still steers the turn.
  placeholderBusy: 'Agregar instrucciones',
  send: 'Enviar',
  // design 1m, lines 350/483/666, verbatim.
  stop: 'Detener',
  attachLabel: 'Adjuntar archivos',
  hint: '↵ enviar · ⇧↵ línea nueva',
};

/** The steer message's status line (design 1m, "Tu mensaje": "«En cola» mientras espera,
 * «Hecho» al tomarse en cuenta"). `failed` is a GUESS with no design source, for when this
 * window's request to queue the message never reached the core; same neutral register as
 * `ERROR_COPY.offline`. */
const STEER = {
  queued: 'En cola',
  applied: '✓ Hecho',
  failed: 'No se pudo enviar',
};

/** How long "✓ Hecho" stays before the steer collapses to a plain message (design 1m:
 * "unos 2 s después cambia solo a..."). */
const STEER_SETTLE_MS = 2000;

/** The custom title bar's buttons and the message field's accessible name. Not visible
 * text, but still UI copy (screen-reader labels), so Spanish. */
const WINDOW_CHROME = {
  close: 'Cerrar',
  // NEW, no design source (QA 2026-10-11): the close box's tooltip. Close hides the
  // window (or minimises it where no tray shows); the agent keeps running.
  closeTitle: 'Cerrar. Cogito sigue abierto',
  // GUESS: the thread's ↓ button, Claude Code's «jump to bottom».
  jumpLatest: 'Ir al final',
  minimize: 'Minimizar',
  maximize: 'Maximizar',
  // The maximise control once the window is maximised: it restores.
  restore: 'Restaurar',
  message: 'Mensaje',
  // The title bar .
  title: (project) => (project ? `Cogito: ${project}` : 'Cogito'),
};

/** The state under the composer's orb (design 1a's `labels`, verbatim). */
const ORB_STATE = {
  idle: 'En reposo',
  thinking: 'Pensando',
  // GUESS: the orb while a fold summarises the conversation (phase `compacting`).
  compacting: 'Resumiendo',
  responding: 'Respondiendo',
  working: 'Trabajando',
  approval: 'Permiso',
  done: 'Listo',
  error: 'Error',
};

/** The orb's two gestures while something works (orb.js `createOrbHint`). */
const ORB_HINT = {
  tap: (touch) => (touch ? 'Tocar el orbe para ver los pasos' : 'Hacer clic en el orbe para ver los pasos'),
  hold: () => 'Mantener presionado el orbe para detener',
  holding: 'Mantener presionado para detener',
  both: (touch) => `${touch ? 'Tocar' : 'Clic'}: ver los pasos. Mantener presionado: detener.`,
};

/** The header's project menu (design 1a): «PROYECTOS RECIENTES», the recent projects, and
 * «Abrir carpeta…». Relative times use the design's form («Hace 12 min», «Ayer», «Hace 3
 * días»), computed from the project's real `last_opened`. */
const PROJECT_MENU = {
  heading: 'Proyectos recientes',
  openFolder: 'Abrir carpeta…',
  empty: 'Todavía no hay proyectos recientes.',
  // A folder that no longer exists says so once (the picker's 1j wording), and the row
  // offers to drop it from the list, as the picker does.
  missingNote: 'Carpeta no encontrada',
  forget: 'Quitar de la lista',
  loadError: 'No se pudo cargar la lista de proyectos',
  justNow: 'Ahora',
  minutesAgo: (n) => `Hace ${n} min`,
  hoursAgo: (n) => `Hace ${n} h`,
  yesterday: 'Ayer',
  daysAgo: (n) => `Hace ${n} días`,
  // NEW, no design source (QA 2026-10-11): the chip and the composer while a project opens.
  opening: (name) => `Abriendo ${name}…`,
};

/**
 * "Volver a un punto" (rewind), file-only, slice 1. Quoted from the build brief
 * (`app-b2-rewind`), which transcribes the design section "Volver a un punto — desde tus
 * propios mensajes": the message link, the confirm dialog, the result line, and the
 * conflict dialog's title and three choices. `confirmBody`/`resultTitle` are functions
 * because they carry a count or clock that exists only once the dry run (or the rewind)
 * has answered.
 */
const REWIND = {
  // "↺ Volver a este punto · HH:MM" on the person's own message: design canvas
  // (`COGITO v2.dc.html`, section 1k), verbatim.
  link: (clock) => `Volver a este punto · ${clock}`,
  // Canvas, verbatim.
  confirmTitle: 'Volver a este punto',
  // Canvas: "Se deshacen los cambios posteriores a este mensaje: 3 archivos y el commit
  // <hash>. El mensaje vuelve al campo de texto." Slice 1 is file-only, so the commit
  // clause is dropped; the rest is verbatim.
  confirmBody: (fileCount) =>
    `Se deshacen los cambios posteriores: ${fileCount} archivo${fileCount === 1 ? '' : 's'}`,
  // When the conversation goes back too (the canvas explainer: «Deshace archivos y commits
  // posteriores y te devuelve el mensaje para editarlo»). Same sentence as the canvas'
  // «…: 3 archivos y el commit 4f2a91c.», with the conversation where the commit was
  // (commit undo is out of scope). With no file to restore, it names the conversation alone.
  confirmBodyConversation: (fileCount) =>
    fileCount > 0
      ? `Se deshacen los cambios posteriores: ${fileCount} archivo${fileCount === 1 ? '' : 's'} ` +
        'y la conversación'
      : 'Se deshace la conversación posterior',
  // Canvas, verbatim ("Volver aquí", not "Volver").
  confirmGo: 'Volver aquí',
  confirmCancel: 'Cancelar',
  // Canvas, verbatim.
  inProgress: 'Volviendo a este punto…',
  redo: 'Rehacer',
  // GUESS: no design source for a failed redo (the canvas shows only success). Neutral
  // register, like ERROR_COPY's headlines.
  redoFailed: 'No se pudo rehacer',
  // GUESS: no design source shows a partial failure either (second strict review, item 3:
  // "failures are invisible"). Neutral and factual like the rest of this table: a count,
  // then exactly which paths, never a diagnosis.
  resultFailed: (n) => `${n} archivo${n === 1 ? '' : 's'} no se ${n === 1 ? 'pudo' : 'pudieron'} restaurar`,
  resultFailedPaths: (paths) => paths.join(', '),
  conflictTitle: 'No se puede volver del todo',
  // Canvas: "<path> tiene cambios posteriores a este punto. Los otros 2 archivos se
  // pueden restaurar." (section 1k). `paths.length` picks singular or plural for the first
  // sentence (the canvas shows only one conflict). The second sentence is dropped when
  // nothing else can be restored, and is singular for exactly one.
  conflictBody: (paths, otherCount) => {
    const subject =
      paths.length === 1
        ? `${paths[0]} tiene cambios posteriores`
        : `${paths.length} archivos tienen cambios posteriores`;
    if (otherCount <= 0) return subject;
    const others =
      otherCount === 1
        ? 'El otro archivo se puede restaurar'
        : `Los otros ${otherCount} archivos se pueden restaurar`;
    return `${subject}. ${others}`;
  },
  conflictLeave: 'Dejar como está',
  conflictKeepOthers: (n) => `Restaurar los otros ${n}`,
  // Canvas subtitle under "Restaurar los otros N": "Conserva tu edición en <path>". Shown
  // only when there is exactly one conflicting path to name.
  conflictKeepOthersSubtitle: (path) => `Conserva la edición de ${path}`,
  conflictForceAll: 'Volver del todo',
  // Canvas subtitle under "Volver del todo": "Descarta tu edición" / "Descarta tus
  // ediciones" (the plural is a GUESS; the canvas shows only one conflict).
  conflictForceAllSubtitle: (n) => (n === 1 ? 'Descarta la edición hecha a mano' : 'Descarta las ediciones hechas a mano'),
  // Canvas (section 1k JS): `rvDiffLabel: S.rvDiff ? 'Ocultar diferencias' :
  // 'Ver diferencias en src/cart.ts'`.
  diffShow: (path) => `Ver diferencias en ${path}`,
  diffHide: 'Ocultar diferencias',
  // Canvas: the diff view's two column headers, "Versión actual" / "Se descarta" and
  // "Punto de las HH:MM" / "Se restaura".
  diffCurrentHeading: 'Versión actual',
  diffCurrentNote: 'Se descarta',
  diffPointHeading: (clock) => `Punto de las ${clock}`,
  diffPointNote: 'Se restaura',
  // Canvas (1k): the result pill's two parts, «Volviste a las 10:42» (bold) and «3 archivos
  // · commit deshecho» (slice 1 has no commit clause), and the diff's «src/cart.ts · línea 21».
  resultTitle: (clock) => `Volviste a las ${clock}`,
  resultDetail: (fileCount) => `${fileCount} archivo${fileCount === 1 ? '' : 's'}`,
  // No file to restore, only the conversation: what went back, not «0 archivos».
  resultConversation: 'conversación',
  // Said once to a screen reader when «Rehacer» brings a rewound conversation back.
  redoneStatus: 'Conversación restaurada',
  diffWhere: (path, line) => `${path} · línea ${line}`,
  // NEW, no design source (2026-10-12): the context store (Neo4j) is down, so the core
  // cannot find what to rewind. Said as what happened, with the one action: installing it
  // where there is none (2026-12-23), starting it where there is.
  graphDown: 'El almacén de contexto no está disponible',
  graphRetry: 'Reintentar',
  graphInstall: 'Instalar',
};

/** The header chip for the context store (Neo4j), shown only while it is not up. NEW, no
 * design source (2026-10-12). */
const GRAPH = {
  down: 'Almacén de contexto no disponible',
  starting: 'Iniciando el almacén de contexto…',
  // Its tooltip while it can be pressed.
  retry: 'Reintentar',
  // NEW, no design source (2026-12-23, asked by the person: installing it from the app):
  // this machine has no store yet. Pressing it puts the install card in the thread.
  install: 'Instalar almacén de contexto',
  installTitle: 'Falta el almacén de contexto. Sin él no se puede volver a un punto anterior.',
  installing: 'Instalando el almacén de contexto…',
  login: 'Iniciar sesión',
  waitingBrowser: 'Esperando el navegador…',
  loginTitle: (name) => `${name} necesita que inicies sesión`,
  startingTitle: (name) => `Iniciando ${name}…`,
};

/** Small standalone status strings used outside any card. */
const STATUS = {
  starting: 'Iniciando…',
  usage: (k) => `${k}k usados`,
  unknownModel: 'modelo desconocido',
  coreUnavailable: 'núcleo no disponible',
  // NEW, no design source (QA 2026-10-11): the context chip's tooltip when the conversation
  // is larger than the served model's window.
  contextOver: 'No cabe en la ventana de este modelo',
  contextFolds: (percent) => `se resume al ${percent} %`,
  // Design 1l, shown beside the composer once a turn finishes. Token counts live in the
  // header's usage chip (setUsage in chat.js), and a raw stop_reason such as "end_turn" is
  // internal and never shown (build brief).
  turnDone: 'Listo',
  // GUESS: a turn that ended before finishing (stopped, interrupted, a limit), in place of
  // «Listo». The participle the orb's «Interrumpido» rows use for a call.
  turnStopped: 'Detenido',
};

/** Why a turn stopped before finishing, by the core's `stop_reason`, said once under the
 * turn (the core's own text is English and for the log). GUESS: no design source. A turn
 * stopped with «■ Detener» needs no sentence: «Detenido» says it. */
const STOP_COPY = {
  max_steps: (steps) =>
    Number.isInteger(steps) && steps > 0 ? `Se detuvo tras ${steps} pasos` : 'Se detuvo en el límite de pasos',
  wall_clock: () => 'Se acabó el tiempo',
  token_budget: () => 'Se acabó el presupuesto de tokens',
  consecutive_tool_errors: () => 'Las últimas acciones fallaron',
  no_progress: () => 'Se detuvo sin avanzar',
  // long-output fix 2: a reply the output limit cut off, with its notices exhausted
  // (`StopReason.OUTPUT_LIMIT`) -- never «Listo», the model did not decide it was done.
  output_limit: () => 'Se cortó la respuesta',
  provider_failure: () => 'Falló el servicio del modelo',
  app_closed: () => 'Se cortó al cerrar la app',
  rewound: () => 'Se cortó al volver atrás',
  // «Detener» pressed before anything was drawn (no reply, no tool row): said once so the
  // turn is not an empty bubble holding only «Detenido» (QA 2026-10-13, chat D5). Not a
  // core `stop_reason`: `silentStop` is how `chat.js` and `history.js` ask for it.
  user_interrupt_silent: () => 'Detuviste el turno antes de que respondiera',
  other: () => 'Se detuvo antes de terminar',
};

/** «Continuar» (long-output fix 2): the follow-up an output-limit stop line's button
 * sends, as a new turn, keyed by `turn_complete.cut` ("call" | "text",
 * `loop.engine.TurnResult.cut`) -- the core's own fact, never guessed here. A cut call
 * gets the file-in-parts text, since a model whose cap stays small would only hit the
 * same limit again on a bare "sigue"; a cut reply with no call attempt just continues
 * where it left off. `cut` missing (an older core) falls back to the call text, the
 * safer of the two for an attempt that might have been mid-call. */
const OUTPUT_LIMIT_FOLLOWUP = {
  call:
    'Continúa. El archivo no cupo en una sola respuesta: escríbelo por partes ' +
    '(créalo con el principio nada más y añade el resto con ediciones separadas).',
  text: 'Continúa desde donde te quedaste.',
};

/** A provider failure read back from history, by its category: the live card's headline
 * without the provider's own words, which are not stored. */
const STOPPED_FAILURE = {
  context_overflow: 'No cabe en el contexto',
  spend_cap: 'Límite de gasto alcanzado',
  user_spend_limit: 'Límite de gasto alcanzado',
  rate_limit: 'Límite de uso alcanzado',
  model_gone: 'Modelo no disponible',
  timeout: 'La API no respondió',
};

/** The thread (`render-thread.js`, `history.js`): the day separator above today's first
 * message (design 1a, 3a: «— HOY —»; an earlier day, which the design never shows, gets its
 * date in the app's usual format), and the marker a compaction fold leaves in the history
 * read back on open. */
const THREAD = {
  today: 'Hoy',
  daySeparator: (label) => label,
  // GUESS: the design has no compaction marker. The history shows only that the
  // conversation was folded there (a thin rule), and says so to assistive technology and on
  // hover. The handover text is the model's summary and is never shown.
  folded: 'Conversación resumida',
  // A command the shell moved to the background ended; the turn that follows (if any) is
  // the model reading its report. Generic: the command itself is the tooltip.
  backgroundEnded: (code) =>
    code === null || code === undefined ? 'Se detuvo en segundo plano' : `Terminó en segundo plano · exit ${code}`,
  // GUESS: the model's reasoning while it streams, above its answer.
  thinking: 'Razonando…',
  // APP-ONLY auto-continue (long-output fix 3; GUESS: no design source). The quiet line
  // while a reply the output limit cut off continues on its own: nothing to click, since
  // the person must never have to press «Continuar» (the person's decision, 2026-10-12).
  continuing: 'Continuando…',
  // APP-ONLY: the core starts again a Cogito Motoris that stopped under a request, and asks
  // again once it answers. Same quiet line as «Continuando…».
  restarting: 'Reiniciando el modelo…',
  // GUESS: a long message of the person's, collapsed with its whole text kept (the
  // register of 1l's «Mostrar menos»).
  showAll: 'Mostrar todo',
  showLess: 'Mostrar menos',
};

/** markdown.js's fenced code block chrome, the one piece of `final_text` structure that
 * module renders (see its module comment). GUESS: no design source names a code block;
 * "Código" follows the noun-label style of "Herramienta"/"Aviso del sistema" in design
 * section 1o. */
const MARKDOWN_COPY = {
  code: 'Código',
  codeWithLang: (lang) => `Código · ${lang}`,
  lines: (n) => `${n} línea${n === 1 ? '' : 's'}`,
  // A shell block in a reply: opens a terminal tab with its commands.
  run: 'Ejecutar',
  runTip: 'Ejecutar en una terminal',
};

/** «no API key: set NAME or store one from the settings screen»: the variable name comes
 * from the core, the sentence is ours. */
const NO_API_KEY = /^no API key: set (.+) or store one from the settings screen$/;

/** The Spanish line for the core's missing-key message, or '' for any other message. */
function missingKeyReason(reason) {
  if (typeof reason !== 'string') return '';
  const key = NO_API_KEY.exec(reason);
  if (key) {
    // «an api_key_env»: the entry names no variable at all.
    return /\s/.test(key[1]) ? 'Falta la clave de API' : `Falta la clave de API (${key[1]})`;
  }
  return '';
}

/** The model chip's menu (design 1a and 1c, «Modelo · barra superior»): the catalog grouped
 * by service, the active model checked. Verbatim where the design has a text: «Cargando…» (1c, «Modelo local ·
 * cargando en memoria»), «Sin configurar» and its note (1c's service states). The card
 * title is NEW (the design has no card for a model that cannot be loaded), written in the
 * register of «Límite de uso alcanzado · {servicio}». */
const MODEL_PICKER = {
  failedTitle: (model) => `No se pudo cargar ${model}`,
  technicalDetail: 'Detalle técnico',
};

/** A provider failure that stopped the turn (design 1j and 2c, "Errores de servicio"),
 * verbatim. `{servicio}` is the core's service label ("CLAUDE API", "Cogito Motoris LOCAL"). */
const SERVICE_ERROR = {
  limitTitle: (service) => `Límite de uso alcanzado · ${service}`,
  noResponseTitle: (service) => `La API no respondió · ${service}`,
  // NEW, no design source (QA 2026-10-11): the service answered, with an HTTP error.
  errorTitle: (service) => `La API respondió con un error · ${service}`,
  // NEW, no design source (QA rig, 2026-10-16): a 401/403, `category: auth`.
  authTitle: (service) => `La clave de API no es válida · ${service}`,
  // NEW, no design source (2026-12-24): what a service's own error says, by its category.
  goneTitle: (service) => `Modelo no disponible · ${service}`,
  creditTitle: (service) => `Sin saldo · ${service}`,
  spendTitle: (service) => `Límite de gasto alcanzado · ${service}`,
  // NEW, no design source (QA rig, 2026-10-16): the project folder was removed or moved.
  projectMissing: 'La carpeta del proyecto ya no existe',
  resumesIn: (wait) => `Se reanuda en ${wait}`,
  retry: 'Reintentar ahora',
  // Design 1j's two cards, verbatim: «Cambiar modelo» on both, «Esperar» on the one the
  // core will resume by itself.
  changeModel: 'Cambiar modelo',
  wait: 'Esperar',
  // The card's button (design 1j: «Reintentar»). `retry` above is for the tray and the
  // notification («Reintentar ahora», 2b/2c).
  cardRetry: 'Reintentar',
  // NEW, no design source: a request the server refused as too large for the model's
  // context window (`category: context_overflow`). Written in the register of «No se pudo
  // cargar · {modelo}» (`MODEL_PICKER`), with the provider's numbers when it gave them
  // («106 225 de 43 008 tokens»), else the service.
  overflowTitle: (detail) => `No cabe en el contexto · ${detail}`,
  overflowCount: (requested, available) => `${requested} de ${available} tokens`,
  // NEW, no design source: the core's `fixed_part_too_large`. Cogito's own prompt and tool
  // definitions are over the window, so no conversation fits this model.
  fixedPartNote: 'La ventana de este modelo es demasiado pequeña',
  // NEW, no design source: «Reintentar» on a turn the core can no longer resume (a later
  // turn or a rewind replaced it, or the core restarted). QA 2026-10-11 bugs 53 and 64.
  notResumable: 'Ya no se puede reanudar',
  // NEW, no design source (QA 2026-10-13, chat D1): what happened, in one short sentence,
  // where the card used to print the provider's own English. The provider's words (status
  // and code, endpoint, message, `retry-after`) wait behind «Detalle técnico»
  // (`MODEL_PICKER.technicalDetail`), collapsed, as the tool rows keep their error.
  said: {
    limit: 'El servicio rechazó la petición por su límite de uso',
    noResponse: 'El servicio no respondió a la petición',
    error: 'El servicio no pudo completar la petición',
    overflow: 'La petición no cabe en la ventana de este modelo',
    auth: 'El servicio rechazó la clave de API',
    gone: 'El servicio ya no ofrece este modelo',
    credit: 'La cuenta del servicio no tiene saldo',
    spend: 'El servicio rechazó la petición por un límite de gasto',
  },
};

/**
 * The near-rate-limit chip beside the model (design 2e) and its tooltip («Peticiones: 4 de
 * 50 · Tokens de entrada: 3.1k de 40k»). «Tokens de salida» and the combined «Tokens» follow
 * the canvas's two. A non-breaking space goes before every «%», as in the design's «80 %».
 */
const RATE_LIMIT = {
  rateNear: (percent) => `Cerca del límite por minuto · ${percent} %`,
  limiters: {
    requests: 'Peticiones',
    input_tokens: 'Tokens de entrada',
    output_tokens: 'Tokens de salida',
    tokens: 'Tokens',
  },
  limiter: (name, remaining, limit) => `${name}: ${remaining} de ${limit}`,
};

/**
 * Components, programs and permissions (design 4a, 4b, 4e): the handoff README's "Textos
 * fijos nuevos", verbatim. Only the values in {braces} change, and they come from the core's
 * catalog (name, size, description, scope) or the real error: never from the model, and
 * never a sentence of the app's own about one particular tool.
 */
const COMPONENTS = {
  // 4a: propuesta, instalando, instaló, falló.
  proposalTitle: 'Herramienta necesaria',
  enables: 'Qué habilita',
  // The design's footer on the proposal card (4a canvas), under the keyboard-safety rule.
  proposalShortcuts: '↵ Instalar · Esc Ahora no',
  notNow: 'Ahora no',
  install: 'Instalar',
  installing: (name) => `Instalando ${name}`,
  progress: (downloaded, size) => `${downloaded} / ${size}`,
  cancel: 'Cancelar',
  installed: 'Instaló',
  failedTitle: (name) => `No se pudo instalar ${name}`,
  ignore: 'Ignorar',
  retry: 'Reintentar',
  login: 'Iniciar sesión',
  waitingBrowser: 'Esperando el navegador…',
  loginTitle: (name) => `${name} necesita que inicies sesión`,
  startingTitle: (name) => `Iniciando ${name}…`,
  // Decisiones (README): «Permitido» / «Rechazado» · {nombre} · «guardado en ...».
  savedForAllProjects: 'guardado para todos los proyectos',
  // 4b: no disponible.
  missingTitle: 'Falta un programa',
  missingHeading: (program) => `${program} no está instalado`,
  copy: 'Copiar',
  noManager: 'Ningún gestor de paquetes de este equipo puede instalarlo.',
  openOfficial: 'Abrir sitio oficial ↗',
  understood: 'Entendido',
  // The 4b canvas' resolved row once «Entendido» is pressed.
  missingRow: 'Falta',
  missingSeen: 'aviso visto',
  // 4b: permiso.
  permissionTitle: 'Requiere permiso',
  tool: 'Herramienta',
  action: 'Qué va a hacer',
  scope: 'Alcance',
  no: 'Rechazar',
  // Remembered for every project until the component's switch is turned off.
  allow: 'Permitir',
  installFirst: 'Primero se instala',
  enablesInline: (description) => `Qué habilita: ${description}`,
  installAndAllow: 'Instalar y permitir',
  // 4b: paso detenido.
  stepStoppedTitle: 'Paso detenido',
  reason: 'Motivo',
  where: 'Dónde',
  stepContinues: 'Se sigue sin este paso.',
};

/** 4e: «Configuración». */
const TOOLS_WINDOW = {
  title: 'Configuración',
  close: 'Cerrar',
  tabs: {
    components: 'Herramientas',
    connections: 'MCP',
    places: 'Puestos',
    system: 'Del sistema',
    search: 'Búsqueda',
    skills: 'Habilidades',
    appearance: 'Apariencia',
  },
  // Apariencia: settings for how the app looks, one row each (renderer/appearance.js).
  appearanceHeading: 'Apariencia',
  theme: {
    label: 'Tema',
    // Each theme's light or dark nature, on its card and beside the name in use.
    natures: { light: 'Claro', dark: 'Oscuro' },
    current: (name, nature) => `${name} · ${nature.toLowerCase()}`,
  },
  follow: { label: 'Cambiar con el sistema', day: 'De día', night: 'De noche' },
  font: {
    label: 'Letra',
    mono: 'Letra de código',
    bundled: 'Incluidas',
    installed: 'Instaladas en este equipo',
    standard: (name) => `${name} (predeterminada)`,
  },
  size: { label: 'Tamaño', value: (percent) => `${percent} %` },
  // How a turn's work starts in the conversation (work-line.js).
  detail: { label: 'Nivel de detalle', brief: 'Resumido', full: 'Completo' },
  // Where a web search goes, named once so the person can see it (design 4.2, privacy). The
  // chain is `core/cogito/tools/web/chain.py`.
  webSources:
    'La consulta va a la web abierta, por DuckDuckGo.',
  // With the app's own buscador running (core/cogito/setup/searxng.py) the query also goes
  // to the engines it asks, four at a time by turns (`tools/web/chain.py`); the person is
  // told which, and what state it is in. A lab test pins this list to `searxng.ENGINES`.
  webSourcesLocal:
    'La consulta va a la web abierta: un buscador local la envía, por turnos, a algunos de estos: Mwmbl, Yep, Mojeek, Yandex, PrivacyWall, ZapMeta, Yahoo, Bing, Seznam, Fynd, Naver, Brave y DuckDuckGo.',
  localSearch: {
    preparing: 'Preparando el buscador local…',
    starting: 'Iniciando el buscador local…',
    up: 'Buscador local activo.',
    failed: 'El buscador local no está disponible.',
    failedOffline: 'Sin conexión para preparar el buscador local.',
  },
  componentsHeading: 'Herramientas',
  // The date is tied to what precedes it (no-break spaces), so a narrow row wraps before
  // «COGITO», never leaving the date alone on a line.
  installedBy: (date) => (date ? `Instalado por Cogito\u00a0·\u00a0${date}` : 'Instalado por Cogito'),
  notInstalled: 'No instalado',
  // The person's own copy, outside the app (their Cogito Estella, configured or on PATH).
  external: 'Ya está en este equipo',
  systemHeading: 'Del sistema',
  noVersion: '—',
  howToInstall: 'Cómo instalarlo',
  searchHeading: 'Niveles de búsqueda',
  levels: [
    {
      key: 'documentacion',
      n: '1',
      name: 'Documentación',
      description: 'El proyecto y la documentación de sus librerías.',
    },
    {
      key: 'web',
      n: '2',
      name: 'Búsqueda web',
      description: 'Busca en la web y lee páginas de texto.',
    },
  ],
  // The Agent Skills this project and the home folder offer (core/cogito/server/skills.py).
  skillsHeading: 'Habilidades',
  skillsEmpty: 'No hay habilidades.',
};

export {
  VERBS,
  DEFAULT_VERB,
  ROW_NOTES,
  STOP_COPY,
  OUTPUT_LIMIT_FOLLOWUP,
  STOPPED_FAILURE,
  readGroupLabel,
  WORK,
  pathCountLabel,
  OUTSIDE_PROJECT_SENTINEL,
  OUTSIDE_PROJECT_LABEL,
  cancelledLabel,
  CANCELLED_EDIT_NOTE,
  CANCELLED_ICON,
  WAITING_APPROVAL,
  APPROVAL_BUTTONS,
  SHORTCUT_APPROVE,
  SHORTCUT_REJECT,
  ASK_COPY,
  PILLS,
  CHANGES_CARD,
  TOOL_DETAIL,
  ERROR_COPY,
  COMPOSER,
  STEER,
  STEER_SETTLE_MS,
  REWIND,
  GRAPH,
  WINDOW_CHROME,
  ORB_HINT,
  ORB_STATE,
  PROJECT_MENU,
  STATUS,
  MARKDOWN_COPY,
  THREAD,
  MODEL_PICKER,
  missingKeyReason,
  SERVICE_ERROR,
  RATE_LIMIT,
  COMPONENTS,
  TOOLS_WINDOW,
};

/**
 * Automatic updates (design 3a/3b), verbatim from the design canvas (`COGITO v2.dc.html`,
 * section `t3`) and the README's fixed-texts list; none is a guess. CSS draws the section
 * headings uppercase, as the canvas does. The main process keeps its own copy of the texts
 * it shows (the tray item, and «Actualización lista», which only the notifier shows:
 * `src/main/updater/copy.js`, for the same CSP reason as `shared/phase-map.js`); a lab test
 * checks that the texts both sides show agree.
 */
const UPDATE = {
  // A non-breaking space before «%».
  downloading: (version, percent) => `Descargando ${version} · ${percent} %`,
  ready: 'Reiniciar para actualizar',
  deferred: 'Se actualiza al terminar',
  // Lowercase after «·» is for a descriptive fragment (e.g. «Detenido · límite de uso»).
  // This whole chip is a button that calls `retry()` (`update-ui.js`'s `onChip`), and
  // «Reintentar» is that action's label, so it keeps its capital (design 3b).
  failed: 'No se pudo actualizar · Reintentar',
  // The same chip when a retry cannot help (it opens the reason's card instead).
  failedFinal: 'No se pudo actualizar',
  menuTitle: (version) => `Cogito ${version}`,
  installed: (version) => `Instalada: ${version}`,
  tools: 'Herramientas nuevas',
  improvements: 'Mejoras',
  atQuit: 'Al salir',
  restartNow: 'Reiniciar ahora',
  restartWhenDone: 'Reiniciar al terminar',
  securityTitle: (version) => `Actualización de seguridad ${version}.`,
  securityBusy: 'Se instalará al terminar esta tarea.',
  securityIdle: 'Lista para instalar.',
  restarting: (version) => `Actualizando a ${version}`,
  updated: (version) => `Actualizado a ${version}`,
  kept: (version) => `Se mantuvo la versión ${version}. No se pudo actualizar.`,
  showNotes: 'Ver novedades',
  hideNotes: 'Ocultar novedades',
  packageManagerChip: 'Hay una versión nueva',
  packageManagerTitle: (version) => `Cogito ${version}`,
  packageManagerBody: 'Hay una versión nueva disponible.',
  copy: 'Copiar',
  understood: 'Entendido',
  // The reason shown with «No se pudo actualizar», by `UpdateError.code`
  // (`main/updater/errors.js`, carried on the `failed` event). These are the codes a person
  // can run into; any other code gets `failureReasonFallback`, which still names it.
  // `update.js`'s `failureReasonText` chooses between them.
  blockedTitle: 'No se puede actualizar',
  failureReasons: {
    // From mac.js: the app runs from the read-only temporary copy macOS makes of an
    // unnotarized or untrusted download (App Translocation). Writing the new version next
    // to it, or replacing it, cannot work until it runs from a real folder.
    BLOCKED: 'Cogito se ejecuta desde una copia temporal de macOS y no puede actualizarse desde ahí.',
    NOT_WRITABLE: 'Cogito no tiene permiso para escribir en su carpeta.',
    HASH_MISMATCH: 'La descarga no coincide con la firma.',
    NETWORK: 'No se pudo conectar con el servidor de actualizaciones.',
    STALLED: 'La descarga se detuvo antes de terminar.',
  },
  failureReasonFallback: (code) => `No se pudo completar la actualización (${code}).`,
};

export { UPDATE };

/**
 * Attachments (design 1n): the composer's chips, the count beside «+ adjuntar», the drop
 * layer and the reasons a file cannot be attached. One or two words each, never a sentence,
 * never the model's. From the canvas: «Suelta para adjuntar», «Archivo del proyecto», «Error
 * pegado», «Texto · 14 líneas», «Video · no compatible», «1 adjunto». Its drop caption names
 * «imágenes o capturas», which the MVP cannot read, so it says «Archivos» alone. «Texto
 * pegado», «Archivo», the size and the reasons other than a format have no design source.
 */
const ATTACH = {
  count: (n) => (n === 1 ? '1 adjunto' : `${n} adjuntos`),
  dropTitle: 'Suelta para adjuntar',
  dropDetail: 'Archivos · hasta 20 MB cada uno',
  projectFile: 'Archivo del proyecto',
  file: 'Archivo',
  pastedError: 'Error pegado',
  pastedText: 'Texto pegado',
  text: 'Texto',
  lines: (n) => (n === 1 ? '1 línea' : `${n} líneas`),
  notSupported: 'no compatible',
  kinds: { image: 'Imagen', video: 'Video', audio: 'Audio', pdf: 'PDF', binary: 'Binario', folder: 'Carpeta' },
  tooLarge: 'Más de 20 MB',
  imageTooLarge: 'Imagen · demasiado grande',
  unreadable: 'No se puede leer',
  // A document the core could not turn into text (`tools.documents`).
  encrypted: 'Con contraseña',
  scanned: 'Escaneado · sin texto',
  corrupt: 'Archivo dañado',
  failed: 'No se pudo adjuntar',
  // An image attached while the model in use cannot see images (the core's `seen: false`).
  unseen: 'ningún modelo elegido ve imágenes',
  // The Architect's model does not see it; the roles that will.
  seenBy: (roles) => `el Arquitecto no la ve; ${roles.includes('implementer') ? 'el Implementador' : 'el Verificador'} sí`,
  list: 'Adjuntos',
  remove: (name) => `Quitar ${name}`,
};

export { ATTACH };

/**
 * The approval cards for a system package request (`approval_request` with `action:
 * "install_packages"`, `"upgrade_system"` or `"install_aur"`, `cli._window_approver`). A
 * card states what is asked, not how to answer it: a title, then one line «paquetes ·
 * gestor · origen» (a full upgrade has no packages: «gestor · origen»). Buttons and
 * shortcuts are the approval card's own (`APPROVAL_BUTTONS`, `SHORTCUT_APPROVE`).
 */
const INSTALL_COPY = {
  title: 'Instalar paquetes del sistema',
  titles: {
    install_packages: 'Instalar paquetes del sistema',
    upgrade_system: 'Actualizar el sistema',
    install_aur: 'Instalar del AUR',
  },
  // The core names the source in English («official repositories»); an unknown one is shown
  // as it came.
  sources: { 'official repositories': 'repositorios oficiales', AUR: 'AUR' },
  line: (packages, manager, source) => [packages.join(', '), manager, source].filter(Boolean).join(' · '),
};

export { INSTALL_COPY };

/**
 * The file explorer and viewer (design 1a «Explorador y visor», 1p), from the handoff's
 * «Textos fijos nuevos · Explorador», verbatim. `reveal` is the system file browser's own
 * name per platform (1p). The error lines for a name that is taken or not allowed, and the
 * notice when «Deshacer» is too late, have no design source: they say what happened, in
 * the same short form.
 */
const EXPLORER = {
  toggle: (mod) => `Explorador · ${mod}+Shift+E`,
  heading: 'Explorador',
  selecting: 'Seleccionar para adjuntar',
  newFile: 'Nuevo archivo',
  newTerminal: 'Nueva terminal',
  newFolder: 'Nueva carpeta',
  refresh: 'Actualizar',
  collapseAll: 'Contraer todo',
  filter: 'Filtrar archivos',
  noMatches: 'Sin coincidencias',
  more: (n) => `… y ${n} más`,
  defaultFile: 'sin-titulo',
  defaultFolder: 'nueva-carpeta',
  open: 'Abrir',
  openSystem: 'Abrir con la app del sistema',
  reveal: { win32: 'Mostrar en el Explorador', darwin: 'Mostrar en Finder', linux: 'Mostrar en Archivos' },
  rename: 'Renombrar',
  duplicate: 'Duplicar',
  copyPath: 'Copiar ruta',
  copyRelative: 'Copiar ruta relativa',
  attach: 'Adjuntar al mensaje',
  addToSelection: 'Agregar a la selección',
  remove: 'Eliminar',
  keys: { open: '↵', rename: 'F2', remove: { darwin: '⌘⌫', other: 'Supr' } },
  deleteTitle: 'Eliminar',
  deleteQuestion: (name) => `¿Mover «${name}» a la papelera?`,
  changedInTask: 'Modificado en esta tarea',
  moveToTrash: 'Mover a la papelera',
  cancel: 'Cancelar',
  trashed: (name) => `${name} movido a la papelera`,
  undo: 'Deshacer',
  undoLate: 'Ya está en la papelera del sistema',
  trashFailed: (name) => `No se pudo mover ${name} a la papelera`,
  pathCopied: 'Ruta copiada',
  moved: (name, dir) => `${name} movido a ${dir}`,
  intoItself: 'No se puede mover una carpeta dentro de sí misma',
  relativeCopied: 'Ruta relativa copiada',
  alreadyAttached: (name) => `${name} ya está adjunto`,
  taken: 'Ese nombre ya existe',
  badName: 'Nombre no válido',
  failed: 'No se pudo completar',
  // Selection mode (attach from the explorer).
  pick: 'Marca archivos o carpetas',
  files: (n) => (n === 1 ? '1 archivo' : `${n} archivos`),
  skipped: (n) => (n === 1 ? '1 omitido' : `${n} omitidos`),
  ofLimit: (total, limit) => `${total} de ${limit} archivos de contexto`,
  overLimit: (limit, n) => `Límite de ${limit} archivos · quita ${n}`,
  attachN: (n) => (n ? `Adjuntar ${n}` : 'Adjuntar'),
  reasons: {
    attached: 'Ya adjunto',
    tooLarge: 'Más de 20 MB',
    unsupported: 'No compatible',
    secrets: 'Contiene secretos',
    image: 'Imagen no compatible',
    empty: 'Nada que adjuntar',
  },
  folderChip: (name, n) => [`${name}/`, n === 1 ? '1 archivo' : `${n} archivos`],
  // Viewer.
  thread: 'Hilo',
  readOnly: 'Solo lectura',
  readOnlyTip: 'Solo lectura. Los cambios se piden en la conversación',
  changedStrip: (added, removed) => `Modificado en esta tarea · +${added} −${removed}`,
  seeChanges: 'Ver cambios',
  mdView: 'Vista',
  mdSource: 'Fuente',
  fit: 'Ajustar',
  hiddenValues: 'Valores ocultos',
  showValues: 'Mostrar valores',
  hideValues: 'Ocultar valores',
  cannotShow: 'No se puede mostrar este formato',
  closeTab: (name) => `Cerrar ${name}`,
  lines: (n) => (n === 1 ? '1 línea' : `${n} líneas`),
  rows: (n) => (n === 1 ? '1 fila' : `${n} filas`),
  columns: (n) => (n === 1 ? '1 columna' : `${n} columnas`),
  variables: (n) => `Variables · ${n}`,
  jsonInvalid: 'JSON no válido',
};

export { EXPLORER };

/**
 * Conexiones: the MCP servers (design 4e → Conexiones, 4f, 4g, the 1a chip), from the
 * handoff's «Textos fijos nuevos · Conexiones». Short and generic, the same for every
 * server (the person, 2026-10-24); lines that would not be true here are left out: only
 * a tool that makes changes is asked about, with no choice per server (the person,
 * 2026-10-29), there is no keychain and no
 * «Clave» field, and no service is signed into in the browser («Cuenta», «Reconectar»).
 */
const CONNECTIONS = {
  chip: (n) => (n ? `⧉ ${n} ${n === 1 ? 'conexión' : 'conexiones'}` : '⧉ Sin conexiones'),
  menuHeading: (project) => (project ? `Conexiones · ${project}` : 'Conexiones'),
  add: 'Agregar conexión…',
  manage: 'Administrar conexiones…',
  heading: 'Servidores MCP',
  live: 'Los cambios se aplican sin reiniciar.',
  status: {
    connected: 'Conectado',
    failed: 'No se pudo conectar',
    login: 'Requiere iniciar sesión',
    starting: 'Iniciando…',
    disabled: 'Desactivado',
  },
  tools: (n) => `${n} ${n === 1 ? 'herramienta' : 'herramientas'}`,
  // «Puede {acciones}»: the first two reads and the first change, by the tools' own titles.
  does: (reads, writes) => {
    const parts = reads.slice(0, 2);
    const head = parts.join(', ');
    if (!writes.length) return head ? `Puede ${head}` : '';
    return head ? `Puede ${head} y ${writes[0]}` : `Puede ${writes[0]}`;
  },
  read: 'Lectura',
  changes: 'Hace cambios',
  remove: 'Quitar',
  removed: (name) => `Servidor ${name} eliminado`,
  undo: 'Deshacer',
  retry: 'Reintentar',
  login: 'Iniciar sesión',
  waitingBrowser: 'Esperando el navegador…',
  cost: (tokens) =>
    tokens ? `Hasta ${tokens >= 1000 ? `${Number((tokens / 1000).toFixed(1))}k` : tokens} tokens por mensaje` : '',
  command: 'Comando, dirección o JSON',
  addNow: 'Agregar',
  runs: 'Ejecuta un programa en este equipo.',
  // Why it was not added, by the core's `code`.
  refused: {
    name: 'Nombre no válido',
    taken: 'Ese nombre ya existe',
    address: 'La dirección debe ser https',
    command: 'Comando no válido',
    other: 'No se pudo agregar',
  },
  needs: (names) => `Falta un valor: ${names.join(', ')}`,
  // «Importar…»: servers other apps already have, read from their files, never changed.
  importButton: 'Importar…',
  importNote: 'Se copian desactivados, con las claves que tengan.',
  importNone: 'No hay servidores en otras apps',
  importTaken: 'Agregado',
  importSets: (names) => `Usa ${names.join(', ')}`,
  // 4g: the permission card.
  permission: 'Requiere permiso',
  sentTo: (server, changes) => `Se envía a ${server}${changes ? '' : ' · No cambia nada'}`,
  showDetails: 'Ver detalles',
  hideDetails: 'Ocultar detalles',
  no: 'Rechazar',
  allow: 'Permitir',
};

export { CONNECTIONS };

// The composer's skills picker (skills-tray.js): short, generic copy that says what the
// control does, never step-by-step instructions to the person.
const SKILLS = {
  // The badge glyph on a skill chip (the attach-chip look); the «/» echoes the picker button.
  badge: '/',
  list: 'Habilidades activadas',
  menuHeading: 'Habilidades',
  // While the list has not come back yet, and when the project has none.
  loading: 'Cargando…',
  empty: 'Sin habilidades',
  // The chip and its ✕.
  chipLabel: (name) => `Habilidad ${name}`,
  remove: (name) => `Quitar ${name}`,
};

export { SKILLS };

// The composer's thinking control (thinking-control.js): how much the model thinks before it
// answers. Short, as the other composer controls.
const THINKING = {
  menuHeading: 'Razonamiento',
  button: (name) => `Razonamiento: ${name.toLowerCase()}`,
  names: { off: 'Desactivado', normal: 'Normal', long: 'Extendido', free: 'Sin límite' },
  descriptions: {
    off: 'Responde de inmediato',
    normal: 'Razona brevemente antes de responder',
    long: 'Razona más en tareas difíciles',
    free: 'Razona sin límite de tokens',
  },
};

export { THINKING };

// The composer's automatic mode (auto-mode.js): the switch under the message, and the line
// a card carries when the mode still asks (`approval_request`'s `kept_asking`, `guard.auto`).
const AUTO_MODE = {
  name: 'Modo automático',
  chip: 'Automático',
  offTitle: 'Pide permiso antes de borrar, instalar o usar herramientas que hacen cambios',
  onTitle: 'No pide permiso para borrar, instalar ni hacer cambios. Los archivos del sistema siguen protegidos',
  failed: 'No se pudo cambiar el modo',
  kept: {
    mcp_server: 'El modo automático pregunta siempre antes de agregar un servidor MCP.',
    plugin: 'El modo automático pregunta siempre antes de instalar o quitar un plugin.',
  },
};

// The plan mode's switch, beside it, and the line under a finished plan (chat.js).
const PLAN_MODE = {
  name: 'Modo plan',
  chip: 'Plan',
  offTitle: 'Lee y propone un plan, sin hacer cambios',
  onTitle: 'Solo lee y propone un plan. No cambia archivos ni ejecuta comandos',
  failed: 'No se pudo cambiar el modo',
  ready: 'El plan está listo',
  go: 'Ejecutar plan',
  goMessage: 'Adelante, haz el plan.',
};

// The project's tests at the end of a turn, the third switch.
const TESTS_MODE = {
  name: 'Pruebas al terminar',
  chip: 'Sin pruebas',
  offTitle: 'Termina sin ejecutar las pruebas del proyecto',
  onTitle: 'Si cambió código, ejecuta las pruebas del proyecto al terminar y corrige los errores',
  failed: 'No se pudo cambiar',
};

export { AUTO_MODE, PLAN_MODE, TESTS_MODE };

// Terminal tabs beside «Hilo» (viewer.js, terminals.js) and the card for a line the model
// wants to run in one (`approval_request` with `action: "run_in_terminal"`).
const TERMINAL = {
  newTab: 'Nueva terminal',
  closeTab: (title) => `Cerrar ${title}`,
  running: 'Ejecutando',
  lastCode: (code) => `Código ${code}`,
  ended: (code) => (code == null ? 'Terminada' : `Terminada · código ${code}`),
  openFailed: 'No se pudo abrir la terminal',
  runRefused: 'La terminal no aceptó el comando',
  inputRefused: 'No se pudo enviar a la terminal',
  loadFailed: 'No se pudo cargar la terminal',
  // The line a tab was opened with was not typed (`terminal_unsent`).
  unsentBusy: 'La terminal está ocupada',
  unsentNotReady: 'La terminal no estuvo lista',
  cardTitle: 'Ejecutar en la terminal',
  where: (title, cwd) => [title, cwd].filter(Boolean).join(' · '),
  allow: 'Ejecutar',
  shortcut: '↵ Ejecutar · Esc Rechazar',
};

export { TERMINAL };

// Browser tabs beside «Hilo» (viewer.js, browsers.js, browser-view.js): pages the model or
// the person opens, drawn by the main process over the pane's page area.
const BROWSER = {
  newTab: 'Nueva pestaña',
  closeTab: (title) => `Cerrar ${title}`,
  loading: 'Cargando',
  back: 'Atrás',
  forward: 'Adelante',
  reload: 'Recargar',
  stop: 'Detener',
  address: 'Dirección',
  placeholder: 'Dirección',
  navigateFailed: 'No se pudo abrir la dirección',
  // Main's `{error}` codes for the address bar; any other is `navigateFailed`.
  navigateErrors: {
    not_address: 'No es una dirección',
    not_web: 'Solo se abren direcciones http y https',
    failed: 'No se pudo abrir la dirección',
  },
  // A page that did not load: the reason by Chromium's net error code
  // (net/base/net_error_list.h, read 2026-11-05), else Chromium's own name for it.
  loadFailed: (reason) => (reason ? `No se pudo cargar la página: ${reason}` : 'No se pudo cargar la página'),
  loadReasons: {
    '-6': 'el archivo no existe',
    '-7': 'tardó demasiado',
    '-10': 'acceso denegado',
    '-20': 'bloqueada',
    '-100': 'el servidor cerró la conexión',
    '-101': 'la conexión se reinició',
    '-102': 'el servidor rechazó la conexión',
    '-105': 'no se encontró el servidor',
    '-106': 'sin conexión a internet',
    '-109': 'no se puede llegar a la dirección',
    '-118': 'la conexión tardó demasiado',
    '-137': 'no se encontró el servidor',
    '-310': 'demasiadas redirecciones',
    '-324': 'el servidor no envió nada',
  },
  certificateInvalid: 'el certificado del sitio no es válido',
};

export { BROWSER };

// Artifacts: the pages the model publishes, kept in the project and shown in their own tabs
// (gallery.js, gallery-view.js, viewer.js, and the finished `artifact` row in
// render-tool-rows.js). The page itself is drawn by the main process over the page area.
const GALLERY = {
  tab: 'Artefactos',
  count: (n) => `${n} artefacto${n === 1 ? '' : 's'}`,
  empty: 'Aún no hay artefactos',
  untitled: 'Sin título',
  kinds: { html: 'HTML', svg: 'SVG' },
  version: (n) => `v${n}`,
  latest: 'Más reciente',
  versionOption: (n, when) => (when ? `v${n} · ${when}` : `v${n}`),
  versionPicker: 'Versión',
  shared: 'Compartido',
  share: 'Compartir',
  export: 'Exportar',
  more: 'Más acciones',
  reveal: 'Mostrar en carpeta',
  remove: 'Eliminar',
  removeQuestion: '¿Eliminar este artefacto?',
  cancel: 'Cancelar',
  removeFailed: 'No se pudo eliminar',
  trashUnavailable: 'No se pudo mover a la papelera',
  open: 'Abrir',
  openTitle: (title) => `Abrir ${title}`,
  closeTab: (title) => `Cerrar ${title}`,
  close: 'Cerrar',
  gone: 'El artefacto ya no existe',
  // The share panel (the person asked to share on the local network only).
  shareScope: 'Visible en la red local',
  shareLink: 'Enlace',
  copy: 'Copiar',
  copied: 'Copiado',
  copyFailed: 'No se pudo copiar',
  stopShare: 'Dejar de compartir',
  noNetwork: 'Sin red local',
  shareFailed: 'No se pudo compartir',
  qr: 'Código QR del enlace',
  exported: 'Exportado',
  exportFailed: 'No se pudo exportar',
  revealFailed: 'No se pudo abrir la carpeta',
  // A link the page tried to open: main offers it, the window asks before it opens.
  linkNotice: (host) => `La página quiere abrir ${host}`,
  openLink: 'Abrir enlace',
  dismiss: 'Descartar',
  unresponsive: 'La página dejó de responder',
  loadFailed: 'No se pudo cargar la página',
  reload: 'Recargar',
  // Sharing over the internet (a Cloudflare Quick Tunnel; the person was asked for it on
  // 2026-12-01). The two modes of the share panel, and the badge a shared page carries.
  modes: 'Cómo compartir',
  modeLan: 'Red local',
  modeInternet: 'Internet',
  internet: 'Internet',
  netPending: 'Creando enlace…',
  netChecking: 'Comprobando…',
  netCheckFailed: 'No se pudo comprobar la página',
  netBlockedPassword: 'Tiene un campo de contraseña: no se puede compartir por internet',
  netBlockedPreconnect: 'Se conecta a otros servidores por sí sola: no se puede compartir por internet',
  netBlockedOther: 'No se puede compartir por internet',
  netChanged: 'La página cambió desde que la revisaste: revísala de nuevo',
  netFactAnyone: 'Cualquiera con el enlace puede abrirla',
  netFactCloudflare: 'Pasa por Cloudflare, que puede ver su contenido',
  netFactPinned: (n) => `Se comparte la v${n}; los cambios posteriores no`,
  netFactNoScript: 'Se muestra sin JavaScript',
  netFactStops: 'El enlace deja de funcionar al cerrar Cogito o cambiar de proyecto',
  netScripts: 'Permitir el JavaScript de la página',
  netScriptsWarn: 'Su código puede enviar a cualquier servidor lo que escriban quienes la abran y revelar su dirección',
  netScriptsRefused: 'No se permite el JavaScript de esta página',
  // Why, one line each: the core's ids for what it found in the page's files.
  netRisks: {
    webrtc: 'Usa WebRTC, que envía datos fuera de la página',
    clipboard: 'Escribe en el portapapeles',
    clickfix: 'Pide pegar órdenes en una terminal',
    frames: 'Crea marcos o contenido incrustado',
  },
  netScriptsOn: 'Se muestra con JavaScript',
  netScriptsRefusedFlash: 'No se permite el JavaScript de esa página',
  netCdnBlocked: 'No cargarán para quienes abran el enlace',
  netWarnTitle: 'Parece contener datos sensibles',
  netWarnKinds: { secret: 'Clave o token', private_key: 'Clave privada', home_path: 'Ruta personal' },
  netWarnKind: 'Dato',
  netWarnAt: (file, line) => `${file}:${line}`,
  netDuration: 'Duración',
  netHours: { 1: '1 hora', 24: '1 día' },
  netShare: 'Compartir por internet',
  netDownloadShare: (size) => (size ? `Descargar (${size}) y compartir` : 'Descargar y compartir'),
  netNeedsDownload: 'Primero descarga cloudflared, el programa de Cloudflare que abre el túnel',
  netNotAvailable: 'No está disponible en este equipo',
  netOff: 'Está desactivado en Herramientas',
  netDownloading: 'Descargando cloudflared…',
  netLive: 'Visible en internet hasta que venza, cierres Cogito o cambies de proyecto',
  netExpires: (when) => `Vence: ${when}`,
  netOpenedNone: 'Sin aperturas',
  netOpened: (n) => `Abierta ${n} ${n === 1 ? 'vez' : 'veces'}`,
  netSharing: (n) => `Compartiendo v${n}`,
  netNewer: (n) => `Hay una v${n} sin compartir`,
  netShareNewer: (n) => `Compartir v${n}`,
  netUpdateFailed: 'No se pudo actualizar el enlace',
  netUpdateBlocked: 'La nueva versión tiene un campo de contraseña y no se puede compartir por internet',
  netUpdateBlockedPreconnect: 'La nueva versión se conecta a otros servidores por sí sola y no se puede compartir por internet',
  netUpdateBlockedOther: 'La nueva versión no se puede compartir por internet',
  netNewerScriptsRefused: 'La nueva versión no puede compartirse con JavaScript',
  netNeedsAck: 'Revisar los avisos antes de compartir la nueva versión',
  netStopFailed: 'No se pudo dejar de compartir',
  netEnded: {
    expired: 'El enlace venció',
    tunnel_stopped: 'El túnel se detuvo y el enlace dejó de funcionar',
    other: 'El enlace terminó',
  },
  netShareAgain: 'Compartir de nuevo',
  netFailed: 'No se pudo compartir por internet',
  netFailedDownload: 'No se pudo descargar cloudflared',
  netFailedTooMany: 'Ya hay 5 enlaces por internet activos',
  netFailedRateLimited: 'Cloudflare no deja crear más enlaces por ahora; reintentar en unos minutos',
  netNotReady: 'El enlace puede tardar un momento en abrir',
  netFailedVersion: 'Esa versión ya no existe',
  netFailedUnavailable: 'Compartir por internet no está disponible',
  netFailedComputer: 'Compartir por internet está desactivado mientras se controla el escritorio',
  netTechnical: 'Detalle técnico',
  netRetry: 'Reintentar',
};

export { GALLERY };

// ---------------------------------------------------------------------------
// Sessions (design «Sesiones», 2026-12-02, the canvas' Ventana and Sesiones-Estados): the
// project's conversations in the sidebar, beside «Archivos».
// ---------------------------------------------------------------------------
const SESSIONS = {
  sidebar: 'Barra lateral',
  toggle: 'Mostrar u ocultar la barra lateral',
  tabSessions: 'Sesiones',
  tabFiles: 'Archivos',
  list: 'Sesiones del proyecto',
  search: 'Buscar',
  searchLabel: 'Buscar sesión',
  newButton: 'Nueva',
  newSession: 'Nueva sesión',
  newTitle: (mod) => `Nueva sesión · ${mod}+N`,
  // A conversation with no message yet has no title of its own.
  untitled: 'Nueva sesión',
  groups: { today: 'Hoy', yesterday: 'Ayer', week: 'Esta semana', older: 'Antes' },
  // A row's second line, by its status (the canvas' meta lines).
  working: 'En curso',
  ask: 'Requiere respuesta',
  error: 'Se detuvo con un error',
  done: (ago) => `Terminó · ${ago}`,
  justNow: 'ahora',
  minutesAgo: (n) => `hace ${n} min`,
  hoursAgo: (n) => `hace ${n} h`,
  yesterdayAt: (time) => `ayer, ${time}`,
  dayAt: (day, time) => `${day}, ${time}`,
  weekdays: ['dom', 'lun', 'mar', 'mié', 'jue', 'vie', 'sáb'],
  months: ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sept', 'oct', 'nov', 'dic'],
  more: (title) => `Más acciones: ${title}`,
  rename: 'Renombrar',
  archive: 'Archivar',
  renameLabel: 'Nombre de la sesión',
  archived: (n) => `Archivadas · ${n}`,
  archivedHeading: 'Archivadas',
  back: 'Volver a las sesiones',
  restore: 'Restaurar',
  restoreLabel: (title) => `Restaurar ${title}`,
  empty: 'No hay sesiones',
  noArchived: 'No hay sesiones archivadas',
  noResults: 'Sin resultados',
  // Marking several: «Seleccionar» in a row's menu, Ctrl or Shift and a click.
  select: 'Seleccionar',
  picked: (n) => (n === 1 ? '1 seleccionada' : `${n} seleccionadas`),
  archiveTitle: (n) => (n === 1 ? 'Archivar sesión' : `Archivar ${n} sesiones`),
  // Those with a turn under way; 'ask' is one held on a question, a permission or a budget card.
  archiveBody: (busy) =>
    busy.length > 1
      ? `${busy.length} sesiones siguen en curso.`
      : busy[0].status === 'ask' ? `«${busy[0].title}» requiere respuesta.` : `«${busy[0].title}» sigue en curso.`,
  archiveGo: 'Detener y archivar',
  cancel: 'Cancelar',
  // Said once, on the status line, when the core refused.
  newFailed: 'No se pudo crear la sesión',
  openFailed: 'No se pudo abrir la sesión',
  busyElsewhere: 'Otro programa está usando esta sesión',
  renameFailed: 'No se pudo renombrar la sesión',
  archiveFailed: (n) => (n === 1 ? 'No se pudo archivar la sesión' : `No se pudieron archivar ${n} sesiones`),
  restoreFailed: 'No se pudo restaurar la sesión',
  archivedDone: (rows) => (rows.length === 1 ? `Archivada: ${rows[0].title}` : `${rows.length} archivadas`),
  delete: 'Eliminar',
  deleteLabel: (title) => `Eliminar ${title}`,
  deleteTitle: (n) => (n === 1 ? 'Eliminar sesión' : `Eliminar ${n} sesiones`),
  deleteGo: 'Detener y eliminar',
  deleteFailed: (n) => (n === 1 ? 'No se pudo eliminar la sesión' : `No se pudieron eliminar ${n} sesiones`),
  // At the foot of the list while it can still be undone; after that nothing of it is kept.
  deletedDone: (rows) => (rows.length === 1 ? `Eliminada: ${rows[0].title}` : `${rows.length} eliminadas`),
  undo: 'Deshacer',
  undoFailed: 'Ya no se pudo recuperar la sesión',
  // Open sessions of other projects that still work, wait or ended unseen.
  elsewhere: 'Otros proyectos',
  elsewhereRow: (project, title) => (project ? `${project} · ${title}` : title),
  // A notification or a row of «Otros proyectos» could not open that project.
  showFailed: 'No se pudo abrir esa sesión',
  // «Terminó», with no time when main did not see when.
  ended: 'Terminó',
  // The title bar (design: «COGITO — demo · Arregla la prueba que falla»).
  windowTitle: (project, title) => {
    if (!project) return 'Cogito';
    return title ? `${title} · ${project} · Cogito` : `${project} · Cogito`;
  },
};

export { SESSIONS };
