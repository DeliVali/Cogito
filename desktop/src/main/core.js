'use strict';

/**
 * The core process, and the only thing in this application that holds its token.
 *
 * `cogito serve` prints one JSON line ({"port": n, "token": "..."}) and then serves.
 * After that it is plain HTTP on loopback, plus a server-sent event stream. The stream is
 * read here, not in the renderer, because EventSource cannot set an Authorization header,
 * so the renderer would need the token in page scripts. Reading it here keeps the token in
 * the main process, out of reach of page content, and the renderer gets parsed events.
 */

const { execFile, spawn, spawnSync } = require('node:child_process');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');
const readline = require('node:readline');

/** How long to wait for the readiness line. The first start loads a model. */
const STARTUP_TIMEOUT_MS = 300_000;

/** How long the bundled interpreter alone may take to start. Far below
 * STARTUP_TIMEOUT_MS, so an interpreter macOS blocks is not taken for a model loading. */
const PROBE_TIMEOUT_MS = 30_000;
/** A development `uv sync` may download a changed dependency. */
const SYNC_TIMEOUT_MS = 300_000;

/** How long opening a project (`POST /sessions`) may take before the window is told it
 * failed. A stalled graph store once held it for minutes with no answer at all. */
const OPEN_TIMEOUT_MS = 90_000;
/** How long a stopped core has to shut down on its own (close its sessions, stop the model
 * server) before its whole process group is killed. A core that hangs on the way out
 * would otherwise keep the model in memory with nothing left to stop it. */
const STOP_GRACE_MS = 15_000;
// An internet share waits for cloudflared's tunnel (up to 60 s in the core, then its
// readiness check), so its request gets longer than any other (TUNNEL.md, section 6).
const PUBLIC_SHARE_TIMEOUT_MS = 90_000;
// Stopping every internet share stops the tunnel (terminate, 3 s, kill in the core); a
// project switch waits for it no longer than this.
const STOP_SHARES_TIMEOUT_MS = 10_000;

/** A check's digest as an internet share sends it: sha256 as 64 lowercase hex characters. */
const isSnapshot = (value) => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);

/** -I: no PYTHON* variables, user site or current directory on sys.path, so nothing on
 * this machine can shadow the bundled packages. -B: never write bytecode into the app (a
 * signed macOS bundle, a read-only AppImage mount). */
const PYTHON_FLAGS = ['-I', '-B'];

/** In a development checkout, `uv run --project` finds `cogito` from source: three levels
 * up from `desktop/src/main` is the repository root. Used only when not packaged (see
 * `resolveCoreLaunch`). */
const DEV_PROJECT_ROOT = path.resolve(__dirname, '..', '..', '..');

/**
 * Where the bundled interpreter sits under an app's resources directory, as
 * packaging/bundle-core.py lays it out. One definition, shared with packaging/after-pack.js
 * (which joins it with the build host's path rules) and packaging/core-check.js.
 */
function bundledInterpreterSegments(platform = process.platform) {
  return platform === 'win32' ? ['core', 'python', 'python.exe'] : ['core', 'python', 'bin', 'python3.12'];
}

/** The bundled interpreter's path for `platform`, in that platform's path syntax. */
function bundledInterpreter(resourcesPath, platform = process.platform) {
  if (typeof resourcesPath !== 'string' || !resourcesPath) throw new Error('no resources directory');
  const paths = platform === 'win32' ? path.win32 : path.posix;
  return paths.join(resourcesPath, ...bundledInterpreterSegments(platform));
}

/**
 * How to spawn the core. A pure function, so both values of `app.isPackaged` can be unit
 * tested without a packaged build.
 *
 * Not packaged: `uv run --project` against this checkout. A packaged build has no
 * checkout (`__dirname` is inside `resources/app.asar`), so it runs the Python it ships in
 * `resources/core/python` with `-m cogito.cli`. Never a `cogito` from PATH: that is another
 * version at best, and on the .deb `/usr/bin/cogito` is this app itself
 * (`linux.executableName`). `probe` is a short run of the interpreter alone, which `Core`
 * makes before the first `serve`.
 *
 * `env.COGITO_CORE_ROOT`, when set, switches even a packaged build to `uv run --project
 * <that path>`, so a machine with its own Cogito checkout can use it without a code change.
 */
function resolveCoreLaunch({
  port,
  isPackaged = false,
  env = process.env,
  resourcesPath = process.resourcesPath,
  platform = process.platform,
  exists = fs.existsSync,
} = {}) {
  const launch = resolveCliLaunch(['serve', '--port', String(port)], { isPackaged, env, resourcesPath, platform });
  const { command } = launch;
  if (command === 'uv') {
    // `uv run` waits on the core for as long as it runs: one more process holding 42-59 MB
    // that does nothing (measured 2026-12-12, cogito-lab research/2026-12-12-rust-port).
    // So the project is synced first with `uv sync --inexact`, which is what `uv run` does
    // before it starts a command ("the minimum necessary changes", `uv run --help`), and
    // the core then runs on the project's own interpreter. `uvRun` is the old launch, used
    // when the sync fails.
    const python = projectInterpreter(launch.cwd, env, platform);
    if (python && exists(python)) {
      return {
        command: python,
        args: ['-m', 'cogito.cli', ...launch.args.slice(launch.args.indexOf('cogito') + 1)],
        cwd: launch.cwd,
        probe: null,
        sync: { command: 'uv', args: ['sync', '--project', launch.cwd, '--inexact', '--quiet'], cwd: launch.cwd },
        uvRun: { ...launch, probe: null },
      };
    }
  }
  return isPackaged && command !== 'uv'
    ? { ...launch, probe: { command, args: [...PYTHON_FLAGS, '-c', ''], timeoutMs: PROBE_TIMEOUT_MS } }
    : { ...launch, probe: null };
}

/** The interpreter of a uv project's environment: `UV_PROJECT_ENVIRONMENT` when set
 * (relative to the project), else `.venv`. */
function projectInterpreter(root, env = process.env, platform = process.platform) {
  if (typeof root !== 'string' || !root) return null;
  const paths = platform === 'win32' ? path.win32 : path.posix;
  const chosen = typeof env.UV_PROJECT_ENVIRONMENT === 'string' ? env.UV_PROJECT_ENVIRONMENT.trim() : '';
  const venv = chosen ? paths.resolve(root, chosen) : paths.join(root, '.venv');
  return platform === 'win32' ? paths.join(venv, 'Scripts', 'python.exe') : paths.join(venv, 'bin', 'python');
}

/** `uv sync` before a development core starts. Resolves true when it exited 0. */
function syncProject({ command, args, cwd }, timeoutMs = SYNC_TIMEOUT_MS) {
  return new Promise((resolve) => {
    execFile(command, args, { cwd, timeout: timeoutMs, windowsHide: true }, (error, _stdout, stderr) => {
      if (error) {
        const tail = String(stderr || error.message || '').trim().split('\n').slice(-3).join('\n');
        console.warn(`[core] uv sync failed, starting through uv run: ${tail}`);
      }
      resolve(!error);
    });
  });
}

/**
 * How to run any `cogito` subcommand (`cliArgs`, e.g. `['graph', 'up', '--json']`) the way
 * `resolveCoreLaunch` runs `serve`: the same interpreter, the same rules, one place that
 * knows them. Returns `{command, args, cwd}`.
 */
function resolveCliLaunch(
  cliArgs,
  { isPackaged = false, env = process.env, resourcesPath = process.resourcesPath, platform = process.platform } = {},
) {
  const override = typeof env.COGITO_CORE_ROOT === 'string' ? env.COGITO_CORE_ROOT.trim() : '';
  if (override || !isPackaged) {
    const root = override || DEV_PROJECT_ROOT;
    return {
      command: 'uv',
      args: ['run', '--project', root, 'cogito', ...cliArgs],
      cwd: root,
    };
  }
  return {
    command: bundledInterpreter(resourcesPath, platform),
    args: [...PYTHON_FLAGS, '-m', 'cogito.cli', ...cliArgs],
    cwd: undefined,
  };
}

/**
 * Run the bundled interpreter alone, once, before the first `serve`. Resolves when it
 * exits 0. Rejects with a message the person can act on when the file is missing, when it
 * has not exited within `timeoutMs` (macOS can hold an unapproved binary), or when it
 * fails.
 */
function probeInterpreter({ command, args, timeoutMs = PROBE_TIMEOUT_MS }) {
  if (!fs.existsSync(command)) {
    return Promise.reject(new Error(`the bundled core is missing (${command}); reinstall COGITO`));
  }
  return new Promise((resolve, reject) => {
    execFile(command, args, { timeout: timeoutMs, killSignal: 'SIGKILL', windowsHide: true }, (error, _stdout, stderr) => {
      if (!error) {
        resolve();
        return;
      }
      if (error.killed) {
        reject(
          new Error(
            `the bundled core's Python did not start within ${timeoutMs / 1000} s (${command}). ` +
              'On macOS, open COGITO from /Applications once with "Open Anyway".',
          ),
        );
        return;
      }
      const tail = String(stderr || '').trim().split('\n').slice(-5).join('\n');
      // A signal we did not send: macOS kills a binary whose signature it refuses with
      // SIGKILL, and Node's own message for that names no reason.
      const status =
        typeof error.code === 'number'
          ? `exit ${error.code}`
          : error.signal
            ? `killed by ${error.signal}`
            : error.code || error.message;
      reject(new Error(`the bundled core's Python failed to start (${command}, ${status})${tail ? `: ${tail}` : ''}`));
    });
  });
}

/**
 * Whether the bundled core starts and is `version`: `<python> -I -B -m cogito.cli
 * --version` exits 0 and prints exactly `cogito, version <version>`. The macOS update
 * self-test calls it, so a new bundle whose core is broken is rolled back.
 */
function bundledCoreReports(
  version,
  { resourcesPath = process.resourcesPath, platform = process.platform, timeoutMs = PROBE_TIMEOUT_MS, run = spawnSync } = {},
) {
  let python;
  try {
    python = bundledInterpreter(resourcesPath, platform);
  } catch {
    return false;
  }
  const result = run(python, [...PYTHON_FLAGS, '-m', 'cogito.cli', '--version'], {
    encoding: 'utf8',
    timeout: timeoutMs,
    killSignal: 'SIGKILL',
    windowsHide: true,
  });
  if (!result || result.error || result.status !== 0) return false;
  return String(result.stdout).trim() === `cogito, version ${version}`;
}

/** A free loopback port chosen by the OS. A fixed port broke the real app (2026-09-29): a
 * core left over from an earlier run held 8765, every later core failed to bind it, and the
 * window waited forever. The small race between closing this probe and the core binding is
 * the usual get-port trade-off; the app uses the port the core announces. */
function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.unref();
    probe.on('error', reject);
    probe.listen(0, '127.0.0.1', () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

/** Whether a loopback `port` accepts a TCP connection within `timeoutMs`, tried every
 * 25 ms. Stops early when `abandoned()` is true (the process went away). */
async function acceptsConnections(port, timeoutMs, abandoned = () => false) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline && !abandoned()) {
    const connected = await new Promise((resolve) => {
      const socket = net.connect({ host: '127.0.0.1', port });
      socket.once('connect', () => {
        socket.destroy();
        resolve(true);
      });
      socket.once('error', () => resolve(false));
    });
    if (connected) return true;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  return false;
}

/** The core's answer when the context store (Neo4j) is down: 503 `graph unavailable`. A
 * rewind finds its files there, so none ran. The window shows it as a line, not an error. */
function isGraphDown(error) {
  return Boolean(error) && error.status === 503 && Boolean(error.payload) && error.payload.error === 'graph unavailable';
}

/**
 * Besides being the HTTP client, a `Core` reports its process's lifecycle to its
 * supervisor (supervisor.js) as events:
 *
 * - `'exit'`, `{code, signal, ready, intentional}`: the process ended. `ready` means it had
 *   announced itself (an earlier exit already rejected `start()`). `intentional` means
 *   `stop()` ended it.
 * - `'stop'`: `stop()` was called, whether or not a process was running. A stop is what
 *   the person asked for (a quit, a project switch) and cancels any pending restart.
 */
class Core extends EventEmitter {
  /** The processes `stop()` ended, so their exit is reported as asked for. */
  #stopped = new WeakSet();
  /** How many times `stop()` has been called, so a start that began before a stop never
   * spawns after it. */
  #stops = 0;
  /** Where a packaged build's core lives, and how long its interpreter may take. */
  #resourcesPath;
  #probeTimeoutMs;
  #openTimeoutMs;
  /** The bundled interpreter has started once in this run: a restart skips the probe. */
  #probed = false;
  /** A development run's `uv sync`: null until it ran, then whether it worked. */
  #synced = null;
  /** The composer's mode requests still on their way, by `mode:session`, which a turn
   * waits for. */
  #modeSent = new Map();
  #selected = '';
  /** Who waits for a session to be selected (`#whenSelected`). */
  #waiting = [];

  constructor({
    resourcesPath = process.resourcesPath,
    probeTimeoutMs = PROBE_TIMEOUT_MS,
    openTimeoutMs = OPEN_TIMEOUT_MS,
  } = {}) {
    super();
    this.#resourcesPath = resourcesPath;
    this.#probeTimeoutMs = probeTimeoutMs;
    this.#openTimeoutMs = openTimeoutMs;
    this.process = null;
    this.port = 0;
    this.token = '';
    this.model = '';
    /** The window sessions open in this core: id -> `{root, conversation, title, stream}`,
     * `stream` the AbortController of its event stream. Several conversations of one
     * project can be open at once; `selected` is the one the window shows. */
    this.sessions = new Map();
    this.selected = '';
    this.streamController = null;
    this.starting = null;
  }

  /** The selected window session: every session-scoped call without its own id uses it. */
  get sessionId() {
    return this.selected;
  }

  set sessionId(value) {
    this.selected = typeof value === 'string' ? value : '';
  }

  get selected() {
    return this.#selected;
  }

  set selected(sid) {
    this.#selected = sid;
    if (!sid) return;
    for (const waiting of this.#waiting.splice(0)) waiting(sid);
  }

  /** The selected session, waited for while the first one of a project is still opening: the
   * composer takes a message before the core has answered (30 s on a slow machine), and one
   * sent then went to `/sessions//turns` and was lost. */
  #whenSelected() {
    if (this.#selected) return Promise.resolve(this.#selected);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.#waiting = this.#waiting.filter((entry) => entry !== opened);
        reject(new Error('no session opened'));
      }, this.#openTimeoutMs);
      const opened = (sid) => {
        clearTimeout(timer);
        resolve(sid);
      };
      this.#waiting.push(opened);
    });
  }

  /** `sid`, or the selected session when none is given. */
  #sid(sid) {
    return typeof sid === 'string' && sid ? sid : this.selected;
  }

  /** Whether `sid` is a window session this client opened and has not closed. */
  isOpen(sid) {
    return typeof sid === 'string' && this.sessions.has(sid);
  }

  /** Make `sid` the selected session. False when it is not open here. */
  select(sid) {
    if (!this.isOpen(sid)) return false;
    this.selected = sid;
    return true;
  }

  /** Forget every window session without asking the core: after it died, their ids mean
   * nothing to the next one. Their streams stop. */
  forgetSessions() {
    for (const entry of this.sessions.values()) entry.stream?.abort();
    this.sessions.clear();
    this.selected = '';
  }

  /** The open window sessions, in the order they were opened: `[{id, root, conversation, title}]`. */
  openSessions() {
    return [...this.sessions].map(([id, entry]) => ({
      id,
      root: entry.root,
      conversation: entry.conversation,
      title: entry.title,
    }));
  }

  get address() {
    return `http://127.0.0.1:${this.port}`;
  }

  /** Spawn the core and resolve once it has announced its port and token. `isPackaged`
   * (`app.isPackaged`) picks the launch command (`resolveCoreLaunch`). A packaged build
   * probes its interpreter first, once per run. */
  async start({ port, isPackaged = false } = {}) {
    // Already running: give the same answer a fresh start gives, model included. Without
    // the model, the header showed «modelo desconocido» after the core was started just to
    // list projects. A start in flight is checked first: until it is ready, `this.process`
    // exists but `this.port` and `this.model` are not known.
    if (this.starting) return this.starting;
    if (this.process) return { port: this.port, model: this.model };
    // Claimed before the first await, so two callers racing here share one core.
    const stops = this.#stops;
    const pending = (async () => {
      const chosen = port ?? (await freePort());
      // A stop while the port was being chosen (a quit, a project switch) ends this start.
      // It must not leave behind a core that nothing will stop.
      if (this.#stops !== stops) throw new Error('the core was stopped before it started');
      let launch = resolveCoreLaunch({ port: chosen, isPackaged, resourcesPath: this.#resourcesPath });
      if (launch.sync) {
        // Once per run, as `uv run` synced at every start; a restart reuses the result.
        if (this.#synced === null) this.#synced = await syncProject(launch.sync);
        if (!this.#synced) launch = launch.uvRun;
        if (this.#stops !== stops) throw new Error('the core was stopped before it started');
      }
      if (!launch.probe || this.#probed) return this.spawnCore({ port: chosen, isPackaged, launch });
      // Beside the core, not before it: a start that works does not wait for the check, and
      // one that does not still says why in the check's words.
      const probe = probeInterpreter({ ...launch.probe, timeoutMs: this.#probeTimeoutMs });
      const core = this.spawnCore({ port: chosen, isPackaged, launch });
      core.catch(() => {});
      const child = this.process;
      try {
        await probe;
      } catch (error) {
        if (this.process === child) this.process = null;
        this.#stopped.add(child);
        try {
          child.kill('SIGKILL');
        } catch {}
        throw error;
      }
      this.#probed = true;
      return core;
    })();
    this.starting = pending;
    try {
      return await pending;
    } finally {
      // Only clear our own: a stop clears `starting`, and a later start may have set a new one.
      if (this.starting === pending) this.starting = null;
    }
  }

  spawnCore({ port, isPackaged, launch = resolveCoreLaunch({ port, isPackaged, resourcesPath: this.#resourcesPath }) }) {
    // Through the public CLI, never package internals: the app uses the same interface the
    // benchmarks drive, so there is one surface to keep working.
    const child = spawn(launch.command, launch.args, {
      cwd: launch.cwd,
      stdio: ['ignore', 'pipe', 'pipe'],
      // Its own process group, so stop() reaches the core behind `uv run` and not only uv.
      detached: true,
      // On Windows, `detached` would otherwise open a console window for the core.
      windowsHide: true,
      // The core watches this PID and shuts down when it is gone, so an app that is killed
      // or crashes does not leave a core holding a port and a model.
      env: { ...process.env, COGITO_PARENT_PID: String(process.pid) },
    });
    this.process = child;
    let ready = false;

    child.stderr.on('data', (chunk) => {
      // The core logs phases and warnings here. Kept visible: a silent core that failed to
      // find a model looks just like one still loading it.
      process.stderr.write(`[core] ${chunk}`);
    });

    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        reject(new Error(`the core did not announce itself within ${STARTUP_TIMEOUT_MS} ms`));
      }, STARTUP_TIMEOUT_MS);

      const lines = readline.createInterface({ input: child.stdout });
      lines.on('line', (line) => {
        let announced;
        try {
          announced = JSON.parse(line);
        } catch {
          return; // Not the readiness line; the core may print other things first.
        }
        if (typeof announced.port !== 'number' || typeof announced.token !== 'string') return;
        lines.close();
        // Keep reading stdout. Closing the reader pauses it, and a core whose stdout is not
        // read blocks on its next write once the pipe fills: its event loop stops, and so
        // does the event stream (real app, 2026-10-29: «event stream: terminated»).
        child.stdout.on('data', (chunk) => process.stderr.write(`[core] ${chunk}`));
        child.stdout.resume();
        // Ready means accepting connections. `cogito serve` now binds before it prints this
        // line (cli.py `serve`), but a core that announced before binding made the first
        // request hit a closed port (real app, 2026-09-30: "fetch failed" on `openSession`).
        acceptsConnections(announced.port, STARTUP_TIMEOUT_MS, () => this.process !== child).then((accepting) => {
          clearTimeout(timer);
          // Stopped between spawning and announcing: do not use its port.
          if (this.process !== child) {
            reject(new Error('the core was stopped before it was ready'));
            return;
          }
          if (!accepting) {
            reject(new Error(`the core announced port ${announced.port} but never accepted a connection on it`));
            return;
          }
          ready = true;
          this.port = announced.port;
          this.token = announced.token;
          this.model = announced.model || '';
          resolve({ port: this.port, model: this.model });
        });
      });

      child.on('exit', (code, signal) => {
        clearTimeout(timer);
        // Only clear our own slot: after a stop and a fresh start, `this.process` is already
        // the next core, and this late exit must not orphan it.
        if (this.process === child) this.process = null;
        this.emit('exit', { code, signal, ready, intentional: this.#stopped.has(child) });
        if (ready) return;
        const error = new Error(`the core exited with code ${code} before it was ready`);
        error.exitCode = code;
        error.signal = signal;
        reject(error);
      });

      // A command that cannot be launched (`uv` not on PATH in development, a bundled
      // interpreter removed after the probe) does not exit, it emits 'error'. Unhandled,
      // Node throws on it and takes the whole app down instead of rejecting this promise.
      child.on('error', (error) => {
        clearTimeout(timer);
        if (this.process === child) this.process = null;
        reject(new Error(`could not start "${launch.command}": ${error.message}`));
      });
    });
  }

  /** `timeoutMs`: give up after that long with an error whose `code` is 'timeout'. */
  async #request(method, route, body, { timeoutMs } = {}) {
    let response;
    let text;
    try {
      response = await fetch(`${this.address}${route}`, {
        method,
        headers: {
          Authorization: `Bearer ${this.token}`,
          'Content-Type': 'application/json',
        },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: timeoutMs ? AbortSignal.timeout(timeoutMs) : undefined,
      });
      text = await response.text();
    } catch (cause) {
      if (cause && cause.name === 'TimeoutError') {
        const error = new Error(`${route} did not answer within ${timeoutMs} ms`);
        error.code = 'timeout';
        throw error;
      }
      throw cause;
    }
    let payload = {};
    let parsed = true;
    try {
      payload = text ? JSON.parse(text) : {};
    } catch {
      // A body that is not JSON (Starlette's text/plain «Internal Server Error»). Its
      // status says more than a SyntaxError about its first character.
      parsed = false;
      payload = {};
    }
    if (!response.ok) {
      const error = new Error(payload.error || payload.detail || `${route} answered ${response.status}`);
      // `steer()` uses these to tell "no turn running" (409: fall back to a plain turn)
      // from other failures without parsing the message. `rewind()` reads `payload` for its
      // own 409, a conflict whose body has the dry run's {files, conflicts, commit_after}.
      error.status = response.status;
      error.payload = payload;
      if (typeof payload.code === 'string') error.code = payload.code;
      throw error;
    }
    if (!parsed) throw new Error(`${route} answered ${response.status} with a body that is not JSON`);
    return payload;
  }

  /**
   * Open a window session on `projectRoot` and select it (`select: false` leaves the
   * selection alone). Without `conversation` the body is `{project_root}` as before and the
   * core continues the project's latest conversation; `'new'` starts a new one, a root id
   * continues that conversation. A refusal (409 `already_open` with the holder's `id`, 404
   * `no_conversation`, 409 `busy_elsewhere`) is thrown with `code` and `payload`.
   */
  async openSession(projectRoot, { conversation = null, select = true } = {}) {
    const body = { project_root: projectRoot };
    if (typeof conversation === 'string' && conversation) body.conversation = conversation;
    const answer = await this.#request('POST', '/sessions', body, { timeoutMs: this.#openTimeoutMs });
    const { id } = answer;
    this.sessions.set(id, {
      root: projectRoot,
      conversation: typeof answer.conversation === 'string' ? answer.conversation : null,
      title: typeof answer.title === 'string' ? answer.title : '',
      stream: null,
    });
    if (select) this.selected = id;
    return id;
  }

  /**
   * Close one window session (`DELETE /sessions/{id}`): its stream stops and its running
   * turn, if any, is cancelled by the core. The conversation stays in the project. A session
   * the core no longer has is closed here all the same.
   */
  async closeSession(sid) {
    const entry = this.sessions.get(sid);
    if (entry && entry.stream) entry.stream.abort();
    this.sessions.delete(sid);
    if (this.selected === sid) this.selected = '';
    try {
      await this.#request('DELETE', `/sessions/${encodeURIComponent(sid)}`);
    } catch (error) {
      if (error.status !== 404) throw error;
    }
  }

  /** The project's conversations (`GET /projects/conversations`), newest first: the archived
   * ones with `archived`, the others without. */
  listConversations(projectRoot, { archived = false } = {}) {
    const query = new URLSearchParams({ project_root: projectRoot, archived: archived ? '1' : '0' });
    return this.#request('GET', `/projects/conversations?${query}`);
  }

  /** «Eliminar» (`DELETE /projects/conversations/{root}`): out of every list at once, and
   * erased for good a moment later unless `updateConversation(…, {deleted: false})` comes. */
  deleteConversation(projectRoot, conversationId) {
    const query = new URLSearchParams({ project_root: projectRoot });
    return this.#request('DELETE', `/projects/conversations/${encodeURIComponent(conversationId)}?${query}`);
  }

  /** The person's title (`''` clears it) or the archived flag of one conversation (`PUT
   * /projects/conversations/{root}`). Answers the Conversation; a refusal is thrown. */
  updateConversation(projectRoot, conversationId, { title, archived, deleted } = {}) {
    const body = { project_root: projectRoot };
    if (deleted === false) body.deleted = false;
    if (typeof title === 'string') body.title = title;
    if (typeof archived === 'boolean') body.archived = archived;
    return this.#request('PUT', `/projects/conversations/${encodeURIComponent(conversationId)}`, body);
  }

  /** Every window session the core holds (`GET /sessions`). */
  windowSessions() {
    return this.#request('GET', '/sessions');
  }

  /** Recently opened projects (`GET /settings/projects`, design 1f), newest first, each
   * `{path, name, last_opened, missing}`. Opening one (`openSession`) records it. */
  listProjects() {
    return this.#request('GET', '/settings/projects');
  }

  /** Record a project the window shows again on a session still open as the most recent
   * (`POST /settings/projects`): no `openSession` did. */
  touchProject(projectRoot) {
    return this.#request('POST', '/settings/projects', { path: projectRoot });
  }

  /** "Quitar de la lista" for a project whose folder no longer exists
   * (`DELETE /settings/projects`). Leaves the project's history alone. */
  forgetProject(projectRoot) {
    return this.#request('DELETE', '/settings/projects', { path: projectRoot });
  }

  /** The model catalog (`GET /models`), for the picker. */
  models() {
    return this.#request('GET', '/models');
  }

  /**
   * The model picker: serve `modelId` from now on (`POST /sessions/{id}/model`). Can take as
   * long as loading a local model. A refusal (409 while a turn runs, 422 when the model could
   * not start) is thrown with the core's body on `payload`. With no session (a failed
   * start opened no project) it is the same switch through `POST /connect/activate`.
   */
  switchModel(modelId) {
    if (!this.sessionId) return this.connectActivate(modelId);
    return this.#request('POST', `/sessions/${this.sessionId}/model`, { model_id: modelId });
  }

  /** The welcome (design 1d-1e, `GET /settings/welcome`): `{name, done, model, working}`. */
  welcome() {
    return this.#request('GET', '/settings/welcome');
  }

  /** Save the welcome's name, its done flag, or both (`PUT /settings/welcome`). */
  setWelcome(values) {
    return this.#request('PUT', '/settings/welcome', values);
  }

  /** The services the connection screen offers, with the links only this process opens
   * (`GET /connect/providers`). */
  connectProviders() {
    return this.#request('GET', '/connect/providers');
  }

  /** Test an API service: fetch its real model list with the key (`POST
   * /connect/api/models`). A refused key answers `{ok: false, failure}` and does not throw.
   * The key goes only in this request's body and is not kept here. */
  connectApiModels(body) {
    return this.#request('POST', '/connect/api/models', body);
  }

  /** Read a Cogito Motoris install without running it (`POST /connect/motoris/install`):
   * `{ok, checkout, config, model, ctx}`, or `{ok: false, failure}`. */
  connectMotorisInstall(body) {
    return this.#request('POST', '/connect/motoris/install', body);
  }

  /** Ask a running Cogito Motoris for its models (`POST /connect/motoris/running`): `{ok,
   * models}`, or `{ok: false, failure}`. A key goes only in this request's body. */
  connectMotorisRunning(body) {
    return this.#request('POST', '/connect/motoris/running', body);
  }

  /** Serve a catalog model without a session (`POST /connect/activate`): «Reintentar» on a
   * model the core could not start with, or whose activation was refused. A refusal is
   * thrown with its body on `payload`. */
  connectActivate(modelId) {
    return this.#request('POST', '/connect/activate', { model_id: modelId });
  }

  /** The services connected with a key (`GET /services`), and what is done with one. A key
   * goes only in the body that names it and is not kept here. */
  services() {
    return this.#request('GET', '/services');
  }

  /** The model servers running on this computer, and adding one of their models. */
  localServers() {
    return this.#request('GET', '/services/local');
  }

  addLocalModel(baseUrl, model) {
    return this.#request('POST', '/services/local', { base_url: baseUrl, model });
  }

  detectKey(key) {
    return this.#request('POST', '/services/detect', { key });
  }

  connectService(body) {
    return this.#request('POST', '/services', body);
  }

  serviceModels(id) {
    return this.#request('GET', `/services/${encodeURIComponent(id)}/models`);
  }

  addServiceModel(id, model) {
    return this.#request('POST', `/services/${encodeURIComponent(id)}/models`, { model });
  }

  removeModel(entryId) {
    return this.#request('DELETE', `/services/models/${encodeURIComponent(entryId)}`);
  }

  disconnectService(id) {
    return this.#request('DELETE', `/services/${encodeURIComponent(id)}`);
  }

  /** Add the tested model to the catalog, and serve it when `activate` is set (`POST
   * /connect/save`). A refusal (400) is thrown with its body on `payload`. */
  connectSave(body) {
    return this.#request('POST', '/connect/save', body);
  }

  /** The composer's commands that ask the core: `/compact`, `/context`, `/btw`, `/diff`. */
  compact() {
    return this.#request('POST', `/sessions/${this.sessionId}/compact`, {});
  }

  contextParts() {
    return this.#request('GET', `/sessions/${this.sessionId}/context`);
  }

  aside(id, question) {
    return this.#request('POST', `/sessions/${this.sessionId}/aside`, { id, question });
  }

  workingChanges() {
    return this.#request('GET', `/sessions/${this.sessionId}/changes`);
  }

  /** The roles (`server/roles.py`): the places and their models, `/audit`, the commit of what
   * was approved, and how the next turn goes (`/goal`, `/research`, `/build`). */
  roles() {
    return this.#request('GET', '/roles');
  }

  assignRole(place, model) {
    return this.#request('PUT', '/roles', { place, model });
  }

  mediaModels(kind) {
    return this.#request('GET', `/roles/media/${encodeURIComponent(kind)}`);
  }

  roleVoice() {
    return this.#request('GET', '/roles/voice');
  }

  chooseVoice(voice, speed) {
    return this.#request('PUT', '/roles/voice', { voice, speed });
  }

  letTalk(on) {
    return this.#request('PUT', '/roles/voice', { talk: Boolean(on) });
  }

  /** What the window's speakers or microphone gave, for the call waiting on it. */
  answerVoice(sessionId, id, body) {
    return this.#request('POST', `/sessions/${encodeURIComponent(sessionId)}/voice/answers/${encodeURIComponent(id)}`, body);
  }

  sampleVoice(voice, speed) {
    return this.#request('POST', '/roles/voice/sample', { voice, speed });
  }

  auditChanges() {
    return this.#request('POST', `/sessions/${this.sessionId}/audit`, {});
  }

  commitApproved(message) {
    return this.#request('POST', `/sessions/${this.sessionId}/commit`, { message });
  }

  /** «Detener» and «Regenerar» on the card of something `generate` made. */
  made(callId, act) {
    return this.#request('POST', `/sessions/${this.sessionId}/generated/${encodeURIComponent(callId)}/${act}`, {});
  }

  setGoal(returns) {
    return this.#request('POST', `/sessions/${this.sessionId}/goal`, { returns });
  }

  /** The person started to write: the core loads what only a turn uses (`loop/crew.py`). */
  warm() {
    return this.#request('POST', `/sessions/${this.sessionId}/warm`, {});
  }

  setTurnMode(mode) {
    return this.#request('POST', `/sessions/${this.sessionId}/mode`, { mode });
  }

  /** What the served model has cost today (`GET /usage`), for the tray (design 2b). */
  usage() {
    return this.#request('GET', '/usage');
  }

  /**
   * One page of the project's thread (`GET /sessions/{id}/history`): pages go newest first,
   * items in a page oldest first. Returns `{items, before, source}`. `before`
   * (`<session id>:<seq>`) is the cursor for the next older page; `null` means this page
   * reaches the beginning.
   */
  history({ before = null, limit = 60 } = {}) {
    const query = new URLSearchParams({ limit: String(limit) });
    if (typeof before === 'string' && before) query.set('before', before);
    return this.#request('GET', `/sessions/${this.sessionId}/history?${query}`);
  }

  /**
   * The full content a tool row previews (`GET /sessions/{id}/artifacts/{ref}`):
   * `{text, lines, truncated}`. `ref` is the row's `detail.ref`, `<session>/<artifact>`,
   * already checked by the IPC handler; each id is still encoded separately.
   */
  toolDetail(ref) {
    const [owner, artifact] = String(ref).split('/');
    return this.#request(
      'GET',
      `/sessions/${this.sessionId}/artifacts/${encodeURIComponent(owner)}/${encodeURIComponent(artifact)}`,
    );
  }

  // -- the gallery (gallery/ipc.js; DESIGN of 2026-12-01, section 6) ----------------------

  /** `/sessions/{id}/pages/{page}`, each part encoded. */
  #pageRoute(id, rest = '') {
    return `/sessions/${encodeURIComponent(this.sessionId)}/pages/${encodeURIComponent(id)}${rest}`;
  }

  /** The project's pages (route 1): `{available, pages}`. */
  pages() {
    return this.#request('GET', `/sessions/${encodeURIComponent(this.sessionId)}/pages`);
  }

  /** One page's record with its versions (route 2). */
  page(id) {
    return this.#request('GET', this.#pageRoute(id));
  }

  /**
   * One file of a page (route 3): `version` is 'latest' or a number, `filePath` '' for the
   * entry. Answers `{status, headers, body}` whatever the status, the body a stream (null
   * for HEAD or a 304), never parsed. Throws only when the core cannot be reached.
   */
  async pageFile(id, version, filePath = '', { ifNoneMatch = null, method = 'GET', timeoutMs = 60_000 } = {}) {
    const parts = filePath ? String(filePath).split('/').map(encodeURIComponent).join('/') : '';
    const route = this.#pageRoute(id, `/files/${encodeURIComponent(String(version))}${parts ? `/${parts}` : ''}`);
    const headers = { Authorization: `Bearer ${this.token}` };
    if (ifNoneMatch) headers['If-None-Match'] = ifNoneMatch;
    const response = await fetch(`${this.address}${route}`, {
      method: method === 'HEAD' ? 'HEAD' : 'GET',
      headers,
      signal: timeoutMs ? AbortSignal.timeout(timeoutMs) : undefined,
    });
    return { status: response.status, headers: response.headers, body: response.body };
  }

  /** Move a page to the system trash (route 4): `{status: 'trashed'}`. */
  deletePage(id) {
    return this.#request('DELETE', this.#pageRoute(id));
  }

  /**
   * Share a page (route 6). Without options, or with scope 'lan', on the local network:
   * `{url, address, port, qr}`, with no body sent, as before. With scope 'internet', a
   * pinned `version` for `hours` (1 or 24) through the tunnel, with the page's scripts only
   * when `scripts` is true: `Public` (`{url, qr, expires, version, views, scripts}`), given
   * up after 90 s with code 'timeout'. `snapshot`, the digest of the check the person saw,
   * is sent when it is a 64-hex string; the core refuses with `changed` when the version
   * differs from it now.
   */
  sharePage(id, { scope = 'lan', version, hours, scripts = false, snapshot } = {}) {
    if (scope !== 'internet') return this.#request('POST', this.#pageRoute(id, '/share'));
    const body = { scope: 'internet', version, hours, scripts: scripts === true };
    if (isSnapshot(snapshot)) body.snapshot = snapshot;
    return this.#request('POST', this.#pageRoute(id, '/share'), body, { timeoutMs: PUBLIC_SHARE_TIMEOUT_MS });
  }

  /** Stop sharing a page (route 7): the LAN share, or the internet one with 'internet'. */
  unsharePage(id, scope = 'lan') {
    return this.#request('DELETE', this.#pageRoute(id, scope === 'internet' ? '/share?scope=internet' : '/share'));
  }

  /** What an internet share of the page's latest version would publish, its warnings, the
   * tunnel's install state and the live share if any (`GET .../share/internet`). */
  publicShareCheck(id) {
    return this.#request('GET', this.#pageRoute(id, '/share/internet'));
  }

  /**
   * The same internet link, pinned to `version` now: `Public`. The core checks that version
   * as a first share and refuses with `needs_ack` while it has warnings, unless
   * `acknowledged` is true (the person saw them). `snapshot` as for `sharePage`.
   */
  updatePublicShare(id, version, { acknowledged = false, snapshot } = {}) {
    const body = { version, acknowledged: acknowledged === true };
    if (isSnapshot(snapshot)) body.snapshot = snapshot;
    return this.#request('PUT', this.#pageRoute(id, '/share/internet'), body);
  }

  /** Stop every internet share of this core, of any project (`DELETE /shares/internet`):
   * `{status: 'stopped', count}`. */
  stopAllPublicShares() {
    return this.#request('DELETE', '/shares/internet', undefined, { timeoutMs: STOP_SHARES_TIMEOUT_MS });
  }

  /** Stop every share of one project, on the local network and over the internet
   * (`DELETE /shares?project_root=`): `{status: 'stopped', lan, internet}`. Main calls it
   * when the window leaves a project; the core keeps serving the others. */
  stopProjectShares(projectRoot) {
    const query = new URLSearchParams({ project_root: projectRoot });
    return this.#request('DELETE', `/shares?${query}`, undefined, { timeoutMs: STOP_SHARES_TIMEOUT_MS });
  }

  /**
   * A page as one self-contained HTML file (route 5), the latest version or `version`:
   * `{filename, bytes}`. A refusal is thrown like any other, with its body on `payload`.
   */
  async exportPage(id, version = null) {
    const query = Number.isInteger(version) ? `?version=${version}` : '';
    const route = this.#pageRoute(id, `/export${query}`);
    const response = await fetch(`${this.address}${route}`, {
      headers: { Authorization: `Bearer ${this.token}` },
      signal: AbortSignal.timeout(120_000),
    });
    const bytes = Buffer.from(await response.arrayBuffer());
    if (!response.ok) {
      let payload = {};
      try {
        payload = JSON.parse(bytes.toString('utf8'));
      } catch {
        payload = {};
      }
      const error = new Error(payload.error || `${route} answered ${response.status}`);
      error.status = response.status;
      error.payload = payload;
      throw error;
    }
    const disposition = response.headers.get('content-disposition') || '';
    const named = /filename="([^"]*)"/i.exec(disposition) || /filename=([^;]+)/i.exec(disposition);
    return { filename: named ? named[1].trim() : `page-${id}.html`, bytes };
  }

  /**
   * "Reintentar ahora": continue the turn a provider failure stopped, as the same turn,
   * without resending its instruction (`POST /sessions/{id}/resume`). A 409 (nothing left
   * to resume) is thrown.
   */
  resume(sid) {
    return this.#request('POST', `/sessions/${this.#sid(sid)}/resume`);
  }

  /** Cancel the core's pending automatic resume (on a model switch, say). `reason` is one word. */
  cancelResume(reason = 'cancelled', sid) {
    return this.#request('DELETE', `/sessions/${this.#sid(sid)}/resume`, { reason });
  }

  /** Post a turn. The core answers at once and works on its own thread. `attachments`
   * (design 1n): `[{path} | {text}]`, read by the core. `skills` (the composer's picker):
   * `["name", …]`, the Agent Skills to force-load for this turn. `thinking` (the composer's
   * thinking control): "off", "long" or "free". Without any, the body is just `{text}`, byte
   * for byte as before. */
  async send(text, attachments = null, skills = null, thinking = null) {
    const opening = !this.sessionId;
    const sid = await this.#whenSelected();
    // A mode told while it opened waited too, under no id: the turn waits for it.
    if (opening) await Promise.all(['auto', 'plan', 'tests'].map((mode) => this.#modeSent.get(`${mode}:`)));
    return this.#sendTo(sid, text, attachments, skills, thinking);
  }

  /** `send` to the session `sid`, read once: another session selected meanwhile never gets
   * the message, its fallback steer included. */
  async #sendTo(sid, text, attachments, skills, thinking) {
    const body = { text };
    if (attachments && attachments.length) body.attachments = attachments;
    if (skills && skills.length) body.skills = skills;
    if (thinking) body.thinking = thinking;
    // The window tells the composer's switches right before a turn: the turn
    // waits for the core to take them, so its first calls are decided under the switches
    // the window shows.
    await Promise.all(['auto', 'plan', 'tests'].map((mode) => this.#modeSent.get(`${mode}:${sid}`)));
    try {
      return await this.#request('POST', `/sessions/${sid}/turns`, body);
    } catch (error) {
      // A turn the core woke for a background command (`wake_started`) began between the
      // window seeing no turn and this request: the message joins that turn as a steer,
      // the mirror of `steer`'s fallback, instead of being lost.
      if (error.status === 409 && error.payload?.error === 'turn already running') {
        return this.#request(
          'POST',
          `/sessions/${sid}/steer`,
          attachments && attachments.length ? { text, attachments } : { text },
        );
      }
      throw error;
    }
  }

  /** Inspect a chosen file or a long paste as an attachment
   * (`POST /sessions/{id}/attachments`). Returns `{attachment}`; a 422 `{error: 'refused',
   * reason, name}` is thrown with its body on `payload`. */
  inspectAttachment(spec) {
    return this.#request('POST', `/sessions/${this.sessionId}/attachments`, spec);
  }

  interrupt(sid) {
    return this.#request('POST', `/sessions/${this.#sid(sid)}/interrupt`);
  }

  /**
   * Send a message into the turn that is running right now, without stopping it.
   *
   * A 409 with `{"error":"no turn running"}` means the turn ended between the window
   * deciding to steer and this request arriving: a race, not a user error. As the build
   * brief asks, the message is then sent as a normal turn (`send(text)`), and the result
   * says so (`fellBackToTurn`) so the renderer drops the "En cola" state and shows the
   * message as the start of the next turn.
   *
   * A 409 with `{"error":"rewinding"}` means a rewind is in flight and must not fall back:
   * `/turns` refuses to start during a rewind too (second strict review, item 1). The two
   * share a status code, so the body decides.
   */
  async steer(text, attachments = null, thinking = null) {
    const sid = this.sessionId;
    const body = attachments && attachments.length ? { text, attachments } : { text };
    try {
      const { id } = await this.#request('POST', `/sessions/${sid}/steer`, body);
      return { queued: true, id };
    } catch (error) {
      if (error.status === 409 && error.payload?.error === 'no turn running') {
        // A new turn after all, in the same session: it carries the composer's thinking
        // level like any other.
        await this.#sendTo(sid, text, attachments, null, thinking);
        return { queued: false, fellBackToTurn: true };
      }
      throw error;
    }
  }

  /**
   * Answer a question the guard is holding a turn open for.
   *
   * A 404 is not a transport failure: the question is no longer waiting (it timed out or
   * the turn was interrupted). The window must be able to tell that from "allowed", so it
   * is returned, not swallowed.
   */
  async approve(approvalId, allowed, scope = '', sid) {
    try {
      await this.#request('POST', `/sessions/${this.#sid(sid)}/approvals/${approvalId}`, {
        allowed,
        ...(scope === 'session' ? { scope } : {}),
      });
      return { answered: true };
    } catch (error) {
      return { answered: false, reason: error.message };
    }
  }

  /**
   * Turn the composer's automatic mode (`auto`), plan mode (`plan`) or tests at the end
   * of a turn (`tests`) on or off (`POST /sessions/{id}/auto`, `/plan`, `/tests`). Returns `{ok}`, never a throw: the switch goes
   * back when the core did not take it.
   */
  setMode(mode, on) {
    const sid = this.sessionId;
    const key = `${mode}:${sid}`;
    const sent = (async () => {
      try {
        const to = sid || (await this.#whenSelected());
        const answer = await this.#request('POST', `/sessions/${to}/${mode}`, { on: on === true });
        return { ok: Boolean(answer) && answer.on === (on === true) };
      } catch {
        return { ok: false };
      }
    })();
    // Kept until answered, for a turn asked for right after it (`#sendTo`).
    this.#modeSent.set(key, sent);
    sent.then(() => {
      if (this.#modeSent.get(key) === sent) this.#modeSent.delete(key);
    });
    return sent;
  }

  /**
   * Answer a component's permission request (design 4b) with `allow_session`, `deny` or
   * `install_and_allow`, through the same route the window's card uses
   * (`POST /sessions/{id}/permissions/{question}`). Returns `{answered}` like `approve`; a
   * 404 means the question is no longer waiting.
   */
  async answerPermission(questionId, decision, sid) {
    try {
      await this.#request(
        'POST',
        `/sessions/${this.#sid(sid)}/permissions/${encodeURIComponent(questionId)}`,
        { decision: String(decision) },
      );
      return { answered: true };
    } catch (error) {
      return { answered: false, reason: error.message };
    }
  }

  /**
   * "Volver a un punto": what a rewind to `pointId` would do, without doing it. Answers
   * `{files, conflicts, commit_after}` (see `core/cogito/server/app.py`'s module
   * docstring). A missing point (404) throws; the renderer has nothing useful to offer for
   * an id the core no longer knows. With the context store down it answers
   * `{graphDown: true}` (the core's 503), which the window shows as a line with «Reintentar».
   */
  async rewindDryRun(pointId) {
    try {
      return await this.#request('GET', `/sessions/${this.sessionId}/rewind/${pointId}`);
    } catch (error) {
      if (isGraphDown(error)) return { graphDown: true };
      throw error;
    }
  }

  /**
   * Perform the rewind. On success, the raw `{redo_id, files, kept, forced}` payload.
   *
   * A 409 is not a transport failure: a file changed since the point and the core refused
   * to guess (`error: "conflict"`). Its body has the dry run's
   * `{files, conflicts, commit_after}` shape, so it is returned, not thrown, as
   * `{conflict: true, files, conflicts, commit_after}`. The renderer builds the conflict
   * dialog from it without a second round trip. Like the dry run, `{graphDown: true}` when
   * the context store is down.
   */
  async rewind(pointId, { keepConflicts = false, force = false } = {}) {
    try {
      return await this.#request('POST', `/sessions/${this.sessionId}/rewind/${pointId}`, {
        keep_conflicts: keepConflicts,
        force,
      });
    } catch (error) {
      if (error.status === 409 && error.payload) return { conflict: true, ...error.payload };
      if (isGraphDown(error)) return { graphDown: true };
      throw error;
    }
  }

  /**
   * "Rehacer": undo what one past `rewind()` did, to the files and the conversation.
   * Answers `{restored, conversation}`. A 409 «conversation moved on» is not a failure: a
   * turn or another rewind followed, so the rewound branch is final. It is returned as
   * `{movedOn: true}` and the window quietly removes «Rehacer». `{graphDown: true}` when
   * the context store is down.
   */
  async redo(redoId) {
    try {
      return await this.#request('POST', `/sessions/${this.sessionId}/redo/${redoId}`);
    } catch (error) {
      if (error.status === 409 && error.payload?.error === 'conversation moved on') {
        return { movedOn: true };
      }
      if (isGraphDown(error)) return { graphDown: true };
      throw error;
    }
  }

  /**
   * Read the event stream until the session closes, handing each event to `onEvent`.
   *
   * Server-sent events arrive as blocks separated by a blank line. Only complete blocks are
   * parsed: a chunk can end anywhere, even mid-JSON, so the tail is kept until its
   * terminator arrives.
   */
  async streamEvents(onEvent, sid) {
    const id = this.#sid(sid);
    // One stream per window session: its controller is kept with it, so closing one session
    // stops its stream alone, and `stop()` stops them all.
    const controller = new AbortController();
    this.streamController = controller;
    const entry = this.sessions.get(id);
    if (entry) entry.stream = controller;
    const response = await fetch(`${this.address}/sessions/${id}/events`, {
      headers: { Authorization: `Bearer ${this.token}` },
      signal: controller.signal,
    });
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = '';

    while (true) {
      const { done, value } = await reader.read();
      // Ended without the core's `close`: the connection went, not the session.
      if (done) return 'ended';
      pending += decoder.decode(value, { stream: true });

      let split;
      while ((split = pending.indexOf('\n\n')) !== -1) {
        const block = pending.slice(0, split);
        pending = pending.slice(split + 2);
        if (block.startsWith(':')) continue; // keepalive
        if (block.startsWith('event: close')) return 'closed';
        const data = block
          .split('\n')
          .filter((line) => line.startsWith('data: '))
          .map((line) => line.slice(6))
          .join('');
        if (!data) continue;
        try {
          onEvent(JSON.parse(data));
        } catch {
          onEvent({ type: 'error', message: `unreadable event: ${data.slice(0, 200)}` });
        }
      }
    }
  }

  /** Stop the core. Resolves once it has exited: on its own within `graceMs`, else after
   * its process group is killed. */
  stop({ graceMs = STOP_GRACE_MS } = {}) {
    this.#stops += 1;
    this.starting = null;
    this.streamController?.abort();
    for (const entry of this.sessions.values()) entry.stream?.abort();
    // A stopped core has no sessions; a crash keeps the list, so the supervisor can reopen
    // the same conversations on the next core.
    this.sessions.clear();
    this.selected = '';
    const child = this.process;
    this.process = null;
    let exited = Promise.resolve();
    if (child) {
      this.#stopped.add(child);
      exited = new Promise((resolve) => {
        if (child.exitCode !== null || child.signalCode !== null) {
          resolve();
          return;
        }
        const timer = setTimeout(() => {
          signalGroup(child, 'SIGKILL');
          resolve();
        }, graceMs);
        timer.unref?.();
        child.once('exit', () => {
          clearTimeout(timer);
          resolve();
        });
      });
      if (process.platform === 'win32') {
        // Windows has no SIGTERM a process can catch from outside: child.kill() is
        // TerminateProcess, which runs none of the core's cleanup. The core is asked to
        // stop over its own API instead; the grace timer above still ends the tree.
        askToStop(this.address, this.token).catch(() => signalGroup(child, 'SIGTERM'));
      } else {
        signalGroup(child, 'SIGTERM');
      }
    }
    // Tells the supervisor not to restart what the person stopped, including a restart
    // already waiting out its backoff.
    this.emit('stop');
    return exited;
  }
}

/** POST /shutdown with the core's token: the clean stop on Windows. */
async function askToStop(address, token) {
  const response = await fetch(`${address}/shutdown`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}` },
    signal: AbortSignal.timeout(3000),
  });
  if (!response.ok) throw new Error(`shutdown answered ${response.status}`);
}

/** Signal the whole process group (uv and the core under it), else the child alone. On
 * Windows a SIGKILL ends the whole tree with taskkill, since there are no process groups;
 * the core's own kill-on-close job ends what it started either way. */
function signalGroup(child, signal) {
  if (process.platform === 'win32') {
    if (signal === 'SIGKILL') {
      try {
        spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], { windowsHide: true });
        return;
      } catch {
        // fall through to child.kill
      }
    }
    try {
      child.kill(signal);
    } catch {
      // Already gone.
    }
    return;
  }
  try {
    process.kill(-child.pid, signal);
  } catch {
    try {
      child.kill(signal);
    } catch {
      // Already gone.
    }
  }
}

module.exports = {
  Core,
  STOP_GRACE_MS,
  PUBLIC_SHARE_TIMEOUT_MS,
  STOP_SHARES_TIMEOUT_MS,
  resolveCoreLaunch,
  resolveCliLaunch,
  projectInterpreter,
  bundledInterpreter,
  bundledInterpreterSegments,
  probeInterpreter,
  bundledCoreReports,
  freePort,
  acceptsConnections,
  PROBE_TIMEOUT_MS,
};
