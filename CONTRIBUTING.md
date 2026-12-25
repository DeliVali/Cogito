# Cogito

A coding agent built on one bet: the **harness beats the model**. Good enough tools let a
weak local model do good work. Every harness change is accepted or rejected by a number,
never by opinion.

---

## 1. Language rule

**All code, comments, docstrings, identifiers, commit messages, and repository
documentation are in English.** No exceptions. Conversation with the user may be in any
language; the repository is English.

---

## 1b. What this is for

Any model, not one. The harness carries what a weak model cannot: speed of work, token
cost, and (the part that is easy to forget) **no hallucination and no degradation as a
session gets long**.

Those last two are why the context store is a graph and why Cogito Estella is in the
design. Retrieval with provenance can be answered and checked. A model recalling its own
earlier turns from a summary cannot. The model can reach three things built on that:

- **`ask`**: Estella over the project's prose. Measured at roughly 21x fewer net tokens
  than putting the document in the prompt.
- **`recall`**: Estella over the conversation itself, plus the graph's full-text index
  across the compaction lineage, so compaction no longer means forgetting.
- **Compaction is an edge, not a rewrite.** The session closes, a child is seeded with a
  structured handover, and `(parent)-[:COMPACTED_TO]->(child)` records it. Every original
  message stays in the store; only the context window loses it.

Both tools climb one ladder (one cheap `ask`, a wider `ask` when the scorer is unsure,
pointers last), and the ladder lives in `graph/recall.py`, never in a prompt. A retrieval
policy the model is asked to follow holds only until the model has a bad day.

Any claim about hallucination or degradation needs a benchmark task that would catch it.
Without one it is an opinion. Four tasks exist for these two, and the suite has answered
five times: **they work, but exposed to every task they do not pay for themselves.** Every
comparison rejected them: one real, repeated beneficiary (`big-02-doc-question`), never
enough to clear McNemar, and 11-16% more tokens for carrying two definitions through every
step of every task.

So neither is in the default set. The harness decides, never the model:

- **`ask` is registered only where the project has prose to answer from.** 30 of the 37
  benchmark tasks ship no documentation at all. The test is *any* prose, not *enough*:
  the one task that consistently wins with `ask` has a ~2,200-token corpus, so any useful
  threshold would have removed the only measured benefit.
- **`recall` is exposed only after the conversation has actually been folded**
  (`ToolSpec.after_compaction`). Before the first fold there is no lineage, and everything
  it could return is already in the window.

This is not the on-demand tool loading that was measured and rejected (30/33 → 27/33).
That asked the *model* to know what it would need before it knew. These gates read a fact
the harness already holds. The model is asked nothing.

What the gates do not fix, and must not be claimed to fix: across two separate prompt
wordings, the model never called `recall`, even in the one task built so nothing else can
pass.

`bench probe` in `cogito-lab` puts a value beyond the fold and asks for it back. In one run
of three, the model called `recall` and returned the value exactly. In the other two:

- it ran the source command again and reported *that* output as the one from before, and
- it produced a correctly-shaped identifier that appears nowhere in the graph but in its
  own answer. Invented, not misremembered.

So the tool gets called, and when called it works. The open problem is narrower: the model
does not know that it has forgotten. Two of three times it fluently answered a question it
could not answer.

Three prompt-based attempts failed to change that. The third was the least like a rule.
The seed opened with what it had replaced, counted by the harness, not judged by the model:
"this handover replaced 15 earlier message(s), 6 of them tool results; what they contained
is NOT in front of you; call `recall`; running a command again produces a new result, which
is not what it produced then." Against the same scenario and window:

    without the gap   1 recovered, 2 confabulated   `recall` called 1 of 3
    with the gap      0 recovered, 3 confabulated   `recall` called 0 of 3

Rejected and reverted. One run at n=3 is noise, not a demonstrated regression, but there
is no benefit to weigh against it, and naming the tool in plain words produced fewer calls
to it. This matches "AgentAbstain" (arXiv 2607.10059): abstention is independent of
task-solving ability, and a prompt does not confer it.

So no fourth wording. Telling the model it has forgotten does not make it notice, and a
gate cannot either: a gate decides what is offered, not whether a gap is seen. The next
step has to change what the model *can do*, not what it is told.

The first thing built that way works. `context/literals.py` keeps the values a tool
produced (hash, identifier, path, quantity, quoted, each a named rule) verbatim in the
handover, with the tool and step that produced them, under a token budget that records
every eviction. It tells the model nothing; it keeps the value. Ten runs of the probe's
`printed-value` scenario against ten without it:

    confabulated   8/10  ->  3/10
    recovered      2/10  ->  7/10
    abstained      0/10  ->  0/10      the failure becomes a right answer, not a refusal
    `recall` calls 2/10  ->  1/10      unchanged, and not what this measures
    median tokens  96,898 -> 93,482    -3.5%, noise; this is not a saving

Newcombe 95% CI on the confabulation difference is [-74.0, -6.6] pp and excludes zero.
Fisher's exact two-sided p is 0.0698 and does not clear 0.05. They disagree because the
exact test is conservative at this size; both are reported, not only the flattering one.
The mechanism, checked in the graph, carries more weight than either: of the runs where
the value was in the final seed's block, **8 of 8** answered with a value from that block,
and both runs where it was not confabulated. No exceptions either way.

Two limits apply to that number. The one confabulation with the value present came from a
block holding *two* references: the original at step 2 and a rotated one at step 14, after
the model re-ran the script. It answered with the later one. Provenance already tells them
apart, and the model did not use it. And excluding `read`/`glob`/`grep` assumes their
results can be obtained again, which holds only while nothing rewrites the file in
between. That path is unmeasured.

This is also why the suite could not settle `ask`/`recall`: 36 of its 37 tasks are a
single instruction, so nothing ever leaves the window, and the case where `recall` decides
between a right answer and an invented one never arises.

---

## 2. Layer order

Dependencies flow in one direction only. `core/cogito/dev/check_layers.py` walks every
import and fails the build if a module reaches above its layer.

```
config   -> (nothing)          Settings and paths. Any layer may import it.
errors  ids  cancel           Shared leaves. Any layer may import them.
oslocks  procs                Shared leaves: file locks and Windows process control.

graph    -> config             Neo4j + WAL + Estella: the only store
provider -> graph
guard    -> graph
context  -> graph, provider
tools    -> graph, provider, context, guard    (a tool declares a ToolSpec; the
                                               provider serializes one — shared vocabulary)
loop     -> graph, provider, tools, context
server   -> graph, loop
terminal -> config             A client of `serve`, as the window is: the core is reached
                               through the loopback API alone
setup    -> config
cli      -> everything         The composition root, and the only place that may
dev      -> (nothing)          Repository invariants. Never imported at runtime.
```

`tools/` never imports `loop/`. The delegate tool receives an engine factory injected at
registry construction. That rule keeps the dependency graph acyclic and every module
testable with fakes.

---

## 3. Folder map

This is a **whitelist**. A new folder needs a row here in the same commit. A pre-commit
hook rejects new top-level files that are not listed.

| Path | Owns |
|---|---|
| `core/cogito/` | Package root: `cli.py` (composition root) and the shared leaves `errors.py`, `ids.py`, `cancel.py`, `oslocks.py` (an exclusive file lock on POSIX and Windows) and `procs.py` (process trees, liveness and the kill-on-close job on Windows). Nothing else lives here |
| `core/cogito/config/` | Settings, `models.toml` loading, per-platform paths |
| `core/cogito/graph/` | Neo4j driver, schema, WAL, sessions, transcript, recall, Estella client |
| `core/cogito/provider/` | Model catalog, wire dialects, tool-call normalization and repair, and `host.py`: questions to a host over HTTP (health, models, `/props`, `/apply-template`) |
| `core/cogito/provider/local/` | Only for entries with `serve = "motoris"`: start, supervise and stop Cogito Motoris; the bench lock |
| `core/cogito/loop/` | The agent loop: engine, state, budgets, hooks, interrupts, subagents |
| `core/cogito/tools/` | Everything the model can call, plus harness-run checks built on the same subprocess code (`tools/build.py`'s compile gate and `tools/test_run.py`'s run of the project's tests, triggered from `loop/`, expose no `ToolSpec`). `programs.py`: how a program the person installed is found (PATH, a Flatpak, an AppImage, Windows' and macOS' folders, Wine prefixes) and run; a tool for someone else's program is registered only where it is found |
| `core/cogito/tools/edit/` | The edit tool: formats, failure diagnosis, parse verification |
| `core/cogito/tools/web/` | `web_search` and `web_fetch`: the URL rules (public addresses, credentials, robots.txt), the HTTP client that obeys them, the keyless search sources and their chain, and the per-session state both tools share |
| `core/cogito/tools/desktop/` | `computer`: seeing the screen and using the mouse and keyboard, through the desktop's portals (Screenshot, RemoteDesktop with screen sharing) on Linux, and opening programs, files and addresses through their desktop entries (`launch.py`) |
| `core/cogito/tools/terminal/` | `run_in_terminal` and `read_terminal`, and the terminal tabs the app shows beside «Hilo»: the person's own shell on a PTY (POSIX), its prompt marks, and a screen model the model reads |
| `core/cogito/tools/browser/` | `browser`: web pages the model opens in the app's own tabs and uses by their elements' refs, and their HTML, scripts, network, console and storage, through the desktop's main process (`server/browsers.py` carries each named operation there and back) |
| `core/cogito/tools/gallery/` | `artifact`: pages the model publishes into the project's own folder of them (`<project>/.cogito/pages/`), as immutable versions with a record (`store.py`), the local files a page references and the policy a page runs under (`refs.py`), the single-file export (`inline.py`), the shares the window starts, on the local network or over the internet through a Cloudflare Quick Tunnel (`share.py`), what a page is checked for before an internet share (`scan.py`), and the QR code (`qr.py`) |
| `core/cogito/tools/lmms/` | `lmms`: notes the model writes as text (`score.py`), made into an LMMS project the person opens and edits (`mmp.py`), LMMS's presets and synths the model designs (`sounds.py`), recorded sound played, sliced or placed as clips (`samples.py`), effects and automation (`mix.py`), the LADSPA plugins installed and one as an effect (`ladspa.py`), a guide to each genre (`styles.py`), the notes read back as music and checked (`review.py`), and LMMS run to render it or open it (`program.py`). LMMS is the person's install, never shipped |
| `core/cogito/tools/songstudy/` | `study_song`: how a recording is built (tempo, beats, key, a chord a bar, sections, the drum pattern), measured from its samples with numpy (`analyze.py`), read through the person's ffmpeg (`audio.py`). It returns no melody |
| `core/cogito/tools/flstudio/` | `flstudio`, `fl_plugins` and `fl_live`: an FL Studio file as its events, read and written back without loss (`flp.py`), a project's tempo, channels, patterns' notes and playlist over them, changed by splicing (`project.py`), notes as text and as steps (`notes.py`), FL Studio's own samples and presets found in the install (`content.py`), where FL Studio is installed, on Windows, on macOS and in a Wine prefix (`install.py`), FL Studio run to open or render a project (`program.py`), and its plugins listed and open-source ones installed from a registry (`plugins.py`). Live: the script FL Studio itself runs, never imported by the core (`fl_device.py`), that script installed, set on a MIDI input and asked through files and a MIDI message (`live.py`), decibels and hertz as FL Studio's knob positions (`units.py`), and the tool that reads and changes the open project (`live_tool.py`). FL Studio is the person's install, never shipped |
| `core/cogito/tools/aseprite/` | `aseprite`: pixel art and sprite animation through the person's Aseprite. Pixels as rows of text (`grid.py`), a call's ops checked and turned into a job (`job.py`), the Lua driver that runs the job inside the program (`driver.lua`), the program found and run without its window (`program.py`), exports as its own command line (`export.py`), the image and the text a call returns (`preview.py`, `results.py`), the install's palettes (`palettes.py`), its commands and API on demand (`reference.py`), and the person's open window: the core's end of a loopback socket (`live.py`), the extension that dials it (`bridge.lua`) and `aseprite_connect`, which installs it (`connect.py`). Aseprite is the person's install, never shipped |
| `core/cogito/tools/video/` | `video`: video edited in OpenShot through its own command line, in an `.osp` project the person opens and keeps editing. Finding an OpenShot that has the command line (4.1 or newer) and running one command (`program.py`), the session with no window a call starts and stops and the person's open editor (`session.py`), what a call that died left in the cache, removed by the next call (`leftovers.py`), the model's steps as OpenShot's batch of edits and the `cut` step that takes stretches out and closes the gaps (`steps.py`), where a file's picture cuts and where it is silent, measured with the person's ffmpeg (`study.py`), and the tool (`tool.py`). OpenShot is the person's install, never shipped |
| `core/cogito/tools/blender/` | `blender`: 3D models the model builds with Python in a `.blend` the person opens in Blender. Finding Blender and running one process per call, confined on Linux where bubblewrap works and Blender is not a Flatpak (`program.py`), the job and result files of a call (`job.py`), the project's file around a call that changes it (`files.py`), a script that is not run (`scan.py`), what the model reads back (`report.py`), the views on one image (`sheet.py`), the installed Blender's API kept and searched (`apidocs.py`), the windows the tool opened and the jobs left for them (`live.py`), `generate`'s GPU, run and answers (`generator.py`), and the tool (`tool.py`). `ingenerator/` runs in the TRELLIS component's own Python and is never imported by the core: one image to one GLB (`run.py`). `inblender/` runs inside Blender and is never imported by the core: the job's driver (`driver.py`, `actions.py`), the `kit` helpers (`kit.py`), the scene measured (`scene.py`), parts that touch nothing (`checks.py`), what an error should say (`hints.py`), the views and the render (`views.py`), import and export (`transfer.py`), the API written down (`apidump.py`) and live mode in the person's window (`bridge.py`, `live.py`). Blender is the person's install, never shipped |
| `core/cogito/tools/mcp/` | MCP servers' tools: the stdio, HTTP and container (`docker run`) clients, OAuth sign-in for remote servers, the hub that registers every server tool and picks which few each step shows (`mcp_find` included), each server's tool list from its last start (`catalog.py`), the model's `mcp_add` (`install.py`), a project's `.mcp.json` and its approvals (`project.py`) and the import of other clients' servers (`imports.py`) |
| `core/cogito/tools/godot/` | `godot`: games the model writes and the person's Godot 4 runs. Finding Godot, its version and its sandbox (`program.py`), the project's files, whether it must be imported again and its export presets (`project.py`), what Godot printed as the model reads it (`report.py`), the installed Godot's class reference kept and searched (`apidocs.py`), and the tool (`tool.py`). `ingodot/driver.gd` runs inside Godot and is never read by the core: it loads every file, plays a scene with input and pictures, and writes settings. Godot is the person's install, never shipped |
| `core/cogito/tools/builtin_skills/` | Agent Skills that ship with Cogito, one folder each with its `SKILL.md` (how to add an MCP server or a skill to Cogito; how to find and remove dead code; how to compose music with `lmms`; how to make pixel art with `aseprite`; how to edit video with `video`; how to build 3D models with `blender`; how to make games with `godot`) |
| `core/cogito/context/` | Token ledger, per-tool budgets, offload, compaction, prompt assembly |
| `core/cogito/guard/` | The two rules: never delete without approval, never touch OS files or the session's own `.cogito/`. In the app only: asking before a system package install, full upgrade or AUR install, and running the approved request; the composer's automatic mode (`auto.py`), which answers those questions except the ones it keeps asking |
| `core/cogito/guard/platform/` | Per-OS protected paths and package-ownership oracles, and the distribution and package managers the app states to the model |
| `core/cogito/guard/shims/` | PATH shims that intercept `rm` and friends in the agent's shell |
| `core/cogito/guard/sandbox/` | bubblewrap wrapper for runs whose side effects must not escape: benchmarks, validation, and the Blender or Godot a `blender` or `godot` call starts |
| `core/cogito/server/` | Loopback HTTP + SSE API used by the desktop app |
| `core/cogito/terminal/` | `cogito` in a terminal, a second client of `serve`: the core started and its API (`link.py`), every text and command (`words.py`), a reply's Markdown as lines (`markdown.py`), events to lines and state (`thread.py`), the message field and the lists (`screen.py`), completion (`complete.py`), a session (`session.py`), what each `/` command does (`commands.py`) and `cogito -p` for scripts (`headless.py`) |
| `core/cogito/setup/` | First-run provisioning: Neo4j, Estella; the components the app downloads on the person's yes, TRELLIS among them (`trellis.py`, its hashed lock `trellis_lock.py`); the supervisor of the Quick Tunnel an internet share runs through (`tunnel.py`); and the `cogito` command on Windows' PATH (`command.py`) |
| `core/cogito/dev/` | Repository invariants (layers, tree, and what the core may take from the machine: `check_budget.py`). Never imported at runtime |
| `desktop/` | The application's own manifest and packaging: `package.json`, `electron-builder.yml` |
| `desktop/src/main/` | Electron main process: window, tray, IPC, core supervision, the context store's keeper, and the file explorer's access to the open project's folder (`explorer-fs.js`, `explorer-ipc.js`). Holds the core's port and token; the renderer never sees either |
| `desktop/src/main/browser/` | The in-app browser: its tabs as WebContentsViews in the window, each tab a window session's, each project's partition and what hardens it (schemes, permissions, downloads, the user agent, popups as tabs), the fixed operations the core's `browser` tool asks for over each tab's own `webContents.debugger`, and Playwright's injected script (Apache-2.0, vendored) that builds the snapshot and resolves refs |
| `desktop/src/main/gallery/` | The window's artifacts: each project's partition and the `cogito-page:` scheme that serves a page from the core, the WebContentsView a page runs in and what hardens it, and the window's channels for listing, sharing, exporting and deleting them |
| `desktop/src/main/updater/` | Automatic updates: the update state machine, electron-updater wiring (NSIS, AppImage), COGITO's own macOS updater and its bundle-swap helper, the signed release manifest and its pinned public keys |
| `desktop/src/preload/` | Context bridge |
| `desktop/src/renderer/` | Chat, orb, model picker, settings, toasts, setup screen, the sidebar of a project's sessions, file explorer and read-only viewer, and the themes (`aero.css`, `theme.js`) |
| `desktop/src/renderer/vendor/xterm/` | xterm.js and its fit addon (MIT), copied from npm as static ESM files with their licences; `xterm-csp.js` keeps them inside the page's CSP |
| `desktop/src/renderer/fonts/` | The bundled type, WOFF2, each with its OFL licence: Open Sans and IBM Plex Mono (the design's), and Nunito Sans, Hind, Varela Round, Atkinson Hyperlegible Next, Figtree and Inter (offered in «Diseño»); the pages' CSP loads no remote font |
| `desktop/src/shared/` | Small, dependency-free tables read by more than one desktop process (e.g. `phase-map.js`'s Phase -> tray-state map, required by the main process). The renderer keeps its own copy instead of reaching across this boundary, because it runs same-directory scripts under a `script-src 'self'` CSP |
| `desktop/assets/icons/` | 16/24/32/48/256 px, colour and symbolic |
| `desktop/packaging/` | Release-time inputs the app does not load: electron-builder hooks (`after-pack.js`: refuses a package without its core, ad-hoc macOS signing), the bundled core's build script and pins (`bundle-core.py`, `core-bundle.json`, `core-build-constraints.txt`), the release gate for a packaged core (`core-check.js`), the budget of the whole app (`check-budget.mjs`) and, on Windows, for its shell, guard and job (`windows-smoke.py`), the signed update manifest's CLI (`update-manifest.js`) and each release's `release-notes.json` |
| `desktop/packaging/bin/` | `cogito` for a terminal, shipped in the app's `resources/bin`: a `sh` script (Linux, macOS) and a `.cmd` (Windows) |
| `desktop/packaging/windows/` | What the NSIS installer does besides: the command on the person's PATH |
| `desktop/packaging/linux/` | The .deb's maintainer-script bodies: one POSIX `sh` body for install, upgrade and reinstall, the removal body, and the purge body, with `inject-purge.py`, which puts the purge body into the built .deb's postrm |
| `desktop/packaging/apt/` | COGITO's signed APT repository: the script the .deb runs to register it, the repository builder, and its public key once generated |
| `docs/` | `licenses.md` only: the third-party licence notices a release must carry |
| `.githooks/` | The pre-commit hook that runs the invariants below |
| `.github/workflows/` | `release.yml` only: builds the installers on a tag, or as a dry run that publishes nothing |

---

## 4. Where does this file go?

- Touches the store (Neo4j, WAL, Estella)? -> `graph/`
- Talks to a model, or parses what a model emitted? -> `provider/`
- The model can call it? -> `tools/`
- Decides what stays in the context window? -> `context/`
- Decides whether an action is allowed? -> `guard/`
- Drives the turn? -> `loop/`
- Serves the UI? -> `server/`
- Installs or downloads something? -> `setup/`

If it fits none of these, the folder map is wrong. Fix the map; do not drop the file
somewhere convenient.

---

## 5. Never committed to this repository

Tests, benchmarks, experiments, measurements, model weights, scratch files. They live in
the sibling repository `cogito-lab`, which installs this one with
`uv pip install -e ../Cogito`.

This repository holds only what is needed to run and ship the application.

---

## 6. Tool authoring contract

Every tool in `tools/` must:

1. Declare a `ToolSpec` with a JSON Schema **and** an argument-alias table, so a model
   trained on another harness still lands (`path <- file_path|filename|file`).
2. Declare a token budget. `context/budgets.py` clips every result the same way in the
   loop; a tool cannot opt out and cannot forget.
3. Overflow to an artifact. Anything clipped is written to `.cogito/artifacts/`, and the
   result carries the pointer plus how to read it back.
4. Return a structured error, never a stack trace and never a bare "not found". An error
   that does not tell the model what to do next is a bug in the tool.
5. Be callable without the loop. Tools take a `ToolContext`, not an engine.

---

## 6b. Where a design comes from

**Nothing here is built from memory.** Before anything is implemented (a tool, a prompt
tier, an edit format, a retrieval policy, a compaction strategy), search the current
literature and current practice, and write down what you found next to the decision. The
field moves fast; a harness built on what was true eighteen months ago competes with
eighteen-month-old software.

What counts as evidence, strongest first:

1. A recent paper or technical report with a method and numbers. Prefer the most recent
   work that measures the thing being decided.
2. A public benchmark result, with the harness and the date it was produced.
3. The source of a comparable implementation, read rather than described.
4. Our own measurement from `cogito-lab`, which outranks all of the above **for this
   codebase** and is the only thing that decides whether a change stays.

Recording it is part of the change:

- The commit message says what was read and what it claimed, in one or two sentences.
- A number taken from someone else's work is written with its source and its date, and is
  labelled as theirs until we have reproduced it here. `docs/` and the comments in this
  repository already do this: where a constant came from a measurement, the comment says
  whose.
- A design decision that contradicts recent published work says so, and says why.
- **"This is how it is usually done" is not a source.** Neither is a recalled figure. A
  claim that cannot be attributed is a hypothesis, and it goes to the suite as one.
- **The stack is re-checked, not remembered.** Before a change touches a technology this
  project depends on (llama.cpp, the local models, Neo4j, Cogito Estella, Laya, Electron,
  uv), search the web for its current release notes, changelog and recent papers first. A
  dependency that moved under us invalidates a measurement as surely as a code change
  does; it has happened here once already.

This rule and the next are a pair. This one says where a candidate change comes from; the
next says whether it survives. Research chooses what to try, the number chooses what to
keep, and the number always wins: an idea with an excellent citation that loses on the
suite is still reverted.

## 7. The measurement rule

Fixed in advance so it cannot be argued after seeing the result.

**Every configuration runs every task five times.** Per task, the pass@1 estimate is
passes/5, the fraction of its five repeats that passed. That is the unbiased pass@1
estimator for a fixed n (Chen et al. 2021, "Evaluating Large Language Models Trained on
Code," arXiv:2107.03374; the paper's estimator is for pass@k, and at k=1 it reduces to
exactly this fraction). Nothing is selected and no task is excluded for disagreeing with
itself. Every fraction is an exact rational (`fractions.Fraction`), never a float. A task's
difference is a multiple of 1/5, and every comparison below (the mean-floor test, the
sign-flip p-values, the gap-widening test) compares that exact value with an exact
threshold. 5 percentage points is exactly 1/20; a float approximation of it is not always.

Five and not three comes from `cogito-lab`'s power study
(`experiments/2026-09-24-power-study.md`, addendum and Decision, 2026-09-24). It was
simulated from the real 24-task baseline with the shipped primitives (the exact sign-flip
test and the thresholds), around which the simulation re-implements the rule. It judges gap
widening by its point estimate only and does not model tokens: where the token clause
matters, it is assumed to supply the improvement. Three-repeat figures in parentheses:
five credits a real +10 pp gain 61.1% of the time (40.5%) and a +20 pp gain 87.6% (71.9%),
and flags a no-op as a regression 20.5% of the time (35.3%). It is worse on four rows: it
accepts a no-op 7.9% of the time (6.0%), and when the token clause supplies an improvement
it lets through a true −8 pp regression of the small model alone 16.2% of the time (14.7%)
and true −4.3 pp regressions 39.9% and 32.8% (30.3% and 24.9%); a true −8 pp regression of
both models slips through 6.8% (7.0%). These are simulated numbers, not yet a measurement
here.
Adaptive designs (three repeats, then two more only where control and treatment differed)
were evaluated there and rejected. Their per-task fraction is biased toward zero, which
loosens every fixed-threshold check (the both-models −8 pp regression slips through
11.1-15.0% of the time), and a hybrid that kept the thresholds on the first three repeats
lost most of the power gain.

> **ACCEPT** a harness change if, on the same suite / seed / prompt time / toolchains,
> with each model run separately:
> (1) **no model regresses (policy V3)**: over every task shared by both runs let
> d_i = frac_after − frac_before; test mean(d) with a one-sided exact sign-flip
> permutation test — an exact dynamic program over the per-task differences scaled to
> integers by their common denominator, exact for every n, with no enumeration cap and no
> Monte Carlo fallback. A model regresses if p_regression <= 0.05, OR if mean(d) < −5 pp,
> independent of p_regression — either clause alone is enough, **and**
> (2) **at least one model improves**: p_improvement < 0.10 on the same test, or median
> total tokens over measured sessions drop by >= 10% with a 95% interval that excludes zero — bootstrapped over
> whole tasks, every repeat of a task together and the same tasks in both runs, since five
> repeats of one task are not five independent observations, **and**
> (3) **the gap does not widen**: for each small model, take reference-minus-small pass@1
> on the tasks shared by all four runs (both models' control and treatment), over the
> same per-task fractions (1) and (2) use; the mean change in that value from control to
> treatment must not grow by more than 5 pp, with a 95% bootstrap interval whose low end
> excludes zero.
> Otherwise **REJECT and revert.**

A session killed at the wall clock, or one that exits without reporting a measurement (stop
reason `timeout` or `no_result`; before 2026-10-01, an empty stop reason with every count at
zero), has no token count: the provider never reports usage for the turn it was killed in.
It is left out of the median-token estimate and its bootstrap in both runs, and it still
counts in pass@1 as a failure. Leaving it out could flatter a change that causes more
kills, so the token clause cannot carry acceptance when the treatment has more such
sessions than the control over the shared tasks. The verdict then says "token clause
not applied: the treatment has N killed sessions against M". `bench compare` and `bench
verdict` report how many sessions each run left out.

The quick suite decides; the broad suite confirms every accepted change, and a change the
broad suite contradicts is reverted. The declared target is a gap of at most 10 pp on the
broad suite. It measures progress and is not an acceptance condition.
`bench verdict` in `cogito-lab` applies this rule.

**A change that can act only on some tasks** is decided on the broad suite instead, over
its *active set*: the broad tasks where it can act at all. Examples are a gate that opens
on a property of the project, or a check row for one language. Where such tasks are scarce
in the quick suite, a verdict read from it is noise. The quick suite holds four Python
tasks of 24, and none of its fixtures is large enough to open the `symbols` gate.
Three conditions keep the active set from being chosen after seeing a result:

1. **The active set comes from a predicate.** It is the output of a mechanical predicate
   over the task fixtures, such as "more than 7 source files a grammar reads" or "the
   fixture holds a Python file". The predicate and the suite file it produces are
   committed to `cogito-lab` with the change, before either run. A lab test regenerates
   the file and fails if it differs. It is never edited by hand and never chosen from
   results.
2. **Inertness outside the active set is proven, not assumed.** A lab test shows that, on
   every task left out, the requests the change would send are byte-identical to the
   control's. A task where that cannot be shown belongs to the active set.
3. **The rule above applies unchanged to the active set.** That means five repeats, every
   model and all three clauses. The tasks left out are inert by proof, so the active set
   stands for the whole broad suite and needs no separate confirmation. An active set too
   small for clause (2)'s test ever to reach p < 0.10 (three tasks or fewer) can still
   pass on tokens. It is labelled as such and is never presented as a pass-rate result.

Decided by the user on 2026-10-03, before any run of the first two changes it covers:
the `symbols` code map and a name check in the Python build row.

**Decisions have three outcomes, not two** (decided by the user on 2026-10-07, before the
evaluation it covers). The quick suite detects only effects of roughly 16 pp at useful
power, while harness changes typically move pass@1 by 2-6 pp, so the clauses above were
reading underpowered results as rejections. From now on:

1. **The baseline is the current accepted state.** It includes reasoning-budget
   (`c180fb4`). Every candidate is rebased onto it and measured alone. Two candidates are
   never combined until each has been measured and accepted on its own.
2. **Conditions are fixed before the runs:** the same tasks, seeds, prompt time, limits
   and concurrency. A model whose sessions die at the runner's wall clock is measuring
   speed, not quality. Lower its concurrency first (gemma-4-12b: 4 → 2 workers), and a
   baseline run must show few timeouts before any candidate is compared on it.
3. **Every candidate gets at least two comparable runs** against the baseline, per model,
   before a decision.
4. **A decision weighs all of the following, never p < 0.10 alone:**
   - the size and sign of the effect, with its confidence interval;
   - consistency across runs and models;
   - tokens, wall time and timed-out sessions;
   - regressions by model and by task category.
5. **The outcome is one of three:**
   - **ACCEPT:** the effect is positive and consistent across at least two runs, there is
     no material regression by model or category, there is a token, time or relevant
     quality gain, and nothing is explained by timeouts or by differing conditions.
   - **REJECT:** there is a regression, the effect is consistently null or negative, or
     the change is not worth its cost.
   - **INCONCLUSIVE:** the direction is positive, but the runs lack the power to show it.

   An inconclusive candidate is not reverted for being inconclusive. A candidate that
   stays positive goes to the broad suite (71 tasks), which detects effects of roughly
   9 pp.

**A deterministic fix is accepted on tests, without a general benchmark** (decided by the
user on 2026-10-08). A deterministic fix corrects a concrete incorrect outcome and is
byte-identical everywhere else. It is accepted when it has all of these:

- a test that fails before the fix and passes after it;
- the full lab suite, with no regressions;
- a localized change;
- an integration test, where one applies.

A change that alters what the model or the agent decides is not deterministic; the rules
above decide it. Eighteen fixes were accepted under this rule: `fenced-json` (a fenced JSON
call ends at the fence that closes its value), `admission-visible-gpu` (VRAM admission
reads the GPUs `CUDA_VISIBLE_DEVICES` makes visible), `elision-guard` (placeholder
elisions and mass removals are refused before anything is written), `preserve-eol` (edit
and write keep a file's own line endings), `verify-python` (the project's `python3`
decides a Python parse the harness's interpreter rejects), `truncated-write` (a tool
call the output limit cut off is never run), `stream-error` (an error event inside a
stream raises instead of ending the turn on the cut text), `coerce-quotes` (coerce
unquotes a wrapped scalar, never text a tool writes or runs), `native-args` (native
arguments that do not parse are read without changing a value, or refused as not JSON,
never run as `{}`), `wholefile-guards` (an edit in whole_file format is refused
where write would refuse it), `offload-integrity` (a content-addressed artifact is reused
only when its bytes match, not its size), `inflight-wait` (a document part leaves flight
before its waiter wakes, so `web_fetch` gets Estella's answer), and `status-echo` (a reply
paragraph that repeats the step's status figures is taken out of what is stored, shown
and returned; 0 of 67,202 recorded replies change), `edit-line-count` (an edit counts
and numbers the lines it would write, not its `lines` items, which may hold breaks),
`stray-key` (a bare `lines` or `at` sent as the last `lines` item after multi-line items is
not written into the file; `end` never is), `long-line-clip` (a result whose lines are
too long to fit by whole lines is clipped by characters from both ends, and a re-clip never
keeps both ends whole), `dense-run-count` (a result is measured against its budget with
the floors for hex, base64 and other unspaced runs, not by words alone) and `shell-replace`
(the shell reads a byte that is not UTF-8 as U+FFFD instead of letting the reader die and
the command wait out its timeout). `long-line-clip` came from the app on 2026-10-25: REA's
`list_names` returned 1.1 million characters of JSON on one line, `clip` had no line to
elide and let it in whole, the request reached 409,199 tokens against 32,768, and
`reclip`, which started at four characters a token where that JSON runs near two, returned
it unchanged, so the turn stopped on `context_unfit` after one refusal. Unlike the others it
acts on the benchmark, but only where a result was over its own budget: 99 recorded results
in 56 of 5,616 archived sessions, most of them `shell` (the largest a `grep -r` that read
`.cogito/wal`, 40,193 tokens against 2,000). `dense-run-count` followed on 2026-10-27:
a shell result held one line of 520,275 characters of quoted hex (a decoded packet), the
word counter `clip` used took it for one word and counted the whole result at 1,643 tokens
against a budget of 2,000, so it went in whole and the server counted the request at
516,232. `clip` now counts with `inbound.size`, whose measured floors already cover hex and
base64 runs, and `inbound` classifies a run without the quotes and separators around it,
which had sent `'0102...',` to the generic 2.5 characters a token instead of hex's 1.1. The
same result now counts 474,133 and is clipped to 2,814 characters. Over 60,520 recorded
results it newly clips one, an `edit` error preview counted 634 tokens instead of 586
against 600, and counts 15 already clipped results differently. The lab's `runner-kill` (a timeout kills the whole agent
session, not only `uv`) changes the instrument's runtime digest: runs before and after it
do not pair. One gap is still open, and it predates both
`fenced-json` and `truncated-write`: a fenced call cut off by the output limit after
exactly one ``` inside its arguments still runs, with its content ending at that fence.

**Nine more deterministic fixes came from an audit of the code on 2026-12-01** (asked by
the person: an audit from the seat of someone using the app, then «Arréglalos» for the
ones a test can accept). Each has a lab test that fails before and passes after.

- `glob-folder`: a glob pattern that names a folder is read relative to the folder
  searched. fd matches a `--full-path` glob against the absolute path (fd 10.5.0, `--help`:
  "the pattern is matched against the full (absolute) path"), so `src/*.py` matched nothing
  and the answer said no file by that name was there. In the app's records 76 of 254 `glob`
  calls named a folder and all 76 came back empty; in the archived benchmark sessions, 84
  of 6,328. It acts on the benchmark for those patterns only.
- `grep-context`: `context` shows the lines around a match. ripgrep was asked for them
  and its `context` messages were dropped. 209 of 483 recorded `grep` calls in the app pass
  a context, and 1 of 176 in the benchmark. With context 0 the output is unchanged.
- `journal-offset`: `Journal.read` starts at a line end it already knows, not at byte 0.
  Each recorded event rescanned the journal: 18-20 ms on an 83 MB journal on the author's
  machine, 0.13-0.29 ms after on a 70 MB test journal. The same entries are yielded for
  every state of the file; the offsets live in memory and the checkpoint file is unchanged.
- `prose-walk`: `prose_documents` no longer lists the directories it drops
  (`node_modules`, `.git`, dot-directories). The list is the same; on the author's two
  checkouts it took 0.68-2.52 s and takes 0.00-0.24 s.
- `gate-baseline-names`: a source file the turn's shell baseline listed but did not hash
  (past 5,000 paths, over 2 MB, unreadable) was reported as added on every turn that used
  the shell. No benchmark fixture reaches either cap: the largest holds 290 files and the
  largest file is 103,488 bytes.
- `html-line-tags`: `tools/documents.py` assigned `_BLOCK_TAGS` twice, so the extractor of
  pasted HTML used the tree builder's set and lost its line breaks at `<br>`, headings,
  lists, `<pre>` and tables. Each has its own set; the tree builder's output is unchanged.
- `reset-forgets`: «Reiniciar contexto» (`Engine.start_fresh`) forgets what the tools
  remember of the old conversation, through a new `ON_RESET` hook: the task list, the
  loaded skills, the lmms projects read and the files read. After a reset, `write` over an
  existing file asks for a read first. Only the app's reset route reaches it.
- `fetchable-set`: the set of addresses the conversation holds was still written from
  every message, `read`, `grep`, search and page, and nothing read it since `web_fetch`
  reads any address (2026-11-01). It is removed; results, errors and definitions are
  unchanged.
- `unused-jsonschema`: `jsonschema` left the dependencies; nothing imported it.
  cogito-lab's own lock lists it through cogito until it is locked again.

The lab suite on the nine together ran 7,342 tests against 7,068 on the base, with no
regression. One test fails on the base too (`test_motoris_revival`, known). The others that
failed in some run (a timing test, renders by the real LMMS, a test that compares two
clock readings) pass alone on the base and on the fixes; another job was loading the
machine. The desktop tests were not run: no desktop file changed.

**`lmms` writes through no link** (asked by the person on 2026-12-02, «Sí, arréglalo»,
after an audit of the FL Studio tools found the same fault in `flstudio`; a deterministic
fix). `lmms write` kept the file as it was at `NAME.mmp.bak` with `write_bytes` and wrote
the new project at a fixed `.NAME.mmp.cogito-tmp`; both follow a link. `render` let LMMS
write its audio through a link at `NAME.ogg`. A link at any of those names, which a cloned
project can carry, made the tool overwrite or create a file outside the project. Five kinds
of planted link were tried on main, and all five wrote outside. Now:

- The project and its backup are written into a file made new under a name made for the
  call (`O_CREAT|O_EXCL|O_NOFOLLOW`), then renamed into place. Per open(2), no link is
  followed with `O_CREAT` and `O_EXCL`; per rename(2), a link at the new name is replaced,
  not followed (both read 2026-12-02). That name does not hold the project's, so a project
  name of up to 255 characters can be written; main stopped at 243.
- A link at the backup or at a render's output is refused (`linked_file`) before anything
  is written or LMMS is run. A link that leads back to itself is answered instead of
  raising.
- The folder a name is in must be inside the project too.

An adversarial review (four lenses, each finding re-run by two skeptics) found three faults
in a first version, now fixed: names of 223 to 243 characters could no longer be written,
one of 252 to 255 raised, and some errors came in another order. Lab:
`tests/tools/test_lmms_tool.py`, eight tests, each of which fails on main or on that first
version. Shown in the real app on the QA rig, with links at `tema.mmp.bak` and `tema.ogg`
pointing outside the project: main overwrote both files outside (with the project's 9,608
bytes and LMMS's 75,331 bytes of audio); with the fix both calls are refused and both files
are as they were. The lab suite ran 7,298 passing tests against 7,291 on main, with no new
failure. Three failed on both: `test_motoris_revival` (known), and two that compare times
or thread settings while both suites shared the machine. Those two pass alone on main and
on the fix.

Not fixed, and also on main: a link swapped in between the check and the write needs a
second process.

**`lmms` renders under a name of its own, and answers paths it cannot read** (asked by
the person on 2026-12-02, «arregla todo»; deterministic fixes). Two faults from the entry
above were left open. `render` passed `-o NAME.ogg` to LMMS, which opens that name and
writes into it: a hard link there (not a symlink, so the refusal above did not see it) had
its bytes replaced, a named pipe there hung the render, and a render that failed half-way
left a broken file over the person's earlier audio. And a path that cannot be looked at (a
link to a name of 300 characters, a folder the user cannot open, a NUL byte) made `read`,
`check`, `write`, `render` and `open` raise instead of returning a result. Now:

- LMMS is given a name made for the call, `.TOKEN.cogito-render.FMT` beside the output,
  with the real extension last so it writes that format. Only when LMMS exits 0 and wrote a
  non-empty file is it renamed over `NAME.FMT` (rename(2) replaces a link or a pipe at that
  name and does not follow it). On a failure, a timeout, «Detener» or an exception it is
  removed, and the earlier audio stays as it was. The result still names `NAME.FMT`.
- Every action first looks at the path once (`_unlookable`) and answers with a result that
  says what is wrong; `_outside` also answers a NUL byte.

Lab: `tests/tools/test_lmms_tool.py`; the new tests fail before the fix (a hard link's
file is overwritten, the pipe is handed to LMMS, a failed render's half file replaces the
audio, a raising runner leaves its scratch, and 12 of the 15 unreadable-path cases raise)
and pass after it; the render test that pinned the output name now pins the scratch name.

A review that re-ran it with real LMMS 1.2.2 (one lens, each finding re-run by a skeptic)
found four more, also fixed:

- A render in a folder that takes no new file failed where main had rendered, and its
  message named the scratch. It is now answered before LMMS runs, naming the folder.
- A core killed mid-render left its scratch file in the project for good. The scratch
  name now starts with the core's pid, and each render removes the scratch files whose
  process is gone.
- The rename reset the output's mode to the umask's. The new file now takes the mode of
  the file it replaces.
- `check`'s `reference` and a track's `sample` still raised on a path that cannot be
  looked at. They are answered now.

**Three behavioural fixes landed before a measurement** (decided by the user on
2026-10-11). They change what the agent does, so they are not deterministic fixes, and the
user approved them on their recorded-run impact. Bug 47 (a call quoted in prose is never
run) fired in 1 of 10,720 recorded sessions and on 0 of 97,611 journalled calls. Bug 21 (an
edit anchor past the end of the file says so) occurred 0 times. Bug 11 (the build gate
compiles only what the turn changed) acts only in multi-turn sessions: 105 of 10,720, in two
tasks. Bug 20's core half, where a non-zero shell exit no longer counts toward consecutive
tool errors, was held out until the suite measured it: in recorded runs 126 of 585
journalled `consecutive_tool_errors` stops ended on a streak of non-zero exits alone.

**Bug 20's core half landed before a measurement** (decided by the user on 2026-10-13,
"pues corrígelos", after testing three local models). `loop.state.is_tool_failure`: a
`shell` command that ran and exited with a positive status resets the consecutive-error
streak instead of extending it; the result is still an error for the model and the graph.
In the QA of that day it cut Qwen2.5-Coder-7B off mid-debugging in 2 of 5 runs (tests failing
with exit 1 while it fixed them). Unlike the fixes around it, it acts on the benchmark:
126 of 585 recorded stops change. Repetition stays bounded by `max_identical_calls` and
`max_steps`. The suite comparison is owed; the cost to watch is tokens in runs that continue
and still fail.

**A read or edit miss names nearby files, landed before a measurement** (decided by the
user on 2026-10-12). When `read` or `edit` is given a path that does not exist, the error
now also lists real project files with a close name, so a weak model reads the right one
instead of guessing again. This changes what the model sees after a miss, so it is not a
deterministic fix and is not app-gated: it acts on every session, the benchmark included.
In recorded runs a read miss happened in 339 of 8,482 sessions (4.0%), and 30% of misses
were followed by another failing read within one call. No golden moved (the goldens' one
read miss has no close candidate). The suite comparison is still owed.

**A bare JSON tool call that follows prose is read, landed before a measurement** (decided
by the user on 2026-10-13). A model that writes an explanation and then a bare
`{"name": ..., "arguments": ...}` object naming a registered tool now has that call read and
run (`repair.embedded_json`), where before the turn ended with the JSON shown as text. This
changes what the agent does, so it is not a deterministic fix. It is inert on the benchmark:
the benchmark models send native tool calls, which `normalize` reads before any text
extractor, and across 100,868 recorded assistant messages the extractor would have fired 0
times. The goldens are unchanged. The suite comparison is owed only if a measured model
starts emitting this shape. Removed on 2026-10-30 (see "Only `<tool_call>` is read in the
text" below): such a call is now answered with the repair prompt, not run.

**A call echoed inside the result framing is not re-run, inert on the benchmark** (decided
by the user on 2026-10-13). The Qwen and Hermes chat templates wrap every tool result the
model is shown in `<tool_response>`/`<tool_result>`. A weak model can parrot that framing
around its own call instead of `<tool_call>`, and then repeat the wrapper verbatim next to
the answer it has already written; the harness mined the repeated envelope as a fresh call
and looped to `no_progress`, discarding the answer (observed on dolphin3-qwen25-3b: 2 of 12
seeds on a one-file read; 10/12 -> 12/12 after the fix). `repair.tool_response_echo` now
reads such a wrapped envelope as a call and marks it `ECHO_TOOL_RESPONSE`; the loop runs the
first copy (the model does intend it) but drops a later copy whose `fingerprint` is already
in `state.calls` this turn, so the answer ends the turn. `repair.strip_result_framing`
removes the echoed wrapper from the stored reply, the reply the window settles and
`final_text`, and the window clears a streamed reply that settles to nothing; before, the
app drew the wrapper twice and the answer twice (shown in the real app on the QA rig, before
and after). It is inert on the benchmark: the
measured models send native tool calls, which `normalize` reads before any text extractor,
and never emit `<tool_response>` text, so the new extractor and the dedup never fire and the
goldens are unchanged. The suite comparison is owed only if a measured model emits this
shape. Removed on 2026-10-30 with the other text forms (below).

**Three general fixes from testing several local models, inert on the benchmark** (decided
by the user on 2026-10-13: "el harness es generalista ... solo solucionar bugs de manera
general"). Found by having dolphin3-qwen25-3b, Qwen2.5-Coder-7B and Qwen3.5-9B write and run
unit tests, in `cogito chat` and in the real app on the QA rig:

- A text-dialect call missing one comma between two values on separate lines was dropped
  whole and the turn ended with the JSON shown as text. `repair.loose_json` now inserts that
  comma, outside strings and only across a newline (json_repair, mangiucugna, mends the same
  slip). The benchmark models send native calls, so no measured request changes.
- `write` and `edit` given a directory said only "is a directory"; they now say what is in
  it and to name a file, never suggesting a deletion. 0 of 4,234 recorded sessions hit it.
- The same call written several times in one reply's text runs once. A 3B wrote one `write`
  50 times in a reply and NO_PROGRESS stopped a finished turn. Native calls are left as sent
  (two identical parallel calls can be meant). `tool_response_echo` also reads a wrapped call
  to a tool that does not exist, so `normalize` answers "unknown tool", and a reply that only
  invents a tool result inside `<tool_response>` is answered under the repair cap; both used
  to end the turn with an empty reply in the app.
- A call written as text is shown in the app as its tool row only, not also as a code block
  (`repair.strip_calls`, live and in the thread drawn from the store). The transcript the
  model is sent back keeps the text as written: removing it there made the 7B start
  inventing tool results, so only the window's copy is cleaned.

- Braces doubled the way a format-string template escapes them, `{{"name": ...}}`, are read
  as single braces when a reply opens with `{{`, which JSON never does (the 7B, 2 of 10 runs:
  both calls dropped). A Python triple-quoted string, `"content": """..."""`, is read as
  one JSON string (the 7B, 2 of 5 runs: a whole `write` dropped).
- A fenced block (any label) or a reply that is an object, naming a registered tool, that no
  extractor can read is answered with the repair prompt ("could not be read, so it was not
  run", and how to send it) instead of ending the turn on it; 5 of 65 local-model runs that
  day ended that way. It never runs anything, and not after an output-limit cut.

Each has a lab test that fails before and passes after. The suite comparison is owed only if
a measured model starts producing one of these shapes. Since 2026-10-30 these apply inside a
`<tool_call>` only, the one text form still read (below); the `tool_response_echo` parts are
removed, and a fenced block or object is answered as a call written out.

**Sampling carries anti-repetition keys, inert on the benchmark** (decided by the user on
2026-10-13). A quantized model at low temperature can lock into a verbatim loop, because
llama-server leaves every repetition sampler off by default (repeat_penalty 1.0,
dry_multiplier 0.0, confirmed on the bench build b10331 `7ba604f1c`); one did, filling a
turn with `-o -name "..."` repeated to the output limit. `SamplingParams` now carries the
optional keys (`repeat_penalty`, `repeat_last_n`, `presence_penalty`, `frequency_penalty`,
`min_p`, `dry_*`), the OpenAI provider puts each on the wire only when a model's `[sampling]`
sets it, and `cli._sampling_for` reads them from the entry. It is inert on the benchmark:
the measured models set none of these keys, so the request body is byte-identical and the
goldens are unchanged. The suite comparison is owed only if a measured model sets one. Only
the person's own local entries opt in (DRY `dry_multiplier = 0.8`, plus a gentle
`repeat_penalty = 1.05`), chosen for loops because DRY penalizes long verbatim repeats
without touching the short ones code needs.

**Estella for offloaded content ships in the app before it is measured** (decided by the
user on 2026-10-10: "usa Cogito Estella", context-fit design decision 14.1, option A). With
`[estella] documents_in_app`, on by default, the desktop app indexes what was too large for
the window and shows `ask_document` for it. Only `serve` reads the setting; `chat`, and so
every benchmark task, never does, and lab goldens prove its requests unchanged. Its benefit
is not measured: the prepared `doc-01`/`doc-02` tasks and a "pasted page" probe are the
measurement still owed. `[estella] documents` stays off until this section accepts it.

**System package requests ship in the app before they are measured** (decided by the user
on 2026-10-12). In the desktop app only (`Guard(packages=True)`, set under `serve`), a system
package install, a full system upgrade and an install through `paru` or `yay` are allowed
with the person's approval, and the core runs them itself (`guard/installer.py`). Removals,
repositories and keys, and every other use of a package manager stay refused; a `curl | sh`
is left as it was. `chat`, and so every benchmark task, never turns it on, and lab goldens
prove its requests unchanged. What it does to the model's behaviour is not measured.

**Web search and page reading ship in the app before they are measured** (decided by the
user on 2026-10-12, D3 of the web design). The desktop app shows `web_search` and
`web_fetch` to every model, local ones included (since 2026-11-01 `web_fetch` reads any address, below). `cogito
chat`, and so every benchmark task, registers neither unless `[web] in_chat` is true, and
lab goldens prove its requests unchanged. Their benefit and cost are not measured: two more
tool definitions on every step is what section 1b found cost 11-16% more tokens when always
on. Since 2026-10-26 the Búsqueda tab has no switches: documentation and web search are
always on and the browser is asked for in the chat (`config/search.py`; the person: "solo
quiero que a veces en el chat Cogito me pregunte, lo demás siempre déjalo activo"). A
`[search]` table an older Cogito saved is ignored. The corpus tasks, the active set and the distraction run of the design (cogito-lab
research/web-browser-DESIGN.md, section 6.3) are the measurement owed. The same decision
lets DuckDuckGo's HTML page be the last search level, with its limits. It also lets the
app download a pinned SearXNG on first use and run it on loopback as the open-web source
(`setup/searxng.py`); only a core the desktop app started does so, never `chat`, the suite
holder or a benchmark, and lab goldens prove their requests unchanged. On the same day the
person asked that web results be retrieved through Cogito Estella and that reading a page
not be token-heavy. In the app only (`WebState.retrieve`), `web_fetch` saves every page that
is not tiny whole, indexes it, and returns only what was asked for under `[web]
fetch_answer_budget` and `fetch_overview_budget` (800 tokens each): the index's passages, else
the page's own matching lines, else the raw start, each labelled. Since 2026-10-14 a page asked
with a `question` jumps the between-turns rule while the tool waits, since the model is not
decoding then (`DocumentIndex.hurry`, `[web] fetch_index_wait`, 20 s): before, a page fetched
mid-turn was never answered by Estella in that turn, and the model read the raw page. The
line matching also tries the model's last search, written for the web, when the question
(often in Spanish) shares no word with the page. On the same day Cogito Estella 0.18.0 added `--lite`
(sentences indexed with spaCy alone, no graph model): a ~7k-token page indexed in 0.2-0.3 s
instead of 35-39 s on 2 CPU threads, with the same passages answered, and on five Spanish
notes the 9B answered the same with `ask` lite (10/10 right, 4/4 unanswerable declined) in a
median 2.9 s instead of 21.3 s, the 7B 3 right against 4 (cogito-lab measurements/
2026-10-14-search-grounding-and-estella-lite.md). Which graph runs full is the harness's
choice, never asked. On 2026-10-15 the person first chose "large models full, small ones
lite" (`[estella] mode = "auto"`: an API model or a local one of 20B parameters or more, by
its GGUF's `general.size_label`, gets the full graph for `ask` and `recall`, and for pages
only on a GPU), then, the same day, lite for every model once the measurement came in: on
14 notes and 20 code questions the full graph matched lite for claude-haiku-4-5 and
qwen3-coder-30b, never answered one lite missed, and was slower in every cell, with the 30B
calling `ask` in 0-3 of 20 sessions under full (cogito-lab measurements/
2026-10-14-search-grounding-and-estella-lite.md, section 8). Those questions are direct
lookups; whether a graph helps questions that need two hops is not measured. The default
is `lite`; `auto` and `full` stay as settings, and only they make the app add the graph
model (Estella's `[full]` extra, `estella-full`, torch from PyTorch's CPU index: 221 MB of
wheels and 464 MB of weights). `chat` keeps the full graph wherever the graph model is
installed. A person's own Estella is never changed.
Indexing the short files a model reads as well changed nothing, so it stays off. Since 2026-10-15 the app installs Cogito Estella's base itself for a person with no
`[estella] command` and none on PATH (`setup/estella.py`, a catalog component like SearXNG):
0.19 moved torch and the graph model to the `[full]` extra, so the release's wheel, pinned
by digest, plus a hashed lock is all the lite index needs. Cogito Estella 0.20.0 (same day)
keeps a multilingual vector beside each lite sentence (multilingual-e5-small, ONNX, int8; on
XQuAD, their measurement, Spanish questions over English text 43 % -> 95.7 %). The app takes
it as it comes: 80 wheels (135 MB, 505 MB installed) and the vector model fetched at install,
not at a session's first question (a 470 MB file quantized to 129 MB kept, 18 s in all
here); its lite graphs then start with `--no-download`, and without the model they answer by
words, as before. Through `web_fetch`, three Spanish questions about English pages found their
answer 3 of 3 times with vectors and 2 of 3 without (cogito-lab experiments/
2026-10-15-estella-020). The install's marker is named by version, so an older install is
replaced by this one. 0.20.1 gives a reply the vectors alone found a `p` under 0.3, so
Cogito's ladder (floor 0.30) escalates it instead of taking it as an answer; in the app it
changed nothing measured (the 9B 12 of 12 fetches answered by Estella, notes 10 right and 4
declined). A configured command still wins, then that install, then PATH. `chat`, even with the web
tools and `[estella] documents` on, never sets it, and lab goldens prove its requests
unchanged. The token saving in the app is not measured; the owed measurement is the same
page set read both ways.

**The local SearXNG's engines rotate, inert on the benchmark** (decided by the user on
2026-10-14, who asked for searches that do not run out without paid APIs). Rotating the
outgoing address was tried first and dropped: Tor recovered no blocked engine (cogito-lab
measurements/2026-10-14-tor-search.md), a bridge changes only the entry, not the exit an
engine sees, and moving between IPv6 addresses needs a routed prefix this machine does not
have. What works is the engines themselves, which limit each address separately. Of 30
general engines asked from the author's machine, 11 answered on topic; the pool is those
plus brave and duckduckgo (`setup/searxng.py`). Each search asks the four asked longest
ago, four more when those bring fewer than three results, and an engine SearXNG reports
blocked rests for SearXNG's own suspension time, doubled on each repeat (`chain.py`). When
no source answers, the model hears which could not, never a bare "No results". Live, 160
paired searches at about ten a minute: both the old five engines and the rotation brought
three or more on-topic results every time; the old set leaned on yep for 63% of its
results, the rotation on no engine for more than 18%. With yep and yahoo removed after the
fact, the old set kept 44 of 120 searches and the rotation 119 of 120 (cogito-lab
measurements/2026-10-14-searxng-engine-pool.md). No engine was pushed to its limit, so how
many searches a day this allows is not measured. The app also reuses a search's results
for six hours (`SearchCache`, a choice, not a measured value): the model is told their age,
and an empty search is never kept. Only the app passes the pool and the cache; `chat` and
every benchmark task never run the local SearXNG, and lab goldens prove their requests
unchanged.

**In the app, a web search reads its top results** (decided with the user on 2026-10-30:
"quiero fomentar que use la herramienta más seguido y sí busque el contenido de la
información"). In the app's records qwen3.8-flash-motoris called `web_search` 27 times and
`web_fetch` once, so it decided on two-line snippets. Search APIs built for agents return
page content with each result (Exa's text and highlights, Tavily's `include_raw_content`
and Extract; theneuralbase.com/tavily-api/learn/advanced/tavily-vs-exa and
docs.litellm.ai/docs/search/tavily.md, read 2026-10-30, secondary sources). With
`WebState.retrieve`, which only the app sets, `web_search` reads its top `[web]
search_read_pages` (2) results through `web_fetch`'s own pipeline (the same robots, cooldown,
cache and fetchable rules) and appends, per page, the passages that answer the query, under
`search_read_budget` (600 tokens) each: Estella's answer when the index is ready within
`search_read_wait` (3 s, not `fetch_index_wait`'s 20), else the page's own lines that share
the query's words, never the head of the page. A page with nothing that matches, or one that
cannot be read, is one line, never a failed search, and the next result is read in its place
(at most two more). Three changes came from the first real search on the QA rig: the first
result, a Stack Overflow question, refused automated readers, so a Stack Exchange question
is read through the Stack Exchange API (`/questions/N/answers?filter=withbody`, the
accepted answer first, then by votes); an unrelated page matched two of four query words in
its navigation line, so a search's reads need two thirds of the words (`web_fetch` keeps a
third); and each page read gets `search_read_deadline` (8 s, not the 30 an explicit fetch
allows), so two slow sites cannot hold a search for a minute. The description then says when to search
(anything current or otherwise recalled from memory: versions, API changes, an exact error
message) and that the top results come with their passages. `chat` and every benchmark never
set `retrieve`, so their descriptions, budgets and results are byte for byte as before, and
the web goldens are unchanged. Its measurement is owed: a task set whose answer needs a
current fact, counting searches, pages read and correct answers, five repeats with
qwen3.8-flash-motoris on Motoris.

**Saved web evidence remains searchable locally in the app** (requested on 2026-10-16).
`graph/web_archive.py` journals successful results' titles, snippets, URLs and attribution
into project-scoped Neo4j nodes. The full-text index matches literal query terms within
that project's scope, with the domain filter before the result limit. This uses Neo4j's
documented transactional full-text indexing and Lucene field queries (documentation read
2026-10-16: https://neo4j.com/docs/cypher-manual/current/indexes/semantic-indexes/full-text-indexes/).
The catalog is checked before external search requests. Only queries with at least two
distinct content terms may skip the external search; the existing English/Spanish
stopword filter supplies those terms. A single broad term checks external sources first
and uses dated local pointers only when they return no results. This conservative gate
fixes the measured Docker source-selection regression (cogito-lab
measurements/2026-10-16-search-specificity.md); it is not semantic confidence or a claim
that longer queries always select the best source. It trades some request savings for
source quality. Elastic's ranking-evaluation documentation requires query-specific
relevance judgments (https://www.elastic.co/guide/en/elasticsearch/reference/8.19/search-rank-eval.html,
read 2026-10-16); the gate itself is our hypothesis, checked on our recorded queries.
Matching URLs are returned with
their original observation time and an explicit notice that their snippets were not
refreshed. `web_fetch` can then request current HTML directly from the site. Local reads never
refresh that timestamp or enter the six-hour fresh-result cache. There is no external
quota for this local index, and no promise of unlimited new web content. Reads exclude
entries older than 30 days; writes prune those entries and retain the newest 512 per
project, deterministic product defaults rather than measured optima. These bounds cover
the derived catalog, not historical transcript/WAL evidence or total database disk usage;
Neo4j reuses freed store space instead of immediately shrinking its files (Operations
Manual, https://neo4j.com/docs/operations-manual/current/performance/space-reuse/, read
2026-10-16). Only the app
injects the callbacks; headless request goldens remain unchanged. Controlled real desktop
and Neo4j checks live in cogito-lab measurements/2026-10-16-local-web-index.md; model quality
and cross-platform installer measurements remain owed. Fully blocked SearXNG groups also
advance through the finite engine pool without spending a normal empty-result round;
transport failures and genuine empty responses keep the two-round bound. Results are
filtered by the requested domain before deciding whether enough have been found
(SearXNG's API documentation warns that some engines ignore `site:`).

**Answers are checked against what the turn retrieved, only for models that need it, in
the app** (decided by the user on 2026-10-14: "tighten when the model needs it, let it go
when it does not; a frontier model needs no restrictive harness"). On invented subjects a
blind judge (Claude Haiku 4.5) found qwen3.5-9b and gemma-4-12b give a made-up value as the
answer once in 66 unanswerable answers, with made-up provenance; a first count by value
match said about a third, wrongly, since it also counted "not found; SHA-256 is only an
example". Smaller models do it far more: in ten probe runs dolphin3-qwen25-3b 9 times,
qwen2.5-coder-7b 3 (cogito-lab measurements/2026-10-14-search-grounding-and-estella-lite.md,
experiments/2026-10-14-grounding-check).
`loop.grounding` reads the values of a final answer (numbers, versions, identifiers,
constants, addresses, by named rules) and finds those in no tool result, message of the
person's or harness text; over the recorded answers it flags 0 of 147 right answers, 1 of
91 declines and 11 of 18 invented values (most of the rest named a value a result did
hold, for the wrong product). In a turn that called a retrieval tool (`web_search`,
`web_fetch`, `ask`, `ask_document`, `recall`), an answer with such values is sent back once
with them named: say which result holds each, that it is the model's own knowledge, or that
it was not found. Pointing at the missing evidence, not telling the model in advance (1b).
Whether a model is checked: a `grounding_strict` pin, else on for a local model and off
for an API one (the probe's `ground_missing` item could also turn it on until the probe was
removed on 2026-10-30). Measured with the check on, it sent
back 2-3 of 26 answers per local model, each one turn more, and the answers then said
what they had not found; Claude Haiku 4.5 never gave a made-up value with or without it,
and forced on it cost 4 extra turns in 26, which is why an API model is left free. `chat`
and every benchmark never check, so their requests do not change; its
benefit is the measurement owed.

**After a fold, the app hands the model what it no longer sees** (decided by the user on
2026-10-16: no lost information or context after a restart or a full window, through
Cogito Estella). On the long-memory probe (cogito-lab experiments/2026-10-17-long-memory),
qwen3.5-9b with 14 folds called `recall` 0 times in every run and answered 2-6 of 8 planted
values, declining the rest as never mentioned; 1b's finding again, that the model does not
know it has forgotten. So in a session that has folded, each turn the harness asks
Estella's record of the conversation with the person's message (`Recall.context_for`) and,
when the ladder's `ask` rungs answer from a message no longer in the window, adds those
sentences, each naming its message, as a harness note before the model runs. Nothing is
asked of the model. Read before choosing: arXiv 2511.17208 retrieves source-attributed
statements for each question before the model answers, and matches or beats strong
baselines on LoCoMo and LongMemEval_S with much shorter contexts (their claim); arXiv
2609.05441 found agents act on a correctly retrieved value only 55% of the time (their
number), so a value put in front of the model is not yet a value used. Only `serve` reads `[estella]
auto_recall`, on by default; `chat` and every benchmark never do, and lab goldens prove
their requests unchanged. Its measurement is the probe above, before and after.

**Images in a message ship in the app, inert on the benchmark** (decided by the user on
2026-10-17, "soportar imágenes ya", after a JPG was dropped silently and the model said it
saw no image). PNG, JPEG, GIF and WebP within Anthropic's limits (10 MB base64, 8000 px a
side; their vision guide, read 2026-10-17) are attached as themselves (`context.images`
reads format and size from the header, no image library). The text carries an
`<attached_image>` marker, which the thread, rewind, folds and the graph read; the message
carries an `ImageBlock` pointing at the session's content-addressed copy
(`ArtifactStore.stash_bytes`), so the journal and a fold's tail copy hold a path, never the
bytes, which a wire adapter reads only when it encodes the request. Claude gets an `image`
block before the words; llama.cpp an `image_url` data part. Whether the model sees images
is `Capabilities.vision`: every Claude model, `args.vision` on an entry, or a local
llama-server's own `/props` (`modalities.vision`), asked only when an image is attached so
no other session sends one more request. A model that cannot see one gets the marker with a
line saying so, and the chip says it first, in amber. A fold's summary never resends an
image, and its estimate counts one by Claude's patch rule. Shown in the real app: without
vision the model got the marker and no bytes; with `vision = true` the request carried the
105,964-byte PNG as an `image_url` part; a pasted screenshot went through. Benchmarks never
attach anything, so their requests do not change.

**A reply that only repeats itself, step after step, is NO_PROGRESS** (decided by the user
on 2026-10-17, "procede con el bug 1", after seeing it in the app). A model can narrate the
exact same thing every step while nudging one tool argument -- `find -name "*package*"`
then `*update*` then `ls | grep` -- so every call has its own `fingerprint` and the
identical-call streak (`max_identical_calls`) never fires, and `find`/`ls` exit 0 so
nothing counts as an error. In one QA session qwen3-coder-30b/gemma-4-12b spun
up to 9 steps on one preamble that way; to the person it reads as a stuck loop that happens
to "advance". `RunState.note_reply` now counts steps whose cleaned reply prose is
byte-identical to the previous step's. The second carries a notice in its tool result to
answer with what the turn found or change the approach (`_REPEATED_REPLY_NOTICE`), and
`check` stops at `max_identical_replies` (4). The window draws such a repeat only once: a reply that
repeats the turn's previous call-making reply word for word, before another call, is settled
empty live and left out of a reopened thread (`server.history.thread_items`); the model is
still sent every copy. That part changes only what is drawn. A stop at three was tried first and dropped:
in that same session the third identical reply was the web search that found the answer,
and the turn would have ended with none. `reset_repeats` clears the streak the moment the
workspace changes, so a real
edit->re-run->fix loop (which narrates something new each turn) is untouched. Empty prose (a
bare call, no narration) never counts. This changes what the agent does, so it is not a
deterministic fix; its measurement is owed. It is inert on the benchmark only if a measured
model never repeats prose verbatim across steps -- the goldens are unchanged (requests are
untouched; this is a stop decision), and the owed check is whether it fires on any recorded
benchmark run.

**A server the agent starts is left running, landed before a measurement** (asked by the
user on 2026-10-17, "arréglalo", after `python3 -m http.server 8888` spun in the app for
the whole 120 s timeout and was then killed). `ShellSession` waits as before, but once a
command has run 5 s it looks, every second, for a TCP port in LISTEN held by one of the
shell's descendants (read from `/proc`, in the shell's own network namespace). When one
listens, that shell is left running with its output drained into a bounded tail, a fresh
shell takes its place in the same directory, and the model reads the PID, the port and
`kill PID`. Closing the session stops every such shell. The 5 s is Coder's threshold for
backgrounding dev servers (coderd/chattool/execute.go, read 2026-10-17); Claude Code and
Gemini CLI leave the choice to the model (`run_in_background`, `is_background`), which a
weak model does not make, so here the harness decides from a socket. It acts on the
benchmark only where a task starts a server: 0 sessions in the 53 recorded runs did, and
the goldens are unchanged. Inside the benchmark sandbox each shell has its own network namespace, so a
server left running there cannot be reached from the next shell. Its measurement is owed.

**A reply that becomes a loop is cut, landed before a measurement** (asked by the user on
2026-10-18 after Qwen3.8-Flash-Next's 1-bit Coder build wrote "lo que lo lo" to the end of
its reply). `loop.chant` watches the streamed text with Gemini CLI's content-loop check
(packages/core/src/services/loopDetectionService.ts, read 2026-10-18: a 50-character window
seen 10 times, on average at most 250 characters apart, with at most 5 distinct stretches
between them; code, tables, lists, headings and dividers are not watched). When it trips,
the request alone is stopped, the reply is kept up to where the run of repeats begins, the
model is told once under the repair cap and asked again, and a second loop ends the turn
(NO_PROGRESS) on what the reply said before it. Over every recorded reply it tripped on 0
of 5,729 benchmark text blocks and, in the app's own conversations, on exactly the two loops
the person saw (`-o -name` repeated, "lo que lo lo"); its other 55 hits were the QA rig's
deliberate filler. It acts on the benchmark only when a reply loops, which no recorded one
did; the goldens are unchanged. Its measurement is owed.

**MCP servers and Agent Skills ship in the app, inert on the benchmark** (asked by the user
on 2026-10-24, to use REA from Cogito: "tiene que ser genérico"). Any stdio MCP server in
`[mcp.servers.NAME]` (Claude Code's `command`/`args`/`env`) has every tool registered as
`NAME__tool`, but a server can carry hundreds (REA: 207 tools, 3.4 MB of input schemas,
about 180k tokens if all were shown), so the harness shows at most `[mcp] max_tools` (6)
within `definitions_budget` (6,000 tokens): those the person's message ranks best by BM25,
then those recently called or found with `mcp_find`, the fallback search tool. That is
RAG-MCP (arXiv 2505.03275, read 2026-10-24: retrieval took selection accuracy from 13.62%
to 43.13% on their stress test and cut prompt tokens by over half; their numbers). Ranking
is by words, so a Spanish message against English descriptions ranks nothing and the model
has `mcp_find` alone. A tool that is not read-only and does not say it is non-destructive
(the MCP specification's default, 2025-06-18) is asked about before each call; REA marks 31
of its 207 that way. The short list is what the
prompt shows, not what a call may name: a call to any registered MCP tool runs even when it
was not among the few shown (`_runnable` vs `_exposed`), because naming a tool is the
discovery the list saves tokens on, and a native model is still held to the shown tools by
its grammar. For that grammar-bound model, a result -- above all an error -- often names
the tool to call next ("No app is open; call open_binary first"): the hub pins any tool of
that server the result names, so the next step shows a prerequisite the message did not
rank. Both found reproducing a REA session where a local 35B model called analysis
tools without opening a target first and could not recover, 2026-10-25. Skills follow the Agent Skills specification and client guide
(agentskills.io, read 2026-10-24): one folder per skill, with its `SKILL.md`, under
`.cogito/skills` in the project and the home directory (the person's choice), with
`.agents/skills` and `.claude/skills` read too, plus Cogito's own `extend-cogito`, which
says how to add a server or a skill. Their first sentences go in the `skill` tool's
definition (about 620 tokens for the fifteen on the author's machine). Asked to install an
MCP server, qwen3.5-9b had that catalog and ran the server in the shell instead, reporting
it installed; so the harness also loads, as a note after the person's message, the one skill
the message clearly matches by BM25 (best score at least 4.5 and twice the next, stopwords
left out; chosen on 25 messages, where it loaded for the five naming an MCP install or
reverse engineering and for none of fifteen coding requests: a hypothesis, not a
measurement). With it the 9B showed the entry, asked,
and wrote a working `[mcp.servers.filesystem]`. The app re-reads `[mcp]` and `[skills]`
for each new conversation, so what is added is there without a restart. `cogito chat`, and
so every benchmark task, registers neither without `[mcp] in_chat` or `[skills] in_chat`
(`COGITO_MCP_IN_CHAT`, `COGITO_SKILLS_IN_CHAT`), and neither table enters the configuration
fingerprint until then, so configured servers do not unpair recorded runs. Owed: whether
the shown tools and the skill catalog pay for their tokens, and how often the selection
misses the tool a turn needs.

**Other clients' MCP servers connect as written, inert on the benchmark** (asked by the user
on 2026-10-29: "tenemos que hacerlo compatible"). The Conexiones form reads what a README
gives for Claude Code, Codex, Gemini CLI, Claude Desktop, Cursor, VS Code or Zed: an install
line (`claude mcp add …`, `add-json`), its JSON, or a bare address. A pasted `claude mcp
add NAME -- npx …` had been saved with `claude` as the server, which then exited. Remote
servers follow the MCP specification (modelcontextprotocol.io, read 2026-10-29): Streamable
HTTP with the 2024-11-05 HTTP+SSE fallback (Transports, 2025-06-18), and OAuth 2.1 sign-in
(Authorization, 2025-11-25): protected-resource and authorization-server discovery in the
specification's order, PKCE S256 (refused without it), `resource` on every request,
dynamic registration, loopback redirect, `state`. Client ID Metadata Documents need an
HTTPS page Cogito does not host, so registration falls back to RFC 7591 or a configured
`client_id`. Live on that day: Context7 and DeepWiki answered over Streamable HTTP, and the
discovery read Notion's, Linear's and GitHub's sign-in servers (GitHub registers no client,
so it needs a token or a `client_id`). Tokens live in the owner-only `secrets.toml`; header
values never enter the fingerprint. The per-server «Cada uso / Solo cambios» choice was
removed the same day: only a tool that may change something is asked about. `chat`
registers MCP tools only with `[mcp] in_chat`, so the goldens are unchanged.
Servers start together in the background: a conversation waits `[mcp] connect_wait` (20 s,
a choice) and one not ready by then joins the next, and the Conexiones list never waits
(«Iniciando…»). Before, each started in turn under one lock, up to `start_timeout` (120 s)
each, and a Docker image that served HTTP inside its container held the app's start. The
thread that starts a stdio server lives as long as the server, because Linux delivers
`PR_SET_PDEATHSIG` when the starting thread ends, not the process.
A `docker run … IMAGE` server runs the way the image speaks (asked by the user on 2026-10-29:
"tiene que correr el docker automáticamente … y los casos erróneos también"). The
image the person pasted serves Streamable HTTP on port 8080 inside its container, declares
no `EXPOSE`, and its stdio mode fails on mcp 2.x, so the line as written never answered.
`tools/mcp/docker.py` checks the engine (installed, daemon up, socket allowed), pulls a
missing image on its own 15-minute clock, starts the container under a name it chooses and
sends `initialize` on stdin; meanwhile it reads the container's LISTEN sockets with
`docker exec … cat /proc/net/tcp*` (the host's `/proc/PID/net` was not readable here), then
the ports its output names. A listener means HTTP: the container restarts with that port
published on 127.0.0.1 and `/mcp`, then `/sse`, is asked; what worked is written to the
table (`http_port`, `http_path`) so the next start goes straight there (4.9 s first, 1.1 s
after, for that image). Containers are stopped by name on close and at exit. Each failure
says what is wrong: no engine, no daemon, no permission, no image, the container's exit and
its last lines, or neither stdin nor a port answering. The clients whose lines the form
reads run a `command` entry as stdio only, so this is our own design, not one read
elsewhere, and a hypothesis about images in general, checked on that image, `mcp/time`
(stdio) and a fake engine.

**A reply that announces a step and makes no call is sent back once, inert on the
benchmark** (asked by the user on 2026-10-25 after seeing a turn end on «Listo» with the
work half done). In the app (a long session on a local 35B model), right after the sixth
fold of a long turn, the model wrote «Let me disassemble the key methods ...
to understand the validation flow:» and stopped: 41 tokens, the server reported no
truncation, no call. The loop read it as the end of the turn. `loop.engine`'s
`_maybe_continue_announced_step` now sends such a reply back once -- no call, on any step (a
resumed session announced its step on step 1 too) -- asking the model to make the call or, if
done, to answer; a second announcement in the turn is accepted, and the notice is read back as
the harness's, not the person's (`readback.is_harness_notice`). Widened on 2026-10-25: the
announcement does not always end in a colon. «Let me find the two functions
using REA and then run the script» ended on «Listo» with nothing done. So besides a
colon, a reply is sent back when its first line opens by announcing a next action in the first
person (`_ANNOUNCED_ACTION`: «Let me …», «I'll …», «Voy a …», «Déjame …», «Continuando …», and
the like; «let me know» is excluded). The openers are kept narrow against false positives:
over the same 1,358 benchmark turns the broader set it was first tried with fired on two
claude-haiku-4-5 conclusions («I need to stop here», «I need to be direct: …»), so «I need to»
/ «necesito» and the restatement markers were dropped; the tightened set fires on 0.
Gemini CLI decides the same question with an extra model request after every turn without a
call (nextSpeakerChecker.ts, read 2026-10-24: "If your last response explicitly states an
immediate next action you intend to take" -> the model speaks next); this is a fixed test
that costs no request when it does not fire. It changes what the agent does, so it is not a
deterministic fix. It is inert on the benchmark: over 10,083 recorded WALs it fires on 0 of
1,680 ended turns, and the goldens are unchanged (this is a stop decision; no request
changes). In the app's own WALs the widened guard fires on 14 of 62 ended turns (5 on the
colon, 9 on an action opener), every one an announcement left undone, across qwen3.6-35b and
qwen3-coder-30b in one project, dolphin3-qwen25-3b, gemma-4-12b and the ollama-qwen2.5-3b turn
in MechCardGame («Let me continue by enhancing the core part data:»). `chat` runs it too, but
with no measured model known to end a turn this way its suite comparison is owed only if one
does. A separate problem the same session showed is not addressed here: with a 32,768-token
window the fold freed almost nothing (step 42 measured 25,009 tokens in, step 43 after the
fold 23,743), so the session re-crossed `compact_at` (0.75) every one to four steps and
folded six times in nine minutes. The tail it copied held REA results of 5,000 to 16,000
characters; how the 23,743 tokens split between the system prompt, the tool definitions,
the seed and the tail is not measured. Bounding the tail on every fold was declined in the
context-fit design (2026-10-10) because it changes benchmark folds; it is the small-window
context work, decided on the long-memory suite.

**The context ring is hidden for a Claude model whose window the catalog does not know,
inert on the benchmark** (asked by the user on 2026-10-24). The desktop context ring reads
`Capabilities.context_known`; the Anthropic dialect left it at its default (true), so a
Claude model `_TRAITS` does not recognize showed a percent of the 200,000-token fallback
guess, while a local model with no `ctx` correctly showed nothing. `AnthropicProvider`
now reports `context_window_known(entry)` as that field (a recognized model or a declared
`ctx` is known; anything else is not), the only reader of which is `Engine.context_status`.
Nothing sent changes: `max_context` is the same figure and a window a refusal names is still
learned. The byte-identity goldens are unchanged. The orb's state is also no longer drawn as
text under it (the «En reposo / Pensando / Trabajando» pill removed, the state kept only as
the orb element's accessible name), a renderer-only change.

**The fold shrinks a large tool result it keeps verbatim, in the app** (asked by the user on
2026-10-25: a real fix for the post-fold stall, not the `_maybe_continue_announced_step`
backstop). The root cause of a weak local model announcing a step and stopping is the
handover: `compact.py` keeps the last few messages whole, so on a 32k window one big tool
output (an REA dump, 13-16k chars in that session) keeps the seed large, the
session re-folds every few steps, and the model, given a bloated seed, restates its plan and
stops instead of acting. `compact.shrink_tail` re-clips each kept tool result over
`handover_result_tokens` down to that many tokens (head+tail plus a pointer to the whole,
reusing `budgets.reclip`), which stays readable with read/grep and searchable with `recall`.
Read before choosing (CONTRIBUTING §6b): JetBrains "The Complexity Trap" (arXiv 2508.21433 --
masking old observations matches summarization at about half the cost, their claim); Gemini
CLI truncates old tool outputs to ~2 KB and protects the 3 newest turns; OpenAI Codex caps
kept history at 20,000 tokens; Anthropic context-editing clears old tool results keeping ~3.
The shared pattern is to shrink the old tool outputs carried forward, not copy them whole;
this is the small-window case the 2026-10-10 context-fit decision deliberately left out of
the always-on tail cap. `handover_result_tokens` is 0 by default, so `chat` and every
benchmark fold byte for byte as before (the byte-identity goldens are unchanged); only the
app opts in, at 500 tokens (`cli._build_engine`, APP-ONLY). Its measurement is owed and is
the point: the long-memory suite and `bench probe` (which reproduce the post-fold stall)
decide whether the stall rate drops without a quick-suite regression. This is candidate 1 of
the root-cause fix; the verbatim-tail token cap on every fold and the literal budget are the
next candidates, each measured alone.

**Three failing calls in a row get a notice, not a stop, in the app** (asked by the user on
2026-10-26: "no se debería de detener, si fallas reintentas"). `max_consecutive_tool_errors`
(3) ended the turn on any three tool failures in a row, even three different attempts: in 5
of 65 turns of one project a weak model was cut off that way, each call a new path or argument,
none a repeat. OpenHands' stuck detector flags only the same action failing 3+ times
(docs.openhands.dev/sdk/guides/agent-stuck-detector, read 2026-10-26), and Gemini CLI's loop
check only identical calls (loopDetectionService.ts, `TOOL_CALL_LOOP_THRESHOLD` 5, read
2026-10-26); neither stops on different failing calls. In the app the streak now appends
`_TOOL_ERRORS_NOTICE` to the failing result (the errors say what was wrong; look the path or
argument up, or ask the person) and clears the streak, up to `max_tool_error_notices` (3) times
a turn; the next streak stops as before. A repeated identical call is still stopped by
`max_identical_calls`, and `max_steps` bounds the rest. It is 0 by default, so `chat` and every
benchmark stop exactly as before and the goldens are unchanged. Its measurement is owed.

**A turn in the app has no time or step limit** (asked by the user on 2026-10-29, after a turn
ended on «Se acabó el tiempo»: "no debía parar"). A long turn on cogito motoris ran 42 steps and four folds and
stopped at the 30-minute `wall_clock_seconds`; 5 of those minutes were an approval the person
was reading and 5.5 one long command. The person watches an app turn and has the stop
button, so the app sets `wall_clock_seconds` and `max_steps` to 0, which means none, and the
prompt then shows no steps left. What still ends an app turn on its own is a real loop: the
same call (`max_identical_calls`), the same reply (`max_identical_replies`), a reply that
repeats itself (`loop.chant`), or failing calls after their notices. `chat` and every
benchmark keep 60 steps and 1,800 s, so their stops and requests are unchanged.

**File tools expand `~`, and an empty glob says the name is not there** (asked by the user
on 2026-10-25, "ayúdame a que esos errores no pasen", after a turn of failed calls in the
app). `read`, `write`, `edit`, `glob` and `grep` took `~/x` as `<project>/~/x`, so a home
path failed with "does not exist" while the same `~` worked in `shell`;
`project_files.resolve_path` now expands it as the shell does and resolves everything else
as before. Over 364 recorded sessions on the author's machine one call used `~`, and it
failed. That part is a deterministic fix. The second part is not: an empty `glob` reused
grep's message, which calls the pattern a regular expression. That is false for a glob, and
in the app a model trimmed the same file name three ways until `max_identical_calls`
stopped the turn. It now says no file by that name is under the folder, that hidden and
.gitignored files are skipped, and that repeating the search will not find one. In the same
sessions 139 of 217 globs came back empty, and 77 of those were followed by another empty
glob. Grep's message is unchanged. It acts on the benchmark wherever a glob is empty, so its
suite comparison is owed.

**Cogito stops starting llama-server** (decided by the user on 2026-10-27). The lab starts
it and gives Cogito an OpenAI-compatible host with `args.server_extensions = true`; the
byte-identity goldens are unchanged. The run header changed (`[local]`, GGUF fields,
`PROBE_VERSION` 5), so runs before it do not pair with runs after it: one fresh control run
per model.

**The model probe and profiles are removed** (decided by the user on 2026-10-30: "quita
todo lo que tenga que ver con eso que no sea crítico en cómo funciona la app"). The app's
aptitude marks went on 2026-10-26; now `cogito models probe`, the background prober, the
stored profiles and the `[models]` table go too. Profiles were off by default and never
accepted under this section, so every session already ran the off path, and a session's
settings, request options and tools are unchanged; the byte-identity goldens are
unchanged. A model's `pin` table keeps only `grounding_strict`. `chat --json` no longer
reports `profile`, and the lab records every run as `profile: off`.

**After a fold the person's latest request leads, in the app** (decided by the user on
2026-10-30: "le decía a qwen, haz otra cosa ... pero todavía realizaba procesos antiguos";
"la detección automática, es lo que tú haces"). A message sent mid-turn was folded as a bare
`>` line under the first request, still marked `[working on this now]`; a request cut short
before a newer one read as unfinished work to resume; and the handover request never said
the latest message sets the goal. With `[budgets] fold_latest_request`, which only the app
turns on (`compact.changed_course`): the amended request is marked as changed by the
messages under it, which carry a line saying the later one wins where they conflict; a
request cut short and followed by another is marked not to be resumed unless asked; and the
handover request gains one rule, that `goal` and `next_step` are what the person wants now.
No extra model call decides it: where the person changed course is a fact the harness
holds. A conversation that never changed course folds as before. Codex keeps user messages
verbatim with the newest last and has an open report in the same area
(github.com/openai/codex/issues/21291, read 2026-10-30); goal drift with context length is
measured in arXiv 2505.02709 (their numbers). Shown in the real app on the QA rig: after a
mid-turn message, both later fold requests carried the rule and the next seeds the mark.
`chat` and every benchmark fold byte for byte as before (the fix golden, which includes a
steer, is unchanged). Its measurement is owed: a long-session task where a mid-turn change
of course meets a fold.

**Only `<tool_call>` is read in the text; other call forms are answered, not run** (decided
by the user on 2026-10-30, with the two forms shown side by side: "debería ser la normal y
quitar la llamada escrita como texto"; then "no quiero que un flujo se corte a la mitad solo
por eso"; then "haz lo que creas mejor", per-model harness). Cogito now targets Cogito
Motoris (qwen3.8-flash-motoris) and Claude API models, which send native `tool_calls`; the
live catalog sets no `native_tools = false`. Across every app WAL on the author's machine,
text extraction fired only for models no longer in the catalog (`fenced_json` hermes4-14b
11, `embedded_json`/`bare_json` qwen25-coder-14b 4, `xml_tool_call` qwen3-coder-30b-raw 2),
never for qwen3.8-flash-motoris; the benchmark models send native calls. Kept: native calls
and their argument repairs, and `repair.xml_tool_call`, the Qwen/Hermes chat-template form,
in case a server leaves it in the text instead of converting it (no extra request). With it
stay what serves it: its cut-off check, a `<tool_call>` repeated in one reply running once,
the window showing it as its tool row only (live and from the store), and the tool list
described in the prompt for an endpoint without native tools, which asks for that form.
Removed: `xml_function`, `python_tag`, `claude_invoke`, `fenced_json` (and its undelimited
refusal), `bare_json`, `pythonic_call`, `embedded_json`, `tool_response_echo` with
`strip_result_framing` and the invented-result answer. Any other form that clearly names a
registered tool (a ```json or unlabelled block, a reply that is one fenced block, a bare
object, `<function=...>`, `<invoke name=...>`, an unclosed `<tool_call>`) is recognised by
`repair.text_call`, never run, and answered with the repair prompt under its cap, so the
turn goes on; prose, examples in another language and unknown names are left alone, as
before (bug 47). Lab: a reply holding only a fenced `read` gets the repair message, the
turn continues and the native call that follows runs (fails on the old extraction). Inert
on the benchmark's measured models (native calls); the truncated-call golden is compared
for its native session only, since its text session's calls were bare JSON.

**Qwen's `<function=...>` body is read, beside native calls too** (found in the app on
2026-10-31). qwen3.8-flash-motoris wrote a `<tool_call>` with Qwen's own body,
`<function=fetch_results><parameter=pid>2182</parameter>...`, then a native `shell`
call in the same reply. llama-server converts a `<tool_call>` only for a tool the request
listed; this one named an MCP tool the step did not show, and without its server prefix
(`Server__fetch_results`), so it stayed in the text, and Cogito, which read text
only when no native call came, never ran it and drew the XML as the answer. In that
session's record 3 replies held a `<tool_call>` beside a native call, none alone. Now
`xml_tool_call` reads that body as vLLM's Qwen Coder parser does
(rust/src/parser/src/tool/qwen_coder.rs, read 2026-10-31: one wrapping newline off each
value, values converted only by their declared type), `normalize.extract` reads the
`<tool_call>` blocks left in the text beside native calls and runs them first,
`resolve_name` maps a bare MCP tool name to the one `SERVER__name` that ends in it (two
servers with the name: not guessed), and the window hides such a call as it hides one read
alone. A written call to no tool beside valid ones is not reported, as for any failing call
beside valid ones. Lab: a reply with that call and a native one runs both, with `pid` as a
number, and draws neither as text (fails before). On 2026-11-01 the same model wrote a
`<tool_call>` for `kill_process`, which no server has: the harness answered "unknown tool"
and the turn went on, but the window drew the XML as the answer, because only calls to a
registered tool were taken out of what is shown. Now every closed `<tool_call>` the
extractor reads is left out of the window, live (`Extraction.written`) and read back from
the store, whatever it names; the transcript keeps it as written. Only what is drawn
changes. Inert on the benchmark's measured models,
whose replies hold no `<tool_call>` text; the goldens decide.

**A permission card in the app waits until it is answered** (asked by the user on
2026-10-31: "no debería salir omitiste cuando tardó en contestar una solicitud"). A guard
question (a deletion, an MCP tool that may change something, a package install) and a
component's permission card were refused after 300 s, and the window drew «Omitiste» for a
person who had only been slow to answer. They now wait without a deadline, as the budget
pause already did and as a turn in the app has no clock since 2026-10-29: «Detener» and a
closing window still end the wait, nothing runs while it lasts, and the shell already moves
a command's deadline by the time the person was kept waiting. The `rm` shim waits as long as
the broker; a broker that goes away closes its socket. Only the app asks these questions
(`chat` and the benchmark have no window), so their requests do not change. Lab: a wait
outlasts the old deadline and takes the answer, «Detener» and a closing window end it, and
the window approver asks for no deadline (fails before).

**A web search asks only the open web** (decided by the user on 2026-10-31: first "Quitar
MDN", after the model reported its searches returned MDN pages instead of forums, then
"puedes dejar la web abierta solamente"). The chain asked developer APIs first (Stack
Exchange for every query, the project's package registry, MDN in a project with web files,
GitHub) and went on to the open web only when they brought fewer than three results. Those
APIs match loosely. MDN's search answers any query with its own pages ("card game banlist
october 2026" returned Firefox release notes and `will-change`, asked live that day), and
its seven or eight results met the threshold: in one session 57 searches in a
row were answered by MDN alone, and none of its 449 results held a third of the query's
words (the best 27%). With MDN removed, a real search on the QA rig from a project with a
`package.json` was answered by npm alone with six unrelated packages (supabase, mixpanel),
for the same reason. So the chain now asks only the open web: the person's SearXNG, else the
app's own SearXNG with its rotation, then DuckDuckGo while fewer than three results are in;
Stack Exchange, the registries, GitHub, MDN and Wikipedia are no longer asked, `site` is
always sent as `site:`, and a cached result from a removed source is not reused. Reading a
Stack Exchange question the search found still goes through its API (`web_fetch`). Only
`web_search` changes, which `chat` and the benchmark register only with `[web] in_chat`, so
their requests do not change. Lab: a project with web files and a `package.json` asks none of
the removed sources, and cached hits from them are not reused (both fail before).

**Tavily's and Firecrawl's keyless search back SearXNG up** (decided by the user on
2026-10-31: "hay que evitar que falle lo más posible", then "Sí, añádelos"). In the app's
records the local SearXNG answered 104 of 105 searches (the other was cancelled), but when it
is not running yet, or every engine it asks is blocked, only DuckDuckGo was left, and it stops
for the session on its first block. Both APIs answer a POST with no account or key, free and
rate-limited per IP with unpublished numbers (docs.tavily.com/documentation/keyless, read
2026-10-31: the `X-Tavily-Access-Mode: keyless` header; firecrawl.dev/blog/
firecrawl-keyless-launch, 2026-06-16: "capped per IP address each day"). So each is asked
only while fewer than three results are in, Tavily first, then Firecrawl, then DuckDuckGo; a
refusal rests the source (`Budgets`), as for any other. Live on that day: Tavily answered on
topic in about a second; Firecrawl refused the author's machine as "a VPN or proxy" (403),
which the chain treats as a block. A query still leaves the machine scrubbed of the person's
user, home and host names, as before, now to these two companies too. LangSearch and the
paid APIs in the awesome-llm-web-search list were read and left out: all need an account. The
pinned transport now carries a request's body, which a GET never had. Lab: without SearXNG
Tavily answers and nothing else is asked; a refused Tavily falls to Firecrawl, both refused
to DuckDuckGo; enough from SearXNG spends no keyless request (6 of 7 fail before).

**A message sent mid-turn is answered and the work goes on, in the app** (asked by the user
on 2026-10-31: "lo más parecido a como te comportas al manejar múltiples mensajes"). A steer
was wrapped as "Take it into account from here on; it may change what you do next", which
reads every message as a change of plan, so «¿cómo va?» could end the work it asked about;
after a fold it was also marked as the request that replaced the first. Read before
choosing: Claude Code 2.1.304 hands its model such a message after the next tool result as
"The user sent a new message while you were working: ... Address the message above as you
continue this turn." (that session's own transcript, read 2026-10-31); Codex records it as a
plain user message after the tool outputs (codex-rs/core/src/session/turn.rs); Gemini CLI,
behind its off-by-default `modelSteering`, asks to "Re-evaluate the active plan"
(packages/core/src/utils/fastAckHelper.ts), read 2026-10-31. With `[budgets]
steer_continues`, which only the app turns on, the steer carries Claude Code's wording plus
what addressing it means ("answer it, and keep working unless it changes what you should
do"), and the fold says a question among the messages does not change the request.
`readback` reads both wrappers, so older sessions reopen as before. Shown in the real app on
the QA rig: the request carried the new wrapper and the window drew «¿cómo va?» as written.
`chat` and every benchmark send the old wrapper (the fix golden, which includes a steer, is
unchanged). Its measurement is owed: whether Motoris answers a mid-turn question and finishes
the task, against the old wrapper.

**A fold resets the identical-call count, in the app** (asked by the user on 2026-10-31, "sí
hazlo, corrígelo", after a long turn ended on «Se detuvo sin avanzar»). On Motoris's
32,768-token window a fold leaves about 10k tokens (5.5k fixed, the rest the handover), so
that 48-step turn folded four times; one `sed` read ran at calls 11, 24 and 49, each in a new
window, with a fold and a dozen other calls between them. `max_identical_calls` (3) counted
it over the whole turn, and only a workspace change or a steer reset the count, so reading a
file again after the fold had dropped it stopped the turn as a loop. In that session's 2,027
shell calls, 16 repeated a command of the same turn and 12 of those had a fold between them.
OpenHands and Gemini CLI flag only identical calls in a row (read 2026-10-26, above). With
`[budgets] fold_resets_repeats`, which only the app sets, a fold calls `reset_repeats` as a
workspace change does; three identical calls inside one window still stop the turn. `chat`
and every benchmark count as before, so their stops are unchanged. Lab: a read made once in
each of three windows ends the turn normally, and three in one window still stop it (the
first fails before). What it does not fix: the window itself, which makes the model re-read;
a larger context for Motoris is the measurement owed.

**A Motoris entry takes its window from the engine config, and its thinking budget from
the first request** (asked by the user on 2026-10-31: "revisa lo nuevo de cogito motoris
... e intégralo"). Motoris's setup moved this machine to the trained 256K
(cogito-motoris b081c66f: the KV cache streamed from RAM, 32K cells per layer in VRAM;
their numbers: decode 75-88 tok/s at both sizes, needle 9 of 9 up to 250K), and the run
config says `--max-context 262144`, but `models.toml` still carried the `ctx = 32768` the
connection screen copied when the entry was saved, so Cogito folded at about 24.5K. Now a
`serve = "motoris"` entry's `ctx` is the config's `--max-context` whenever the config can
be read and names one (`config.models.motoris_max_context`); a stale `ctx` no longer
wins. Second: the step's thinking budget (`max_reasoning_tokens_per_step`, 2048) reached
Motoris only after a reply had reasoned, because Cogito asks `/apply-template` whether a
model thinks and Motoris answers 404. Motoris reads the budget under llama.cpp's name too
(serve/server.py `reasoning_budget`), and its Qwen thinks by default ("high",
docs/DETAILS.md), so a Motoris entry now always sends it, unless the request turns
thinking off. One request each on a hard prompt, temperature 1, `max_tokens` 4096, so a
sample, not a measurement: no budget thought 6,652 characters in 43.8 s; 2,048, 4,673 in
30.5 s; 256 under either name about 650; `reasoning_effort: low` 7,639 (the levels are
instructions the model was trained with, not a limit, as Strata's docs say); `none`, 0 in
23.1 s. Only entries Cogito starts are touched; the benchmark's llama-server entries send
the same bytes, and the goldens are unchanged. The owed measurement is tokens and wall
time per app turn at 256K against 32K.

**The composer chooses how much the model thinks, in the app** (asked by the user on
2026-10-31: "el control de la inferencia tiene que estar aquí", pointing under the
message; then "un solo símbolo, tal vez un trueno"). A bolt beside the skills picker,
whose look is the level (struck, outline, pale fill, lit blue) and whose name is its
tooltip, offers four levels, kept per window: «No» (`thinking: "off"`, the chat template's `enable_thinking` off), «Normal»
(nothing sent: the session's own `max_reasoning_tokens_per_step`), «Más» (`"long"`,
`long_reasoning_tokens_per_step`, 8,192, a choice, held under the step's output so a
quarter of it, at least 512 tokens, is left to answer, and never below «Normal») and «Sin
límite» (`"free"`, no budget, so Motoris keeps a quarter of `max_tokens` for the answer).
A message sent as a steer that becomes a new turn, because the turn ended first, carries
the level too. It is a budget, not Strata's
`reasoning_effort`: on the sample above `low` thought longer than the default, and
Strata's docs call the levels trained instructions, not a limit. `/models` says which
entries take a budget (`thinking`, `ModelEntry.takes_server_extensions`), and the button
shows only for those. `EngineSession` reconfigures the provider for the turn and restores
the session's own options on a turn without a level. Shown in the real app on the QA rig:
«No» sent `enable_thinking: false`, and the next turns on «Normal» sent neither field.
`chat` and every benchmark send no level, so their requests do not change. Whether people
pick a level, and what each costs in time on Motoris, is not measured.

**The bolt sets Claude's effort, and the app keeps the newest Claude models in the
catalog** (asked by the user on 2026-10-31: "¿y funciona para las APIs de Claude?", then
"hazlo y revisa que también actualice los modelos"). Claude takes no token budget on its
current models; it takes `output_config.effort` and a thinking switch, per model (the
claude-api reference bundled with Claude Code 2.1.304, cached 2026-10-06, "Thinking &
Effort"). `ModelTraits` now carries each model's effort levels, its default and how it is
switched off, and `AnthropicProvider._effort` maps the composer's level: «No» switches
thinking off (`disabled`, or `between_tools` on Sonnet 5.5, where `disabled` is a 400), or,
on a model that always thinks (Fable 5.x, Opus 5.5), sends its lowest effort; «Más» is one
level above the model's default (`medium` on Opus 5.5 and Haiku 5.5, `high` elsewhere);
«Sin límite» is its highest, and at `xhigh` or `max` the request asks for at least 64,000
output tokens, as the reference requires; Haiku 4.5, with no effort, gets a token budget
instead. «Normal» is sent as `normal` and turns thinking on at the model's own effort: before,
Cogito switched it off on Claude unless an entry set `reasoning = true`, so «Normal» and «No»
sent the same request. A model whose levels are not known gets no effort, since a wrong one
is a 400. A fold's handover never takes the turn's level: at `max`, or with a budget of three
quarters of its 1,400 tokens, the summary would be spent thinking. `chat` and every benchmark
send no level, so their requests are as before; Haiku 5.5's day cost is summed per request,
since its second tier is per request. Sonnet 5.5 and Haiku 5.5 joined the traits and the price table (Haiku
5.5 with its second tier above 100K prompt tokens, which `Price` now carries). Then, when
the desktop app starts its core, `provider/claude_models.py` asks the Claude API for its
model list (free) with the key a Claude entry already uses and appends the newest model of
each family the catalog lacks, through `append_entry`, so every other entry stays byte for
byte; nothing is removed. Only the newest per family, as the person chose («generación
actual»). `chat`, the suite holder and every benchmark never run it. Not tried live: the
key the catalog names was refused (401) on 2026-10-31, so the request shapes rest on the
reference and the lab's tests, and the owed check is one turn per level on Haiku 5.5 once
a working key is in place.

**A skill that names a switched-off MCP server is not offered** (found on 2026-10-31, the
person: "REA está apagado pero veo que el modelo está haciendo escaneos ... no debería
envenenar las instrucciones"). With REA off in Conexiones, `reverse-engineer-anything` ("...
with REA") was still in `skill`'s catalog every step and in reach of the automatic load.
That session's record holds no REA call, server instruction or loaded skill: the scans were
the model's own shell work on a file it was asked to extract. Still, a skill for tools the
session does not have reads as an invitation to do that work by other means, so
`skills_for` now leaves out a skill whose name or description names a switched-off server as
a whole word, in the catalog and in the composer's picker alike. On the author's machine it
hides that one skill of fifteen.

**In the app, a command that outlives its timeout is moved to the background, and its end
reaches the model** (asked by the user on 2026-10-31: "cogito puede saber cuando un modelo o
terminal que maneje termine ... después vuelve a comunicar al modelo para los pasos
siguientes"). The shell killed every command at its timeout (120 s by default) unless it
listened on a port, so a 30 GB download died or the model slept in loops checking a file
size. Read before choosing, all on 2026-10-31: Claude Code moves such a command to the
background and "re-invokes you when it exits", in a turn of its own when idle, with a notice
that no human input occurred (its tools reference and changelog, 2.1.205 and 2.1.234);
Gemini CLI injects completions only when configured and labels them data
(`executionLifecycleService.ts`); Codex (`unified_exec`), OpenHands (`terminal_session.py`),
Cline and Aider leave the model to poll. Here the harness decides, as for servers
(`ShellSession(background_at_timeout=...)`, only the app sets it): the command keeps running
in its own shell, the model reads its pid and that it will be told, and is asked not to poll.
When it ends, `on_exit` builds a report (the command, its exit code or that it was stopped,
its last 40 lines, at most 4,000 characters; choices) and `Engine.notify` queues it. A running
turn reads it at its next step, and a reply that answered just then goes on; with no turn
running the server wakes one (`Engine.wake`, `_maybe_wake`), opened by the report alone and
adding no instruction, at most `MAX_WAKES` (10, a choice) in a row without a message from
the person, and never after «Detener». The report says it is the harness's and that the
output is data, not instructions (`_BACKGROUND_NOTICE`), and the window draws a line where
it arrived. Closing the session stops the commands without reporting them. `chat` and every
benchmark kill at the timeout as before, so their requests do not change. Shown in the real
app on the QA rig: a 6-second command with a 2-second timeout was moved, the turn answered,
and four seconds later a turn opened with its report and went on. A review of the change
found, and the lab now covers: the pid is the shell that leads the command's process group,
so the hint is `kill -- -PID` (plain `kill` left the command running); only a command moved
at its timeout is reported, never a server the model stops itself; a command that ends right
at its deadline is finished, not moved (its end marker was being swallowed, and the report
never came); the end is reported at the marker, not when a child it started lets the pipe
close; «Detener» is checked before the timeout; no turn is woken while a provider failure
waits to resume, after «Detener» or a budget stop, or for a conversation that was reset; a
woken turn's end is recorded against its report, not the person's last request; and a
message sent just as a woken turn starts joins it as a steer instead of failing. One gap is
open: a deletion a background command asks about pauses the deadline of the command in the
foreground too, since the guard's waiting clock is the session's. Whether models stop
polling, and how often a woken turn is useful, is not measured.

**In the app, the model can see the screen and use the computer** (asked by the user on
2026-10-31: "¿puede tomar capturas de pantalla de mi escritorio ... así como lo haces tú?",
then "que también tenga herramientas para controlar visualmente la computadora ... manejar el
DOM ... mouse, dar click"). Three pieces, researched first (cogito-lab
research/2026-10-31-computer-use, all read 2026-10-31):

- A tool result can carry images (`ToolResult.images`, `ToolResultBlock.images`, journaled
  by path like an attached image). Claude gets them inside the `tool_result`; llama.cpp's
  dialect, whose `tool` message is text, gets them in one user message after the step's
  results, never between two tool messages. The newest three are sent
  (`RESULT_IMAGES_KEPT`, Anthropic's best-practices post of 2026-05-13 keeps three), and
  older ones are left out five at a time (below); a fold's
  summary never resends one; a model that cannot see is told. An MCP server's image parts,
  which were dropped, now reach the model too.
- `computer` (`tools/desktop`): screenshot, zoom, clicks, drag, scroll, type and keys, through
  xdg-desktop-portal: the Screenshot portal with `interactive=false` and RemoteDesktop with
  screen sharing, `persist_mode=2` and a saved restore token, so KDE asks once and then only
  shows a notification while a session runs (xdg-desktop-portal 1.22.1, portal-kde 6.8.2,
  KWin 6.8.2 sources). KWin's own D-Bus would capture and inject with no prompt; it is not
  used. Coordinates are a 1000x1000 grid over the screen looked at, as Qwen-VL answers
  (arXiv 2511.21631); Agent S4 measured Qwen3.8 at 0 of 6 targets asked in raw pixels and at
  50% on its grid against Claude Sonnet 5's 78% (their gui.py, their numbers), so every
  action returns a fresh screenshot, at most 1280 wide, to check. Claude's native
  `computer_toolset_20260801` is not used yet; the one tool serves both.
- `browser` (`tools/browser`): playwright-python's `ai` accessibility snapshot and refs
  (Playwright 1.64), the engine playwright-mcp uses, but not that server: through the MCP
  hub its screenshots were dropped, BM25 would hide its tools between steps, and a full
  snapshot of a real page measured 15,000-23,000 tokens, which a 32K window cannot take. So
  `snapshot` shows the interactive elements under the tool's budget, `find` returns lines that
  match words, actions go by ref, and `screenshot` returns the page as an image. Playwright's
  Chromium downloaded on first use; since 2026-11-05 the tabs are the app's own (below).

Each tool is asked about once a session and never remembered past it
(`ExternalTool.session_only`), and the desktop's portal asks once more for the screen. Once
allowed, `computer` acts as the person: it can type into a terminal or press a button of
Cogito's own, which the guard's shell and file rules do not see; «Detener» stops it, and the
approval lasts the session only. A review of the change found, and the lab now covers:
result images reached a model that cannot see them after the picker moved the conversation
(now left out, the marker kept); the session's close callbacks were called with an argument
the tools did not take; a zoom's grid, a «+» key, a stop while typing, a partly shared
desktop, a closed tab, a stale ref (which waited the full timeout) and a URL without a
scheme. App only: `chat` and every benchmark
register neither, so their requests do not change. Lab: the encoders, the journal, the
fold, the grid mapping on two monitors with a fake portal, and the browser on a real headless
Chromium; shown in the real app on the QA rig, the browser card and a page's refs. The live
portal flow on the author's KDE Plasma 6.8, once the person had accepted its two dialogs: a
screenshot of both monitors (3840x1331) in 0.2 s; RemoteDesktop started in 7.5 s and saved
its token, and the next session restored it with no dialog; the pointer moved where it was
sent (two screenshots differ from that pixel on). The first try had timed out with nobody
at the desktop, and showed the response signal needs a bus match rule, now added. Whether a ref snapshot beats a screenshot for Qwen3.8-Flash, and how well it clicks,
is the measurement owed.

**A step reuses the prompt Motoris already read** (asked by the user on 2026-11-01: "cada
acción tarda mucho ... ¿hay forma de optimizar?"). In the app's first real computer-use
turn, each action took 0.3-1.2 s and each model step 10-39 s: 6-11 s before the first token,
then the thinking. Motoris's log said why: at 120K tokens, "121467 tokens = 106264 reused +
15203 read in 10976 ms", and the read grew a step at a time until it reset near 18K. Strata's
model is hybrid, so it resumes only at a saved checkpoint, taken at a prompt's last turn and
every 16K tokens (cogito-motoris docs/DETAILS.md and generate.cpp, read 2026-11-01). Two
things broke every turn checkpoint. Each request ends with the step's status turn ("Now:
..."), which the next request does not have; text-only sessions showed it too, with reuse
stuck at the end of the system prompt. And one screenshot was dropped per step, which changed
the prompt three steps back. So Cogito now starts Motoris with `STRATA_CACHE_MESSAGE_BOUNDARY=1`,
which also saves a checkpoint before a short last turn (their doc; the prompt is the same),
unless the person's environment sets it. And older result images are left out five at a time,
as Anthropic's computer-use demo does to keep its prompt cache
(`_maybe_filter_to_n_most_recent_images`, read 2026-11-01), so three to seven are sent. On 20
encoded steps, a request began with the previous one minus its status turn in 2 of 19 steps
before and 16 of 19 after. Where a checkpoint did match, the same log shows 1.3-2 s before
the first token (397 tokens read in 1.29 s); the time per step after this change is not
measured yet. `chat` and every benchmark send no result images and start no
Motoris, so their requests do not change. What is left is the thinking: 671 tokens a step on
average, 8.3 s.

**In the app, the model says in a few words what each call is for** (asked by the user on
2026-11-01: "muy corto y breve ... voy a ejecutar esto para ver qué hay dentro de este
archivo y luego ejecuta la acción", without spending many tokens). The identity's last line,
"Say what you did, not what you are about to do", becomes, in a core the app owns
(`LoopSettings.preambles`): before each tool call, one line in the person's language of at
most 12 words saying what it does and why, building on the last result, with the call in the
same reply; related calls share one line. That is Codex's "Preamble messages" rule ("8-12
words for quick updates", grouped, "connect the dots with what's been done so far";
codex-rs/protocol/src/prompts/base_instructions/default.md, read 2026-11-01), except that
Codex leaves trivial reads out and the person asked for every call. Building on the last
result also keeps the line from repeating word for word, which `RunState.note_reply` counts
as a loop. `chat`, every benchmark and the lab's suite holder keep the old line, so their
requests do not change. It changes what the model does; its cost in tokens and whether the
lines stay short are the measurement owed.

**`web_fetch` reads any address** (decided by the person on 2026-11-01: "no bloquees eso, sí
debería funcionar ... y no solo para github, para cualquier dirección"). It read only the
public addresses the conversation held, and a link inside a fetched page only on that page's own
host, as Anthropic's `web_fetch` does since Simon Willison showed links leaking a user's
details through which ones the model followed (2026-07-15,
simonwillison.net/2026/Jul/15/claude-web-fetch-exfiltration/). In one session in
the app the model was shown `github.com/OWNER/REPO/blob/0.7/ENVIRONMENT.md` and asked for its
`raw.githubusercontent.com` copy, which was refused as never seen, as an issue number it had
written itself had been earlier. The same day the person removed the other three
("quita esos bloqueos"): private, loopback and link-local addresses are read (a plain http
address to one is kept, since a local server rarely speaks https, `Guard.is_private`); a
user name and password in an address are sent as basic authentication, and a parameter
named like a secret is sent as written; and `[web] robots` is off by default, so robots.txt
is not asked unless the person turns it on. What `web_fetch` still refuses is what is not a
web address, an address over 2,000 characters, and the hosts the person blocks or leaves
out (`blocked_hosts`, `only_hosts`). `web_fetch` is shown whenever the web is on, no longer
only once an address has appeared. The defences given up are against exfiltration (a model
a page has misled can put what it read into an address it writes) and against a page
steering the model to this machine's or its network's services, including a cloud
instance's metadata address; the shell could already reach both with `curl`. `chat` and
every benchmark register the web tools only with `[web] in_chat`, so their requests do not
change.

**In the app, the person runs what only they can, in a terminal tab beside «Hilo»** (asked by
the person on 2026-11-01: "en caso de que el modelo necesite permisos yo pueda ejecutarlos con
un botón ... como lo hace Claude Code"). In the app's records 6 commands used sudo, doas or
pkexec and 5 got the guard's "sudo cannot ask for a password ... tell the person the exact
command", with nothing that let the person run it. Read before choosing, all on 2026-11-01:
Claude Code Desktop's terminal panel (code.claude.com/docs/en/desktop.md) and its
`run_in_terminal`/`read_terminal` tools as defined in that session (one complete line, the
person approves the exact line, the screen read as data); Cursor's masked sudo prompt, which
its own forum reports failing on Linux (Oct 2025, Jan 2026); Warp's takeover; Codex's `tty`
plus `write_stdin` and OpenHands' `is_input`, which let the model type into prompts. Here the
PTY is in the core (`tools/terminal`, POSIX only): the person's own login shell, its prompt
marked with a per-host nonce, history expansion off, every line typed as a bracketed paste
once the line editor is up. xterm.js 6.0.0 draws it, vendored, inside the page's CSP
(`xterm-csp.js`); node-pty was not taken, since 1.1.0 has no Linux prebuild and would be the
app's first native npm module. `run_in_terminal` takes only a line the person alone can
complete: it raises privileges (sudo, doas, su, pkexec, run0), asks for a password or a login
(ssh, passwd, a `login` subcommand), or a `shell` result already showed it needs a terminal, a
password or root; anything else is refused before anyone is asked, and the model is told to
use `shell` (the person, the same day, after the model had sent ordinary `python3` lines
there: "solo cuando me diga que si yo puedo hacerlo porque no tiene permiso como de sudo"). The
person approves each line, every time; each opens its own tab, since a shell keeps what an
earlier line left in it (zsh's `print -z`, fish's `commandline -r`, a `bind` of Enter, an
alias named `sudo`); the line waits for the shell's first real prompt and is not typed into a
tab the person already typed in. The tool waits up to 60 s for the prompt to come back and
otherwise reports the end later, as a background command does. The app-only sudo refusal now
points at it. `read_terminal` is shown whether a tab exists or not (since 2026-11-10, below). In the window, a shell block in a
reply has a ▶ that runs it in a new tab (a `console` block only its `$ ` lines; no ▶ for a
block that starts collapsed, or one holding control or bidi characters), and the explorer's
`>_` opens an empty tab. Closing a tab ends its shell and everything it started; closing the
session ends them all. Four review rounds found, and the lab now covers: output never flushed
while a program printed without pause, SIGPIPE ignored in every tab, signals sent to a reaped
pid, a line rewritten by state left in a reused tab, prompt marks forged by program output,
replayed output written twice, and the ▶ running lines a `console` block showed as output.
`chat` and every benchmark register no terminal, so their requests do not change. Windows
(ConPTY) is not built; there the window shows no terminal. Whether models hand sudo work to
the person instead of giving up, and how often, is the measurement owed.

**In the app, a Cogito Motoris that died is started again and the request asked again**
(asked by the person on 2026-11-02, "si hazlo"). At 00:25:33 that day the engine failed
mid-reply ("PleReader: a table read failed", on a machine whose RAM flips bits), the
`serve.py` Cogito had started went with it, and every request after met «ConnectError ...
Connection refused» until the person restarted Cogito. Read before choosing, all on
2026-11-03: Ollama notices a dead runner only on the next request, when `needsReload`'s
ping fails, and loads a new one (server/sched.go); llama-swap marks an upstream that exited
on its own as stopped, fails the requests waiting on it, and starts it on the next request
(internal/process/process_command.go); vLLM's API server exits when its engine dies,
unless `VLLM_KEEP_ALIVE_ON_ENGINE_DEATH`, and leaves the restart to its supervisor
(vllm/entrypoints/launchers/launcher.py); no automatic reload was found documented for LM
Studio, and its users report reloading the model by hand. Motoris itself already restarts
its engine on the next request when only the engine dies (it answers 503, serve/server.py),
which the loop's own attempts reach; what nothing covered was `serve.py` going too. Now, in
a core the app started (`_ServedModel(revive=_app_owned())`), a request to a Motoris this
core started that fails with a refused or cut connection (`ConnectError`,
`RemoteProtocolError`, `ReadError`, `WriteError`) while that process has exited has it
started again with the same command (`motoris.Revival`), waits for its health as a first
start does, and asks again (`RevivingProvider`). A request that failed before any chunk
came is asked again there; one cut after chunks were drawn raises with `retry_after` 0, and
the loop's next attempt asks the whole request under a new sample, so the window drops the
cut reply, as for any failed attempt. At most 3 restarts in 10 minutes, after waits of 0, 5
and 15 s (choices, not measurements: an engine that keeps dying must stop being reloaded
and say so); past that, or if it does not come back, the turn ends on the usual
`service_error`. A second request that failed with the first waits for the same restart.
«Detener» ends the wait and leaves the server loading. A reload slower than the 300 s
wait fails that turn and goes on loading, and a later failure waits for it; one that has
not answered 600 s after it started (a choice) is ended, and the next failure starts it
again within the bound. The process, first start and restart alike, is started from a
thread that lives as long as it does, as for MCP servers: the app runs each turn on a
thread that ends with it, and `PR_SET_PDEATHSIG` killed a restart made in a turn when that
turn ended. A server Cogito attached to and did not start, or any other entry, is never
restarted. Every session's window shows
«Reiniciando el modelo…» (`model_restarting`) in the quiet «Continuando…» line while it
happens. `chat`, the suite holder and every benchmark never wrap the provider (the lab
starts llama-server, not Motoris), so their requests do not change. Lab: a fake Motoris
that dies on its first request answers on the second, byte for byte the same request; one
that dies mid-reply is asked again whole; one that always dies is restarted up to the
bound and then shown; an adopted one is never started; an HTTP error or a timeout restarts
nothing; with each call on a thread that is then joined, a restart and a first start
outlive their thread, «Detener» during a reload leaves it loading, a slow reload is
restarted again on a later crash, and one that never answers is ended and started again
(all fail before). Not tried against the real engine: no crash was provoked on the
person's Motoris.

**In the app, an automatic mode answers the guard's questions, and a skill removes dead
code** (asked by the person on 2026-11-03: "agregar un auto mode ... para que ya no me pida
permisos, solo ten bien declarados los guardrails de seguridad que es no borrar archivos
importantes de la computadora o del sistema operativo"; then, choosing between options,
everything asked today, permanent deletions included, and a dedicated skill). Read before
choosing, 2026-11-03: Claude Code's `bypassPermissions` drops its prompts but keeps its deny
rules and still asks before removing "the filesystem root, your home directory, and your
working directory"; its auto mode sends every other action to a classifier model, blocks
"Irreversibly destroying files that existed before the session", and "does not guarantee
safety" (code.claude.com/docs/en/permission-modes; claude.com/blog/auto-mode, 2026-03-24);
Codex's `approval_policy = "never"` drops only the prompts, and Gemini CLI starts a sandbox
in its YOLO mode. Here a switch under the message («Pedir permiso» / «Automático»,
`auto-mode.js`, kept per window) sets `guard.auto.AutoMode` on the window's session
(`POST /sessions/{id}/auto`), and `cli._window_approver` answers yes without a card, drawing
the pill «Automático» and recording `reason: "auto"`, which nothing remembers past the
answer. What the guard refuses is not a question and stays refused: operating-system and
package-owned files, the protected home roots (`~/.ssh`, `~/.gnupg`, the shell's own files,
the trash), the home directory itself and the session's `.cogito/`.

Permanent deletions are not allowed unasked, against the person's first choice. A first rule
allowed them and judged each command by its text, as the guard's card does; three review
rounds that day, each a hunter reproducing commands through the real guard and a skeptic
reproducing every finding again, found 31 spellings that slipped past it with the project,
credentials or a home folder as the loss: a `~/` pattern read as inside the project, filters
that match everything, braces (`{obra,x}`, `{"obra",zz}`), `~+`, `xargs -I{}`, an option
after `rsync`'s destination, a link made earlier in the same command, several patterns that
together match a whole folder. A reading of bash text does not converge. So, of the
questions about files, the mode answers only those whose loss the trash undoes: what a PATH
shim deletes or truncates (`recovery == "trash"`), which reaches the guard with the names
the shell already expanded, in the folder the command really ran in. Everything that
destroys for good (`/bin/rm`, `mv`, `find -delete`, `rsync --delete`, `>`, `git reset`, a
script) keeps its card, which says why. That is Claude Code's auto-mode line ("Irreversibly
destroying files"), drawn by the trash instead of a classifier. Among what goes to the
trash the mode still asks about the project folder or all of it (the shim's `rm -rf *` names
every entry), keys and credentials the platform does not already refuse (`~/.aws`,
`~/.kube`, `~/.config/gh`, KDE Wallet, browser profiles, token files and the like), Cogito's
own configuration and data, a folder directly in the home directory (a link to a second
disk included) or all of it, and what it cannot place (a brace group, `CDPATH`, a variable,
a command that destroys files it does not name). To judge those, `request_for` now says
where each unresolved target is read from (`unresolved_from`) and which operations sweep
without naming (`sweeps`), and a question carries whether a shim put it (`from_shim`): the
loop can read `rm x; mv a b` as "trash" too. A fourth round attacked the shim itself and found
ways to lose files for good, and a fifth round more in the trash and the shell, most of them
in any mode (below), now closed; what they left ends in the trash: a symlink swapped between the check and the move, a decoy entry so that
"all of the project" is not quite all, a wipe split over many calls (the last one still
asks). Package
installs, MCP tools that may change something and lines for the terminal are allowed, as
chosen. There is no classifier: a page the model read can still steer it into an allowed
action, which the trash bounds for files and nothing bounds for the rest. Nothing outside
the window's approver changes: `chat`, the benchmark and every approver they use never see
the mode, and their requests are byte for byte as before. The skill `clean-dead-code`
(`builtin_skills/`) has the model find candidates with the language's own tool (vulture and
ruff F401/F841, knip and `tsc --noUnusedLocals`, staticcheck U1000 and `deadcode`, `cargo
check`; each run on test projects that day), check every name across the project before
touching it, remove one at a time with `edit` or `rm` (so a removed file goes to the trash),
run the tests, and report what it kept and why; it loads on the person's own sentence and 8
of 8 phrasings asking for it, and on 1 of 9 that do not. Lab: what the mode allows and asks
through the real guard and a home of the test's own, every spelling the rounds found,
refusals never reaching it, the approver's events, the answer recorded and read back by the
history, a server tool allowed by it asked again once it is off, the route, the switch and
its order of sends, and no desktop notification for an action it allowed (all fail before).
Shown in the real app on the QA rig: a card with the mode off; «Automático · rm dos.txt» and
the file in the trash with it on; `rm -rf *` still carded with its reason; `/etc/hosts`
refused; the pill read back after a reload. Whether people leave it on, and what the model
does with it, is not measured.

**The PATH shims hold where the shell could pass them by or the trash could be turned**
(found on 2026-11-03 by the automatic mode's fourth and fifth review rounds; deterministic
fixes, in every mode). Each was a way to lose a file for good after an ordinary «Permitir»,
or with nobody asked:

- The broker judged and acted in its own process on the names a shim passed. `rm -rf ''`
  made `Path(cwd) / ""`, the whole folder, and moved it to the trash; `truncate -s 0
  /proc/self/cwd/id_rsa` from `~/.ssh` was judged and copied as the core's folder while the
  real `truncate` emptied the key, past the guard's refusal of `~/.ssh`; `/dev/fd/../cwd/x`
  did the same once that was refused. `ShimBroker._decide` now refuses, before anyone is
  asked, an empty target, `.` or `..` (as rm does), a lone `-` (truncate opens a file by that
  name; the broker had skipped it as an option, judging and saving only the rest), and a
  path that passes through `/proc` or `/dev/fd`, walked one part at a time as the kernel
  walks it, a link followed before the `..` after it. rm's own last-part link is not
  followed: it removes the link. `rm -f` of what is not there now succeeds, as GNU rm does,
  instead of failing `rm -rf dist && build`.
- The trash wrote each `.trashinfo` with `write_text`, which follows a link a command put at
  that name, and copied into `files/` the same way: two allowed commands overwrote a key in
  place. The info file is now created with `O_CREAT|O_EXCL|O_NOFOLLOW` and its name is the
  claim, as the Trash specification 1.0 has it; a copy goes to a file made new the same way;
  a name is free only when nothing, not even a dangling link, is there; and a `Trash`,
  `files` or `info` that is a link or not the person's own is refused.
- `export PATH=/usr/bin:$PATH`, `hash -p /usr/bin/rm rm`, an alias or a function named `rm`
  in one command sent a later plain `rm` to the real binary while the guard left it to the
  shim. The agent's shell now puts the shims first again, clears the hash table and drops
  such aliases and functions after every command, silently, on the line that closes it (an
  alias is expanded when a line is read). A command that plainly changes which `rm` runs
  (PATH assigned, exported or declared, `hash`, `alias`, `enable`, `eval`, `exec`,
  `BASH_ENV`, a function by that name) is no longer left to a shim: the loop asks, and the
  card does not promise the trash. `source .venv/bin/activate && rm -rf dist` still is.
- A shim word that starts with `~`, `$` or a backtick is a name the shell already expanded;
  the guard read it as the home directory or a variable (a link named `~` to `~/.ssh` passed
  that way, and a stray file named `~` could not be removed). It is judged as `./~` now.
  Undo of a trashed link works again (the copy was taken for gone when its target was).

**Open: a model can still set its shell up so that a plain `rm` skips the shim.** The guard
leaves a plain `rm` to the PATH shim, which asks and moves to the trash; the seventh review
round showed the agent's own bash can be made to run the real binary instead, with nobody
asked, in every mode: `readonly PATH` (the restore then fails), a `trap ... DEBUG` that puts
`/usr/bin` back before each command, a function or alias named `unset` or `unalias` that
disarms the restore, `BASH_ENV` for child shells, and names built at runtime that no text
pattern sees. This predates the automatic mode, which changes nothing about it: the mode
answers only what reaches the shim. Restoring state in a shell the model controls cannot
hold. The fix is a design change, measured under section 7: either the shims bind-mounted
over `/usr/bin/rm` and the rest in the agent shell's own mount namespace (bubblewrap is
already a dependency), so no lookup can miss them, or no deferral at all, with the loop's
answer handed to the broker as a one-time grant.

- A name the shell left holding `*`, `?` or `[` (a link called `k*` to `~/.ssh`, then `rm
  'k*/id_ed25519'`) was read by the guard as a pattern it could not place, which passed the
  refusal of `~/.ssh`. The broker now judges such a name again as the path it really is.
- An undo or rewind put back whatever held the trash name now: once the person had emptied
  the trash and thrown away something else by that name, their own item was moved into the
  project and dropped from their trash. A restore from the home trash now needs the
  `.trashinfo` to still name where the entry came from. And a trashed link is recorded
  where the link was, not where it pointed, so the desktop's «Restore» puts it back there.

What the sixth round left is a race with a second process (a copy across devices while the
folder is written to, a name taken between the claim and the move) or a file emptied in
place, whose copy is in the trash. Lab: each through the broker's socket or a real shell
with the shims (all fail before).

**In the app, the browser is the app's own Chromium, in tabs beside «Hilo», and the model
can read the page whole** (asked by the person on 2026-11-04 and 2026-11-05: "algunas
páginas no me dejan acceder ... porque es una versión de test"; "que lo abra en otra
pestaña, no en una ventana adicional"; "que el modelo pueda ver el html, los script de la
página, prácticamente todo"; then, offered Edge, Brave or Chrome: "necesitamos integrarlo
nativamente con el proyecto ... el instalador tiene que agregar ese navegador, y las tabs
... se tiene que abrir dentro de la aplicación como lo maneja codex o claude code"). The
`browser` tool drove Playwright's Chrome for Testing build in a window of its own; sites
read it by `navigator.webdriver` (Playwright's `--remote-debugging-pipe` sets it), brands
without a browser of their own and two test-only switches (Playwright 1.64.1 probed against
public bot checks, cogito-lab research/2026-11-05-native-browser, read 2026-11-04). Read
before choosing, 2026-11-05: the Claude desktop app's browser pane and ChatGPT's built-in
browser both keep a profile apart from the person's and approve sites; Cursor reads console
and network; none says how it embeds. A screencast of a headless browser into a tab was
designed and set aside: the person asked for a native one, and headless keeps its own
tells. So each tab is now a `WebContentsView` in the app window, on Electron 44.4.3's
Chromium 152, which the installer already carries, with a persistent partition per
project, and the core reaches it only through named operations (`browser_command` events
on the session's stream, answered by the main process on
`POST /sessions/{id}/browser/answers/{id}`). The probes decided the security: a debugger
attached to a view could close Cogito's window (`Target.closeTarget`), drive its UI
(`Target.attachToTarget` and `Runtime.evaluate`) and read its cookies (`Storage.*`), and
CDP `Page.navigate` reached `file:`, `chrome:` and `devtools:` past `will-navigate`. So
main never forwards a protocol method or session id; each operation builds its own calls
from a frozen set, every scheme but http(s), ws(s), data, blob and about is cancelled in the
partition's `webRequest`, permissions are denied, certificate errors refused, downloads kept
under the project's `.cogito/downloads` (a linked folder refused), and no debugging port or
pipe exists. The user agent loses the app's name and `Electron/x` and reads
`Chrome/152.0.0.0`, as Chrome's reduced form; brands stay what Chromium reports, with no
borrowed «Google Chrome». The snapshot, refs, clicks and typing keep the old output
through Playwright's own injected script (1.64.1, Apache-2.0), vendored and run in an
isolated world, so the model sees the same lines as before. New actions read the document
as sent, the live DOM, scripts and their source, the network log and a response's body, the
console and exceptions, cookies and storage, and run JavaScript (REPL semantics, as
chrome-devtools-mcp's `evaluate_script` and Claude's `javascript_tool`); long results go to
the loop's budget and artifacts. Popups and `target=_blank` open as tabs keeping
`window.opener`; a dialog is dismissed and reported; a tab the model opens joins the strip
without taking the focus; app shortcuts reach the app while a page has focus. Playwright
leaves the dependencies. The person then asked that the model use it ("recuerda poder hacer
que el modelo utilice ese navegador para abrir páginas o manejarse a través del DOM"): in
the app's records, outside one project the person keeps out of reading, models had called
`browser` 0 times against `computer` 14 and `web_fetch` 10. So `browser`'s description now
opens by saying it is how to open a page for the person and to use a site, by its elements'
refs rather than screen coordinates; and, only where `browser` is registered,
`web_fetch` adds that a page to show or to use is the browser's and `computer` that a web
page is. `chat` and every benchmark have no `browser`, so both descriptions are byte for byte
as before. Whether models now reach for it is the measurement owed. What stays detectable: Chromium 152 is four majors behind stable,
`window.chrome` is empty, and Google's sign-in refuses embedded browsers. Lab: the mediator
never sends a method outside its set whatever it is given, the scheme block, the user agent,
the transport (token, late and duplicate answers, size, cancel), the tool's actions against a
fake bridge, the window's strip and pane, and a real Electron run of every operation (all
fail before). `chat` and every benchmark register no browser, so their requests do not
change.

**In the app, the model can hand a question to a subagent** (asked by the person on
2026-11-06: "revisa si puedes crear sub agentes, si esto va aquí o va dentro de motoris",
then "Sí, constrúyela"). It goes here: choosing, running and recording a subagent is the
harness's work, and Cogito Motoris only serves the requests. Read before building, all on
2026-11-06: Claude Code's subagents start in a window of their own from a task the parent
writes and return only a summary (code.claude.com/docs/en/sub-agents); Codex stops at depth
1 (`DEFAULT_AGENT_MAX_DEPTH`, codex-rs/core/src/config/mod.rs, "Agent depth limit reached.
Solve the task yourself."); in Gemini CLI a subagent is a tool with its own history and
cannot call another. Motoris serves one request at a time unless its config sets
`"parallel": N`, and its own docs measure a lone request 11-24% slower with slots on a 12
GB card (cogito-motoris docs/BATCHING.md, their numbers), so a subagent runs inside the
call and needs no Motoris change. `delegate` (`tools/delegate.py`) takes a
`task`; `Engine.subagent` builds a second engine on the same model, one level down, with
the `read_only` scenario the registry already had: no `delegate`, nothing that `mutates`,
and nothing that `operates` (a new `ToolSpec` flag: `browser`, `computer`, the voice tools
and `check`, which act on what the person sees or run the project's linters but change no
file the loop tracks, so they are not `mutates`, which would reset the loop's repeat
count). Its task opens with harness text saying the person does not see it and to report
paths, line numbers and exact values in under 400 words; it has 30 steps
(`DELEGATE_MAX_STEPS`, a choice, since the app's own turns have none). It runs in a child
session of the same journal, linked by `DELEGATED_TO`, which the thread and the reopening
already left out; its calls reach the window with `parent_call_id` and are drawn inside the
`delegate` row («Subagente: Leyendo src/x.py», then «N llamadas»), and the row opens to the
findings. A review of the change found, and the lab now covers: the subagent's `read` marked
files read for the parent, which then overwrote a file it never saw past `write`'s guard (it
now gets a `read` of its own); an MCP tool that may change something ran when the subagent
named it, since a named MCP tool runs though not shown (`_runnable` now keeps to the run's
catalog); a fold inside the subagent left a session the app could reopen as the person's
conversation after a crash (the fold is linked as delegated too); «Continuar» on the budget
was asked again inside the subagent and «Detener» there did not end the turn (it asks
through the parent now); its `done` phase reached the window mid-turn; a stopped subagent
returned the harness's stop sentence instead of its last words; it was told it had a shell
and to write a line before each call; and it was shown `recall`, which searches the
parent's conversation. Several at once came the same day ("intenta meter varios en
paralelo"): the `delegate` calls of one reply run at the same time, up to
`DELEGATES_AT_ONCE` (3, a choice, under Codex's default of 6 open agent threads,
`agents.max_threads`, developers.openai.com/codex/subagents, read 2026-11-06), and the
tool's description then says so. As the step reaches a `delegate` call,
`Engine._run_together` takes it and the `delegate` calls right after it, no more
than run at once, opens them in order (row, guard), runs each on its own thread, and the
step's loop then closes each in turn, so a call the model wrote before them has already run
and what is recorded and sent back is in the model's order. What the subagents share is safe
across threads (the event counter, the journal, the provider's HTTP client, the window's
channel); the budget is asked behind a lock, so «Continuar» is asked once. A review found,
and the lab now covers: all of a step's delegates ran before the calls written ahead of them
(a subagent asked to read a file the same reply wrote found none); their phases overwrote
each other and a budget card's (they are not sent while subagents run together); two calls
a server sent under one id swapped findings and ran one subagent twice (results are kept by
call, not id); and rows beyond the threads spun and counted their wait. A second round found:
after a lone subagent the parent's next call ran under the subagent's last phase, and after
«Continuar» on a budget card the window stayed amber while subagents ran together (the
parent's phase is sent again in both); subagents running together shared `web_fetch`'s
fallback to the last search, so one could get passages chosen by another's query (each
subagent has its own web tools on the session's client and caches); and a reopened thread
lost the row's count of calls (it is recorded with the call). A subagent that answers
first says so in its row («Subagente terminó»), and the rows end together. On a Motoris
without `"parallel"` their requests still queue there, one at a time, and it parks each
conversation in RAM for its next request (docs/DETAILS.md, their design), so what overlaps
is the tools' time, not the model's; on Claude the requests run together. Shown in the real
app on the QA rig: two subagents of 14 s and 4 s ended in a 14 s turn, and «Detener» at 4 s
interrupted the one still working. Not done: subagents that edit, and a per-subagent stop
(Detener stops the whole turn). Its cost on Motoris is the prompt cache: the subagent's
system prompt is read cold (its tool list differs from the parent's), and its steps can push
the parent's checkpoints out, so the parent's next step may read its history again. Its
measurement is owed: the suite has no delegation tasks, and what it costs per app turn
(tokens, wall time, how often the parent's prefix is read again) and whether models call it
are not measured. `chat`, the lab's suite holder and every benchmark register no
`delegate`, and the parent's own requests are unchanged apart from its definition.

**In the app, each request starts with the one before it** (asked by the person on
2026-11-10, "Adelante con el plan", the first phase of cogito-lab
research/2026-11-10-single-model-review). In Motoris's log of the 256K era, reading the
prompt was 46% of the model's time. 48% of that went to requests that resumed only at a
16K periodic mark, and 33% to requests in the same conversation that reused nothing. Motoris
checkpoints a prompt where its last assistant turn starts, and keeps 6
(cogito-motoris docs/DETAILS.md, "Conversation cache", read 2026-11-10). Qwen's chat
template renders the tool list before everything else. Four changes, each only in a core the
desktop started (`_app_owned`), so the lab's suite holder, which runs `serve` too, is
unchanged:

- No status message ends the request (`LoopSettings.status_turn`). In the app it held only
  the clock and the branch, and the next request no longer had it, so the turn checkpoint
  never matched and the message-boundary checkpoint Cogito asks for was the first one
  evicted (887 of 890 misses followed a request holding 6 checkpoints). The date and the
  branch are now in the system message. It changes once a day, or when the branch changes.
  A status is still sent when it has a step or token count or a task list, which the app
  never has.
- A local model's MCP list is fixed for the conversation (`McpHub(stable=True)`, for any
  entry that is not Claude). The tools the person's first message ranks stay shown until a
  fold. `mcp_find` loads nothing. It returns its three best matches with their arguments,
  to be called by name, and a result that names another tool of its server says how to
  call it. Such a call ran already (`McpTool.mcp`, `repair.xml_tool_call`). A fold
  re-chooses the list once, from what was called and found (`refresh`). Claude keeps the
  moving list, since it calls only what it was shown.
- `ask_document` is shown from the start with a description that never changes. It used
  to appear with the first document and name every document after it. Before any document
  is there, a call says so (`DocumentAskTool(stable=True)`). `read_terminal` is shown
  whether a tab is open or not, and it exists only in the app.
- The fold's handover is asked for with thinking off (`BudgetSettings.fold_without_thinking`).
  177 of the 185 replies the log shows cut by `length` were handovers (`max_tokens`
  1,400). Clearing the composer's level alone had also left «Más»'s raised budget on.

Lab: an app session's requests each start with the one before, the same system message,
and no status; `chat` still ends with its status; a stable list survives later messages,
calls and searches, changes at a fold, and `mcp_find` and a result give the arguments;
`ask_document` and `read_terminal` are listed before their first document or tab; the
handover goes with `enable_thinking` false and no budget (all fail before). `chat` and every
benchmark keep the status message, the moving MCP list and their folds, so their requests
do not change.

Measured on Motoris the same night (cogito-lab experiments/2026-11-10-phase1-prefix). One
scripted conversation was replayed through a desktop-owned session on a Motoris started
fresh for each run, ABBA. Each request went to Motoris whole, with the replies scripted so
both sides built the same conversation:

| replay | main: tokens read, read time | this change |
|---|---|---|
| 20 requests, to 34K | 66,045, 60.5-61.8 s | 34,274, 41.7-43.6 s |
| 71 requests, to 168K | 202,784, 226.0-232.4 s | 168,306, 191.5-195.9 s |

Almost all of it is the request after `mcp_find`: main read 28,851 tokens again, which took
17.5 s at 168K, and this change read 91. Dropping the status message saved 50-70 tokens a
request. The 16K-mark resumes seen in the person's log did not occur in the replay, so this
change is not shown to fix them. The handover took 9.0-9.7 s with thinking off, against
18.1-18.6 s with it on, where one of three was cut (three runs each; a first cold read
excluded).

This changes what the model sees. The suite measurement is owed: no benchmark run of
qwen3.8-flash-motoris exists yet to compare against.

**In the app, `computer` runs several actions in one call and opens programs** (asked by
the person on 2026-11-10: "que pueda manejar el modelo las aplicaciones ... abrir
programas", fast, without needing their attention). In the app's records, one project left
out, a Motoris step took a median 20 s and `computer` 0.8 s, with 0.07 s of harness between
them (cogito-lab research/2026-11-10-single-model-review/TOOLS-PLAN.md), so the lever is
fewer model steps. Read on 2026-11-10: Anthropic's docs for `computer_toolset_20260801` run
several calls of one reply in order, "stop at the first failure", and put one screenshot on
the last result; OSWorld-Human (arXiv 2506.16042v2) puts 76-96% of Agent S2's task latency in
planning and reflection, and people's grouped actions took fewer steps (LibreOffice Calc
13.2 to 4.5, their Table 4; their numbers). In `tools/desktop`:

- `actions`: up to 8 (a choice) clicks, keys, typing, scrolls, moves, drags, waits and
  launches, run in order with one screenshot at the end. The list is checked before anything
  runs; the first action that fails stops the rest, and the result names it, says which were
  not run and still shows the screen. The single-action form is unchanged.
- `launch` (`launch.py`): a program by its desktop entry, as a menu finds it (its ID, its
  name in any language, the last part of a reverse-DNS ID, its generic name, then part of its
  name), started with `gtk-launch`, else `kioclient exec` or `gio launch`; a file or address
  goes to `kioclient exec`, `xdg-open` or `gio open`, in a session of its own. Several equal
  matches start none and are listed. Focusing a window by title is left out: on KWin it means
  a script over KWin's D-Bus, which goes around the portal that asks the person.
- Screenshots are PNG at the default level, not `optimize=True`: on a 1280x720 image of text
  lines, 12 ms instead of 76 ms at the same 134 KB; JPEG at 80 took 2 ms but 275 KB and
  blurred the text (synthetic, ours). Keys, typing and moves settle 0.15 s instead of 0.4 s.

The description says to batch and that `launch` opens programs; it costs about 300 more
tokens a step. Typing still sends two portal calls a character. Only a core the desktop
started registers `computer`, so `chat` and every benchmark are unchanged. Lab
(`tests/tools/desktop/test_computer_night_*.py`, a fake portal, the test's own XDG folders
and an injected launcher, so nothing touches the real desktop): batches, failures, bad lists,
a stop, program lookup and its ambiguities, files and addresses, the PNG encoder (all fail
before). Owed: whether Qwen3.8-Flash batches, and steps and wall time per desktop task before
and after. Not tried against the real portal.

**In the app, `browser` runs several actions in one call, reads a page as text and waits for
its DOM to settle** (the same request, 2026-11-10). A browser step on Motoris averaged 43 s
and about 2,500 thinking tokens; an operation takes milliseconds. The interactive snapshot
dropped paragraph text and every link's URL, so reading a page took `evaluate`; a click
waited a fixed 300 ms, so an app that renders after a fetch was read before it had; `scroll`
answered with an image. Read on 2026-11-10: Playwright MCP's README (`browser_fill_form`
fills several fields in one call) and its backend's `waitForCompletion` (a settle, the
navigation's load, the requests the action made, then a settle again); Stagehand's speed
guide. Main's frozen method set is unchanged:

- `steps`: up to 10 (a choice) click, type, select, press, check, scroll and wait, run by
  main as one operation, checked before the first runs, stopping at the first failure or at a
  step that leaves the page, and answering with the page as it is. `check` sets a box or
  radio through its label when the box is hidden.
- A DOM-settled wait replaces the guesses: a MutationObserver in the isolated world (child
  lists and text, not attributes), polled by main every 50 ms; quiet for 250 ms with no fetch
  or XHR from the action still open, at most 1.5 s (choices). In a real Electron 44.4.3, an
  app that renders after a 700 ms fetch was read at 59 ms without its content before, and at
  967 ms with it now.
- `read`: one fixed function in the isolated world returns the main content as text
  (`<main>`, else a lone `<article>`, else the parent of most paragraph text, else the body),
  headings, lists, tables and `<pre>` kept and links as `[text](url)`, paged by 6,000
  characters. The rule is ours, checked on test pages.
- The snapshot comes inside the action's own operation (one round trip, not two), keeps each
  link's `/url:`, and `scroll` and coordinate clicks show it instead of an image.

The definition grew by about 200 tokens a step. Only a core the desktop started registers
`browser`, so `chat` and every benchmark are unchanged. Lab:
`tests/tools/test_night_browser_tool.py`, `tests/desktop/test_night_browser_main.mjs` and the
real-Electron `tests/desktop/e2e/test_night_browser_host.mjs` (fail before; no method outside
the set reaches the debugger). Owed: steps, tokens and wall time on the same browser tasks
before and after, and `read` on real sites.

**In the app, MCP servers start without holding anything up, and the model can add one**
(asked by the person on 2026-11-10: "el mismo soporte que tiene claude code para los mcp
... que el mismo pudiera instalarlos y configurarlos al yo de decirle"). A server not ready
within `connect_wait` silently had no tools for the whole conversation (`hub.failures` was
never read); adding one in Conexiones blocked up to 120 s, polling stopped after 3 minutes,
and every start waited for `tools/list`. Read on 2026-11-10: Claude Code's MCP docs (the
model runs `claude mcp add [--scope] ...` in its shell; project scope in `.mcp.json` with
`${VAR:-default}`; placeholder secrets are the person's to fill), and Codex's
(`startup_readiness = "catalog"`, a cached tool list satisfying startup). Only in a core the
desktop started:

- Late or failed servers: the model is told once, in a harness note after the person's
  message, which servers are still starting or failed and why; a server that becomes ready
  joins at the person's next message or a fold, and only then, since a tool-list change makes
  Motoris read the whole prompt again. A call to a server still starting waits for it within
  `start_timeout`. A start that times out quotes the server's last lines.
- Conexiones answers at once («Iniciando…»), polls with no time limit, shows the start log,
  names values left to fill in, and takes the name from the pasted line or JSON.
- Each server's tool list from its last start is kept (`tools/mcp/catalog.py`, owner-only,
  named by a hash of the start command, so no key is written and a changed command never
  reuses an old list), and a conversation registers those tools at once.
- `${VAR}` and `${VAR:-default}` work in a stdio server's command, args and env (this part
  also in `chat` with `[mcp] in_chat`).
- `mcp_add` (`tools/mcp/install.py`): a command, an address, a `claude mcp add` line or JSON,
  an optional name and a scope (`user`: config.toml; `project`: the project's `.mcp.json`).
  A missing or placeholder key saves nothing and the model is told to ask the person; the
  project scope refuses a literal secret. The person is asked every time, automatic mode
  included (`ExternalTool.every_time`, `MCP_SERVER`): it saves a program that runs in every
  later conversation, chosen by text the model may have read on a page. The card shows the
  exact command and where it is saved, env names but never values. The `extend-cogito` skill
  tells the model to use it. It costs about 185 tokens a step.
- «Importar…» lists, read-only, the servers Claude Code, Claude Desktop, Cursor, Gemini CLI
  and Codex have configured and the project's `.mcp.json`, naming env variables and headers
  without their values; ticked ones are copied into config.toml. A project's `.mcp.json`
  server runs only after the person approves it, by a hash kept outside the project, so a
  changed entry is asked about again.

Lab: `tests/tools/test_night_mcp.py`, `test_night_mcp_add.py`, `test_night_mcp_import.py`,
`tests/desktop/test_night_mcp_ui.mjs` (all but one fail before; that one checks `chat` is
unchanged). Shown in the real app on the QA rig: the "still starting" note and the late join,
cached tools registered at once after a relaunch, the start log, an add without a name, the
`mcp_add` card and the new tool called in the same turn. «Importar» was tried only on fixture
files. Owed: how often a conversation starts with a server not ready, and whether the note
changes what the model does.

**In the app, a subagent reuses the parent's cached prompt, and one can write in a copy of
the project** (asked by the person on 2026-11-10: "quiero una buena efectividad así como lo
maneja claude code, que puedan atacar una tarea varios procesos de pensamiento"). Read on
2026-11-10: Claude Code's subagents (code.claude.com/docs/en/sub-agents.md: own context, a
tool allowlist, a writer in a temporary git worktree, and a fork that keeps the parent's
system prompt and tools "so its first request reuses the parent's prompt cache"); Codex's
`explorer` and `worker` roles (learn.chatgpt.com/docs/agent-configuration/subagents);
cogito-motoris docs/BATCHING.md and DETAILS.md. Measured on a private Motoris (port 8091,
fresh per run, cogito-lab experiments/2026-11-10-subagents), two subagents of four requests
each, two runs a side: the subagents read 23,179 prompt tokens before and 11,835 now, and
finish in 30.1 s before and 23.2 s now; the parent's next request read 4,441 tokens cold
before and 233 now. Run together on one slot they took 23.2 s against 25.8 s one after the
other. `"parallel": 2` does not start with the person's config (the slots cut the expert
cache from 2,040 to 526 and the draft head no longer fits); without the draft head two slots
were 62% slower than one, so Motoris keeps one request at a time on this 12 GB card. Only in
a core the desktop started:

- A read-only subagent is sent the parent's system message and tool list
  (`Engine(listed_tools=...)`); a tool it may not use stays listed and is refused when called
  (`NotForSubagent`, `not_for_subagent`), and its step limit is in its task, not a status
  message, so the server's checkpoint matches. The parent's `todo` is listed and refused too.
- The task asks for `Findings:`, `Not found:` and `Open questions:`, and says no line is
  needed before a call.
- The parent is told how many subagents really run at once on the serving model (a Motoris
  entry's config, `config.models.motoris_parallel`): one request at a time, so what overlaps
  is their tool time.
- `kind: "write"`, offered only in a git project with a commit and a working bubblewrap: the
  subagent works in a `git clone --shared` of the current state (uncommitted and untracked
  files included) under Cogito's cache, its shell in bubblewrap writing only the copy and
  with no network, its file tools confined to the copy (`Guard(confine_to=...)`), and nothing
  deleted in it. The parent gets a patch in its artifacts to apply with `git apply --3way`,
  and the files the writer deleted by name. The person's tree and `.git` are never touched.

Lab: `tests/cli/test_night_subagent_prefix.py`, `tests/tools/test_night_subagent_workcopy.py`,
`tests/cli/test_night_subagent_writer.py` (fail before); `tests/cli/test_delegate_app.py` now
expects the parent's list and system message. Not shown in the real app. Owed: whether
models write good briefs, how often they call a refused tool, and how often a writer's patch
applies.

**In the app, a subagent at its limit is asked for what it found, and its row lists its
calls** (asked by the person on 2026-11-11, after a subagent made 42 calls in 2 min 47 s,
reached its 30 steps and returned nothing: "me gustaría poder ir viendo lo que hace"). Read
on 2026-11-11: Claude Code returns such a subagent's output "marked as partial" and lets
the person open a subagent's transcript (code.claude.com/docs/en/sub-agents); Gemini CLI
gives one "final recovery turn" after `max_turns` or its timeout, telling the model to
finish without other tools (packages/core/src/agents/local-executor.ts,
`executeFinalWarningTurn`); Codex lets the person switch to a subagent's thread
(`/subagents`). Two changes:

- After a stop at a limit (steps, time, a loop, failing calls; never «Detener» or a provider
  failure), `cli._last_word` sends one more request: the same tool list, so the server
  reuses the prompt it read, and a message saying to call no tool and answer with what was
  found. An answer goes back to the parent as a result that says it may be incomplete
  (`Delegated.partial`); a tool call or silence is reported as before. One extra request,
  never two.
- The `delegate` row opens while the subagent works: one line per call as its own row
  would say it («Leyó src/x.py · 212 líneas», a failed one in red), the newest 200, kept
  open across the redraw each call causes, and above the findings once it ends. A reopened
  thread shows the count only: the list is not recorded.

Lab: `tests/cli/test_subagent_last_word.py`, `tests/desktop/test_subagent_steps.mjs` (fail
before). Shown in the real app on the QA rig: the list open at 13 s with four calls, and a
30-step subagent ending with its findings. Only a core the desktop started registers
`delegate`, so `chat` and every benchmark are unchanged. Owed: how often a real model
answers when asked at its limit, and how good that answer is.

Measured the same day and rejected: read-only subagents with thinking off. On three
research tasks of three subagents, five repeats each, both arms scored 45 of 45; without
thinking the median and mean wall time were higher on all three tasks, the subagents made
two to three times the calls, and in 7 of 15 runs the parent delegated again (cogito-lab
experiments/2026-11-11-real-tools).

**In the app, the model keeps a task list, and a turn does not end with items open** (the
person on 2026-11-10: "algo que pueda dejar automatizado para que el modelo trabaje sin
necesitar toda mi atención"). `todo` (`tools/todo.py`) takes the whole list each time, each
item pending, in_progress or done, records `todo_set` for the graph's Todo projection, and
shows the list back in its result, so nothing is added to the system message or a status
turn and the cached prefix holds. A turn that would end while items are still open is sent
back once, naming them (`LoopSettings.open_tasks_notice`, `_OPEN_TASKS_NOTICE`), and a fold
puts the list after the handover. A subagent does not get the parent's list. Read on
2026-11-10: Claude Code gives its model the same kind of list (TodoWrite, and the Task tools
replacing it, code.claude.com/docs/en/agent-sdk/todo-tracking.md) and Cursor's agent keeps
one (docs.cursor.com/agent/planning); no controlled measurement of what a list is worth was
found, so this is a hypothesis. The harness checks the list instead of a prompt rule telling
the model to finish it (§1b). Only a core the desktop started registers `todo`. Lab
(`tests/tools/test_todo_night.py`): the list, the status words models use, the record, the
turn sent back once and only with items open, `chat` without it, the fold seed (all fail
before). Owed: whether long app tasks finish more often with it.

**Automatic mode keeps session tools allowed, and a dropped event stream is followed
again** (2026-11-10, deterministic fixes). In automatic mode a `computer` or `browser` call
was asked about again on every call and allowed again by the mode: one more pill and two
more events each time. The guard now keeps such a session-only grant while the mode is on
(`Guard.auto_on`), asks again once it is off, and never saves it; server tools are still
answered call by call. The mode's brace and CDPATH checks also read a tool's arguments as a
shell command, so an MCP search for `*.{js,ts}` kept a card up; they now apply to shell
questions only. Separately, when the session's event stream ended without the core's
`close`, or failed while the core was alive, the window stopped hearing the session until the
app was restarted; main now attaches again after a second (the events wait in the session's
queue, `server/events.py`, and a replayed one draws nothing twice), and shows the error after
five tries in a minute. Lab: `tests/guard/test_auto_mode_night.py`,
`tests/desktop/test_night_stream_reattach.mjs` (fail before); the supervisor test that
expected the error now expects the session followed again.

**In the app, a deletion inside the project folder is not asked about** (asked by the
person on 2026-11-16: "que no me pida permisos al eliminar archivos dentro de la carpeta",
keeping the guard on operating-system files). With the automatic mode off, the window's
approver now answers one kind of question itself (`AutoMode.in_project`): what a PATH shim
deletes or empties, so it goes to the trash, when every name the shell expanded is strictly
inside the project folder, where it leads and as the entry it is. It is the automatic
mode's own judgement narrowed to the project, so the same things are still asked: the
folder itself or every entry of it at once, anything outside it, a link that leads
outside, and whatever destroys for good (`/bin/rm`, `find -delete`, `mv` over a file),
which is judged from the command's text and was shown on 2026-11-03 not to be readable
safely. What the guard refuses stays refused. The window draws the pill «Automático» and
no card, and `cogito undo` restores the file. No new source was read for it: the rule
reuses the automatic mode's, whose sources are with that entry. Lab:
`tests/guard/test_project_deletions.py` (fails before). Shown in the real app on the QA rig:
`rm notas.txt` ran with no card and the file went to the trash, a file outside the project
still got its card, and `/etc/hosts` was refused. `chat` and every benchmark have no window
approver, so they are unchanged.

**In the app, the model writes music as an LMMS project the person opens** (asked by the
person on 2026-11-18: "una herramienta opensource para hacer música ... una tool dentro de
cogito que pueda manejarla, algo como FL Studio"). The model cannot hear, so the tool keeps
it on what it can do, writing notes, and leaves the listening to the person. LMMS
(GPL-2.0-or-later; 1.2.2 is the stable release and what Arch packages, 1.3.0-alpha.2 came
out on 2026-09-06) is the open-source workstation closest to FL Studio, and its project is
plain XML, so no window has to be driven. Read on 2026-11-18: LMMS 1.2.2's sources for the
format (data/projects/templates/default.mpt, src/core/DataFile.cpp, Note.cpp,
src/tracks/Pattern.cpp, plugins/sf2_player, plugins/audio_file_processor) and for
`lmms render`, which builds no window (src/core/main.cpp); MCP servers that drive a
workstation exist for REAPER and Ableton Live, which are not open source, and none was
found for LMMS, Ardour or Zrythm. `lmms` (`tools/lmms`) has four actions:

- `write` creates a project or changes one. A track is found by its name: its notes are
  replaced, its instrument only when the call gives one, and every other track, the
  effects, the mixer and what the person set in LMMS stay. The file as it was is kept as
  `NAME.mmp.bak`.
- `read` returns the tempo and every track's notes as the same text, so the model sees
  what the person changed. A project that changed since the session last read or wrote it
  is not overwritten: the call is refused once and told to read first.
- `render` runs `lmms render` to an ogg, wav or mp3 beside the project, stopped by
  «Detener» or after 600 s (a choice).
- `open` starts LMMS with the project and leaves it running.

Notes are tokens in order, `PITCH:BEATS[:VOLUME]`, with `[C4 E4 G4]:2` for a chord, `r:1`
for a rest and `>BEAT` to jump, which is how a second voice is written. The format is
ours. Models trained on music use ABC notation (MuPT, arXiv 2404.06393; ChatMusician,
arXiv 2402.16153, which counts ABC at 38% of MIDI's tokens, their number), but ABC sets
pitch and length through headers that hold for the whole tune, and here every token
carries its own. Which one a general model writes with fewer wrong notes is not measured.
Instruments are a drum kit on the samples LMMS ships (one LMMS track per drum, since its
sample player holds one sample), ten synths built on TripleOscillator, and General MIDI
names through LMMS's SoundFont player; where no SoundFont is installed a synth stands in
and the result says so. LMMS is the person's install: Cogito ships and downloads none of
it, and without it the project is still written and the model is told how the person
installs it. The tool writes inside the project folder only, never under `.cogito`, and
reads no XML that declares entities. Its definition is on every step (about 620 tokens at
four characters a token, 1,120 by the harness's own floor), so it is registered only where
`lmms` is on PATH, a fact the harness holds, and only in a core the desktop started: `chat`
and every benchmark are unchanged.
Tried against LMMS 1.2.2 with FluidR3_GM on 2026-11-18: it rendered projects holding a
synth, the drum kit and SoundFont instruments, plain and compressed, to wav, ogg and mp3,
none silent, and opened one in its window. It refuses flac, so the tool does not offer
it. At LMMS's own levels the SoundFont piano came out about a tenth as loud as a saw
chord or the kick (RMS 0.04 against 0.2-0.5) and five tracks together clipped 1.4% of the
samples; the synths now play at half level, the samples at 60 and the SoundFont at gain
3, which puts every instrument between 0.07 and 0.16 and the clipping at 0.25%. Shown in
the real app on the QA rig: a write, a render by the real LMMS and a read, each drawn as
its row. Lab: `tests/tools/test_lmms_tool.py`, with a fake runner in place of LMMS, and
one test that renders with the real program where it is installed. Owed: whether a model
writes music a person keeps, and how many calls a song takes.

**In the app, the model can study a recording to learn how it is built** (asked by the
person on 2026-11-18: "darle una canción y no una copia pero sí sepa el estilo ... una
herramienta de investigación para que el modelo sepa cómo hacer alguna canción o algún
estilo"). The model cannot hear, so `study_song` (`tools/songstudy`) measures an audio
file and returns text: tempo, beats in a bar, straight or swung, key, the form as
lettered sections, and per section its chords (as a loop when they repeat, and as degrees
of the key) and its drum pattern on a sixteen-step grid in three bands. It gives no
melody and no words, by design: what it returns is what a style is made of, and the
description tells the model the new piece must be its own. Read on 2026-11-18: librosa
1.0 (2026-08-11) does all of this and more, and MCP servers that wrap it for a model
exist (Claud-Ear, beatlyzer, mcp-music-analysis; their READMEs as listed on glama.ai and
playbooks.com, not run here). It is not taken: it brings numba and scipy for what is a
few hundred lines of numpy here, by the textbook methods (Ellis 2007 for beats,
Krumhansl-Kessler profiles for key, triad templates on chroma for chords, bar-to-bar
novelty for sections; the sources are in `analyze.py`). Chordino, which also matches
templates, is measured at about 80% chord symbol recall (an ISMIR 2015 paper's figure,
theirs); this chroma is cruder and its recall is not measured. numpy becomes a
dependency of the core (17 MB) and is imported only
when the tool runs; the audio is read by the person's ffmpeg, local files only.

Measured on 2026-11-18. Songs rendered by LMMS from known notes (five songs, each with
piano, organ and saw chords): tempo exact on four, the 72 bpm one read at 144 with 72
named beside it; 3/4 and swing told apart; the chord loop right on the songs with one
chord a bar, and a beat late on changes under a slow pad; sections right where the drums
drop out, and a change of chords alone under the same drums is missed. LMMS's own 24 demo
songs, whose tempo the project file states: 22 rendered with sound; tempo within 2% on 16,
at half, double or two thirds of it on 6 (the stated tempo named as the other reading on
4 of those), unrelated on none; one of the 22 was read as 3/4. About half a second a
song. Their keys and chords have no reference, so those are not measured on real music.
Shown in the real app on the QA rig. Registered with `lmms` only, in a core the desktop
started, and where ffmpeg is on PATH: `chat` and every benchmark are unchanged. About 260
tokens a step. Lab: `tests/tools/test_study_song.py`. Owed: chord and key accuracy on
annotated recordings, and whether what a model writes after a study sounds like the
style.

In the same change `lmms`'s `bass` and `sub_bass` sound at the pitch written (they
played one and two octaves under, so a C2 came out at 16 Hz; found by measuring a
render, a deterministic fix).

**In the app, `lmms` reads the model's notes back as music and says what looks wrong**
(asked by the person on 2026-11-18: "que lo haga sin confundirse ... que supiera qué está
haciendo ... y que cree algo nuevo, no copia de lo que se le pasa como referencia"). The
model writes notes as text and cannot hear them, so a mistake stays until the person
hears it. `check` (`tools/lmms/review.py`) counts from the notes, in the words
`study_song` uses for a recording: the key they fit, a chord for every bar and the loop
they repeat, the drum pattern, each track's range and bars. Then what can be found
without hearing: a track that fits the other tracks' chords only when moved a beat or
two, or that ends a little past the bar the others end on (a length miscounted, the
slip a long run of notes as text invites); the lowest track starting a bar outside its
chord; notes of two tracks a semitone apart held together; a General MIDI instrument
outside its written range (Adler's orchestration ranges); notes outside the key; a
track that stops before half the song; a note struck again while it sounds; bars where
nothing plays. Each names the track and the bar. The harness checks, and the model is
told what it found, as with the open task list (§1b): a prompt asking the model to be
careful does not find a miscounted beat. With `reference`, an audio file, the piece is
set beside `study_song`'s measure of it: tempo, key and chord loop (as degrees, started
on any bar). All three the same is called too close, and the model is told to change the
key or the loop; the loop alone is named, since many songs share one. No melody is
compared, because none is ever read from the recording. Read on 2026-11-18: no source
was found for a symbolic check of this kind given to a model; the checks are the ones a
theory teacher makes on a score, and the thresholds (a quarter of a bar's sound in the
chord, a fifth better when moved) are ours, set on test pieces. Shown in the real app on
the QA rig: a piece written, a wrong bass note named, and "too close" against the
recording it copied. `lmms`'s definition is now about 760 tokens a step (four characters
a token). Lab: `tests/tools/test_lmms_tool.py`. Owed: how often its findings are real
mistakes on what a model writes, and whether pieces need fewer rounds with the person.

**In the app, `lmms` reaches every LMMS synth and lets the model design a sound**
(asked by the person on 2026-11-18: "una herramienta para generar los sintetizadores ...
que pudiera manejar varios y que fuera compatible con los plugins ... soy muy fan de los
sintetizadores y de las baterías", with a modular ambient patch as the reference). Read
on 2026-11-18, LMMS 1.2.2's sources: presets are `.xpf` files holding a whole
`<instrumenttrack>` (data/presets; the pre-1.0 ones hold the synth's element itself,
which `InstrumentTrack::loadTrackSpecificSettings` loads as "compat code"), and every
instrument track has a volume envelope, a filter, and an envelope and LFO on its cutoff
(src/core/InstrumentSoundShaping.cpp, EnvelopeAndLfoParameters.cpp, include/Oscillator.h;
the knob laws are in `sounds.py`). Three things, in `tools/lmms/sounds.py`:

- A track's `instrument` may be any preset by name (`SuperSawLead`, `Monstro/Growl`):
  the 151 LMMS ships here across twelve synths (TripleOscillator, Monstro, Watsyn,
  BitInvader, LB302, OpulenZ, Organic, SID, Nescaline, Kicker, Vibed,
  AudioFileProcessor), and the person's own under `~/lmms/presets`.
- A track's `sound` designs a synth in the model's units (one to three oscillators with
  wave, octave, detune and volume; how they modulate each other; attack, decay, sustain
  and release in seconds; a filter with cutoff in Hz, resonance, an envelope and an LFO
  in Hz; a tremolo), written on TripleOscillator and on the track's own shaping, so the
  same fields also shape a preset or a SoundFont instrument. `set` reaches any attribute
  of any synth by LMMS's own name.
- `sounds` lists the presets, the ones matching a `query`, or one preset's attributes,
  and says how `sound` is written. The vocabulary is there and not in the definition,
  which grew to about 880 tokens a step.

Tried against LMMS 1.2.2 on 2026-11-18: 151 of its 153 presets load and render with
sound (the two left out are in LMMS 0.0.9's `channelsettings` layout); one render of
those aborted inside LMMS under eight at once and passed alone. A designed pad, a pluck
and an FM pair rendered; an oscillator at LMMS's full volume clipped, so `volume` 100 is
written as 35. A render now also says how loud the file is (silent, quiet, clipping),
read through ffmpeg where it is installed: three synth tracks at their defaults clipped
and nothing in the notes shows that. Shown in the real app on the QA rig: presets
listed, a piece written with a designed pad, a preset and a shaped bass, and rendered.
Not done, and the person asked for them: effects, automation, external plugins (LV2 and
VST through Carla or VeSTige), a better orchestral library, and guides by style. Lab:
`tests/tools/test_lmms_tool.py`. Owed: whether a model's designed sounds are ones a
person keeps.

**In the app, `lmms` works with recorded sound: a file played, sliced or placed**
(asked by the person on 2026-11-18: "¿también tiene las herramientas para hacer
samplings?", then "añádelo"). Read on 2026-11-18, LMMS 1.2.2's sources:
AudioFileProcessor plays one file at each note's pitch, from `sframe` to `eframe` as
fractions of it, reversed or looped (plugins/audio_file_processor); a sample track
(type 2) holds clips, `<sampletco pos len src>` in ticks (src/tracks/SampleTrack.cpp);
and a `src` under LMMS's samples folder is found by LMMS itself
(`SampleBuffer::tryToMakeAbsolute`). A track's `sample` (`tools/lmms/samples.py`) is a
path or an object:

- played as an instrument: the file, or the part between `start` and `end` in seconds,
  `reverse`, `loop`, and `root`, the note that plays it as recorded. `sound` still
  shapes it (envelope, filter, tremolo).
- `slices`: a number of equal parts or a list of seconds. The track's notes are then
  `s1`, `s2`, ..., one LMMS track per slice as the drum kit is one per drum, so a break
  is reordered by writing notes.
- `clips`: beats where the whole file is placed on the timeline. LMMS does not stretch
  it, so the result says how many beats it lasts at the tempo and at which tempo it
  would fill a whole number.

The file may be in the project, anywhere on the machine, or in LMMS's library (1,004
files here, most of them DrumSynth), which `sounds` lists by folder and searches by
word. Its length is read from a WAV's header and through ffmpeg otherwise. Tried
against LMMS 1.2.2 on 2026-11-18: a wav, an ogg and an mp3 played; a break cut in
eight and reordered; clips at two beats; and a reversed part, which first came out as
the file's silent tail, because LMMS turns the file around before it takes the part,
so a reversed part is now counted from the other end. Shown in the real app on the QA
rig: a break chopped and reordered under a library bass, the break itself placed as a
clip, and the render reported as clipping. Whose recording a file is, the tool does not
know: sampling someone else's song copies that audio, unlike studying its style, and
that choice is the person's. `lmms`'s definition is now about 930 tokens a step. Lab:
`tests/tools/test_lmms_tool.py`. Owed: slices cut
where the hits are (the study finds beats; nothing connects the two yet).

**In the app, `lmms` writes effects and automation** (asked by the person on
2026-11-18, with a modular ambient patch and an orchestral arrangement full of volume and
controller curves as the references). Read on 2026-11-18, LMMS 1.2.2's sources and its
own demo projects dumped with `lmms dump`: an `<fxchain>` holds `<effect name wet>`
elements with each effect's controls (the `*Controls.cpp` of ReverbSC, Delay, Eq,
DualFilter, dynamics_processor, waveshaper, Bitcrush, Flanger, stereo_enhancer,
BassBooster); the mixer's channel 0 is the master; and an automated knob stops being
an attribute and becomes a child element with an id, which an `<automationpattern>` on
a track of type 5 names in its `<object>` (the demos' `mastervol`). In
`tools/lmms/mix.py`:

- a track's `effects` and the song's `master_effects`: reverb, delay (in beats), eq,
  filter, compressor, distortion, bitcrush, flanger, widen, bassboost, in the model's
  units, with `mix`. They are LMMS's built-in effects, so they exist on every install;
  LADSPA and other plugins are not reached yet. The compressor and the distortion are
  LMMS's curve effects with the curve drawn here.
- `automation`: a list of {target, points, curve}, the target being `tempo`, `master
  volume`, or a track and its `volume`, `pan`, `pitch`, `cutoff`, `resonance` or one of
  its synth's own attributes; points are `BEAT:VALUE` in the value's unit. Each lives
  on its own track named `~ target`, replaced when written again and removed by empty
  points, which also puts the knob back as an attribute.

Measured against LMMS 1.2.2 on 2026-11-18, one saw note against the same note through
each effect: reverb and delay leave a tail where the dry note leaves none; the eq's
high cut and the filter take the spectral centroid from 2,795 Hz to about 300; the
compressor lowers the level; distortion came out ten times louder at LMMS's own output
gain and is written at 0.3. A cutoff moving from 200 to 8,000 Hz took the centroid from
646 to 2,466 Hz over eight seconds where the same pad without it stayed at 183; a
volume curve rose and fell as written; a tempo step from 60 to 240 put the kicks a
second and then a quarter second apart. Shown in the real app on the QA rig: a
one-minute soundscape of designed pads, noise, delay and reverb with a cutoff and a
master volume curve, written, checked and rendered. That run also changed the check:
a noise track and a played sample no longer count as harmony, and a track is called
moved only when it then fits over four bars or more, after a sparse bell line was
called miscounted by chance. `lmms`'s definition is about 1,040 tokens a step; the
vocabulary of sounds, samples, effects and automation (about 930 tokens) is in
`sounds`, asked for when needed. Lab: `tests/tools/test_lmms_tool.py`. Owed: effects
by LADSPA, LV2 or VST, sends between mixer channels, and whether a model mixes well by
numbers alone.

**In the app, `lmms` uses the LADSPA plugins the machine has** (asked by the person on
2026-11-18: "que fuera compatible con los plugins que se pudieran agregar", then "mejor
plugins"). What this LMMS can load was looked at first: its LADSPA folder (118
libraries); Carla, which would host LV2 and VST, does not load here
(`libcarla_native-plugin.so` is not installed); and VeSTige has no `RemoteVstPlugin`
in this package. So LADSPA is built, the one format LMMS loads by itself everywhere.
Read on 2026-11-18, LMMS 1.2.2's sources: it searches `LADSPA_PATH`, its own folder and
the system's `ladspa` folders (src/core/LadspaManager.cpp), so a plugin the person
installs is found; an effect is saved as `<effect name="ladspaeffect">` with a `<key>`
of the library and the plugin's label and one `<portPN data>` per control, P the run
and N the port's number, a plugin with one audio input running once a channel
(plugins/LadspaEffect). In `tools/lmms/ladspa.py`:

- the plugins are read from their libraries through `ladspa_descriptor` (ladspa.h),
  each library in a Python process of its own, so one that crashes on loading takes
  nothing with it; once a session, when first asked for. Here: 213 effect plugins from
  111 libraries in 0.3 s. A control's range and default follow LADSPA's hints and
  LMMS's rules for a missing bound.
- an effect of type `ladspa` names a plugin (`calf/Reverb`, or its label) and sets
  controls by their own names; the rest keep the plugin's defaults. An unknown plugin
  gets the close ones, an unknown control the plugin's controls with their ranges.
- `sounds` with `ladspa` and words lists the matching plugins, and with a key one
  plugin's controls.

Checked against LMMS itself: for five plugins used in LMMS's demo projects (calf
Reverb, caps AmpV and Plate2x2, tap_stereo_echo, sc4) the control count, their port
numbers and the linking are what LMMS saved. Rendered with LMMS 1.2.2: calf Reverb,
Plate2x2 and tap_stereo_echo leave a tail where the dry note leaves none. Shown in the
real app on the QA rig: reverbs searched, one's controls read, a piano through a TAP
echo and Calf Reverb rendered. Not done: LV2 and VST, which need Carla or a VST bridge
this install lacks, and plugin instruments. Lab: `tests/tools/test_lmms_tool.py`.

**In the app, `lmms` has a guide to each genre, and a skill says how to compose**
(asked by the person on 2026-11-18: "que sepa manejar todo hasta orquestal ... de todos
los estilos que yo quiera", "es importante que lo haga sin confundirse"). A model knows
a genre by name and mixes its details with its neighbours'. Two things:

- `style` (`tools/lmms/styles.py`): 22 guides (synthwave, lo-fi hip hop, boom bap,
  trap, house, techno, trance, drum and bass, dubstep, ambient, pop, rock, funk, disco,
  reggae, reggaeton, cumbia, bossa nova, jazz, blues, cinematic orchestral, chiptune),
  each the tempo, the feel, the harmony and chord loops as degrees, one bar of drums as
  a grid and as the notes of a `drums` track (swung styles as notes, since a grid
  cannot say them), the bass, the sounds as this tool makes them, the form and the
  production. About 320 tokens a guide, returned one at a time, found by the names a
  person uses in English or Spanish; a genre without one gets the list and is told to
  search the web or study a recording.
- the built-in skill `compose-music`: know the style first (`style`, the web, or
  `study_song` on a reference, never its tune), choose the sounds, write in sections
  counting each bar's beats, `check` after every write, render and read the level, hand
  it over and ask. It is hidden where `lmms` is not registered
  (`cli._skills_hidden`), as a skill for a switched-off MCP server is.

Where the guides come from, read on 2026-11-18 by a research pass that opened pages and
marked what it could not find: Mode Audio, Attack Magazine, MusicRadar, Native
Instruments, Sound on Sound, Splice, Hooktheory, LANDR and Wikipedia's genre articles;
each guide names its pages in `sources`. The pass found tempo and a drum pattern for
most of the electronic genres, and little for others: for pop and rock no tempo, for
cumbia and bossa nova no step-level rhythm, for cinematic orchestral only search
snippets. What a guide says without a source is listed in its `unsourced` field and is
common practice written from memory, which section 6b calls a hypothesis: the kick and
hat of some patterns, most chord loops, most forms' bar counts, and nearly all of the
cumbia, bossa nova and orchestral guides. Sources also disagreed (synthwave's snare,
house's closed hat, reggae's rockers); one reading was taken. No guide is measured: a
piece written from one has not been judged against its genre by anyone.

The skill loads by itself on 12 of 14 requests for music and none of 19 other requests,
over the seventeen skills on the author's machine; with only the three built-in skills
no message reaches the floor for any of them, the limit `tools/skills.py` already
states. Shown in the real app on the QA rig: "hazme una canción de synthwave" loaded
the skill, and the guide was read, a sixteen-bar piece written, checked and rendered.
That run found a mistake in the check and in `study_song`: a loop of `Am F G F` was
read as `Am F`, since a two-bar loop fits three bars of four; the shortest loop that
fits about as well as the best is now taken (a deterministic fix). `lmms`'s definition
is about 1,110 tokens a step. Lab: `tests/tools/test_lmms_tool.py`, which also checks
that every drum line of a guide parses and fills its bars and that every preset a
guide names is one LMMS ships. Owed: the unsourced parts read from a source, and pieces
written from the guides judged by a person.

**Automatic mode asks nothing about files; the guard's refusals are its guardrail**
(decided by the person on 2026-11-18, shown a card for a script that rewrote its own file:
"en modo automático no quiero que me haga esas preguntas ... solo los guardrails para no
borrar archivos del sistema"; then "sería un modo como el de omitir permisos pero el guard
rail de que no pueda eliminar archivos del sistema es importante"). This replaces the
2026-11-03 rule, under which the mode answered only deletions that go to the trash and kept
a card for whatever destroys for good, the whole project, credentials and home folders.
With the mode on, `AutoMode.kept_asking` now allows every question the guard puts, permanent
deletions included; the one question kept is adding an MCP server (`every_time`). What the
guard refuses was never a question and stays refused in every mode: operating-system and
package-owned files, `/`, the home directory itself, the protected home roots (`~/.ssh`,
`~/.gnupg`, the shell's own files, the trash) and the session's `.cogito/`. That is Claude
Code's `bypassPermissions` and Codex's `approval_policy = "never"` (read 2026-11-03, with
the entry above), with the refusals kept. What is given up, knowingly: the 31 spellings the
2026-11-03 rounds found now run unasked, so a command can lose the project, a home folder or
credentials outside the protected roots for good, and a page the model read can steer it
there. With the mode off nothing changes: the narrow judgement (`_beyond_trash`) still
decides what `in_project` answers. Lab: `tests/guard/test_auto_mode.py` (no file question
kept with the mode on, system files still refused, the MCP question kept),
`tests/guard/test_auto_mode_shim.py`, `tests/test_cli_auto_mode.py` (fail before). `chat`
and every benchmark have no window approver, so they are unchanged.

**In the app, the model publishes pages to the project's gallery, which the person opens and
shares** (asked by the person on 2026-12-01: "Añade algo similar a los artefactos de claude
code dentro de cogito y que estos se puedan compartir de igual manera, estos tienen que quedar
almacenados y dentro de la interfaz una forma de visualizarlos"; then "los artefactos son por
proyecto"). Read before building, all on 2026-12-01 (cogito-lab
research/2026-12-01-artifacts): Claude Code's artifacts (code.claude.com/docs/en/artifacts.md:
one self-contained page per artifact, republished in place as a new version, private until
shared, scripts only from five CDNs and fonts from Google Fonts, images inline, 16 MiB a page;
their numbers); the source of Vercel's ai-chatbot, LibreChat and Open WebUI, which create an
artifact by tool call or tagged text, render it in a sandboxed iframe or a separate origin, and
share it only by download; Electron's security checklist and its protocol and session docs (a
custom scheme over file://, a handler per session, one webRequest listener per session); the
W3C TAG's capability URLs (unguessable, revocable, no Referer, out of search engines); and
Starlette's FileResponse, which never answers 304 by itself (its source).

- `artifact` (`tools/gallery`) writes a page into `<project>/.cogito/pages/<id>/`, one folder
  per project, as a version folder that never changes plus a record. It finds by itself the
  local files the page references, inside the project only, and returns the page's id,
  version and size, never the page. The guard already keeps `write` and `edit` out of
  `.cogito/`, so only the tool and the window's routes write there. A small change goes as
  edits against the latest version. A list or a read opens its row onto the list.
- The «Artefactos» tab lists the project's pages. Each opens in a WebContentsView of its own
  on a per-project partition, through the `cogito-page:` scheme, which main serves from the
  core with the token only main holds. Each page is its own origin, so its `localStorage`
  works and is its own. It runs under the page CSP, a webRequest allowlist and a dead proxy
  that only the allowed hosts bypass, with WebRTC kept to proxied UDP, and with no
  permissions, dialogs, downloads or popups; an address it tries to leave for is offered to
  the person, not followed. At most three views live.
- «Compartir» serves the page's latest version on the LAN address only, at a 128-bit
  capability URL with a QR code, until the person stops it or the app quits; at most 32
  connections at once. The QR encoder is ours, checked by decoding every version 1-40 with
  zbar. «Exportar» writes one self-contained HTML file, under 64 MiB, with the page policy
  as its first element.

An adversarial review of the first build found, and the lab now covers: the export's policy
placed after page markup; an export that a repeated image grew to gigabytes; the share
server's unbounded threads; alert and confirm boxes and WebRTC from a page; a page updated
while its tab was hidden shown stale; quadratic CSS scanning; a page title overwritten by an
edit; and `path` publishing a folder outside the project. Shown in the real app on the QA rig:
a publish and its «Abrir», version 2 by edits reloading the open page, the version picker
showing version 1, the gallery, a share link fetched from outside the app (gzip, the policy,
304, 404 for another token) and its QR decoded with zbar, an export, and a deletion to the
trash that stopped its share. Only a core the desktop started registers `artifact` and the
share service, so `chat` and every benchmark are unchanged. Owed: whether models publish
pages the person keeps, and how often they reach for the tool.

**In the app, an artifact can be shared over the internet, and the person chooses whether
visitors get its JavaScript** (asked by the person on 2026-12-01: "check the
tunnel and all the use cases that involves that, also check the security when sharing the
tunnel we dont want people to get hacked because of that"). Read before building, all on
2026-12-01 (cogito-lab research/2026-12-01-artifacts, TUNNEL.md and notes/tunnel-*.md):
Cloudflare's Quick Tunnel docs (no account, a random trycloudflare.com name that dies with the
process, 200 in-flight requests, no uptime promise, for testing) and cloudflared's source
(`--url` makes one catch-all ingress to that origin; the metrics server's `/quicktunnel`;
quick-tunnel credentials stay in memory); its release 2026.11.2 and GitHub's asset digests,
pinned here; vendors' reports of trycloudflare.com used for malware and phishing since 2024;
MDN on CSP `sandbox`, `form-action`, Permissions-Policy and COOP; the W3C TAG on capability
URLs; and the alternatives (Tailscale Funnel, dev tunnels, ngrok, ssh services), not built.

- `cloudflared` is a catalog component (`setup/catalog.py`), downloaded only on the person's
  click, verified against the pinned SHA-256 before every run, never updated by itself;
  `setup/tunnel.py` runs it against a listener on 127.0.0.1 that holds only the pages shared
  this way, with its own config file, no `TUNNEL_*`/`CFDPATH`, a private `HOME`, the hostname
  taken from its own output, and a registry that the next core reaps. It stops with the last
  share, when the window changes project, and first when the core closes.
- Each share has its own token, expires after an hour or a day, and serves the version the
  person was looking at, pinned by content; a newer version goes to the same link only on a
  click, after its own check. Visitors get a wrapper Cogito writes (a banner, then the page
  in a sandboxed iframe whose `frame-src 'self'` keeps it from navigating out); a request
  with a body gets 400 before any path is read, and a page opened as a top-level document,
  an unknown or ended token all get the one 404; per-visitor and per-share limits; no
  visitor address is kept.
- An adversarial review found that while a page may run script it can send what visitors
  type to any server through WebRTC (Chromium, Firefox and Safari ignore CSP `webrtc`, and an
  about:blank child brings RTCPeerConnection back), write the clipboard (ClickFix), build a
  password field at runtime and load code a third party can change from jsDelivr or unpkg; that
  a system cloudflared config could redirect the tunnel; and that the model's `computer` tool
  could press the share button. So a share without scripts serves none at all (`sandbox=""`,
  `script-src 'none'`). Scripts run only while a box that says what they allow is ticked:
  the person chose to keep that choice on 2026-12-01, after comparing it with Claude's shared
  artifacts, which always run their JavaScript, and then to have it ticked by default ("on by
  default"). Never for a page with WebRTC, clipboard or paste-a-command markers, and then under
  curated CDNs only and a guard script, which is best effort and described as such. A page
  with a password field, static or built at runtime, is not shared; the secrets check shows
  what looks like a key or a home path before the link exists; nothing is shared while the
  model holds the desktop (within a minute of its last action). A second review found that
  frames built at runtime got past the guard and that `<link rel=preconnect>` escapes CSP;
  the guard now removes every frame and connecting link, such pages are refused, the
  secrets check reads every non-binary file, and the share names the exact files it was
  checked on (`snapshot`), so a page that changed since is checked again.
- Lab: the tunnel against a fake cloudflared (flags, environment, config, hostname source,
  orphans), the tgz extractor, the listener (headers, both modes, pinning, limits, expiry,
  the 404s, no second request on a connection), the scans, the routes, and a real-Chromium
  test against the real ShareService in both modes: with scripts off nothing runs; with them
  on, RTCPeerConnection is gone or unreachable, no UDP packet leaves (also from srcdoc,
  javascript: and shadow-root frames built at runtime, which reach their port and the
  clipboard without the guard), `execCommand('copy')` is refused, and navigation, popups,
  forms and downloads fail. The readiness probe runs against a real TLS server (SNI, Host,
  the certificate's name, Cloudflare's own robots.txt). Shown in the real app on the QA rig:
  the share panel's «Internet» mode with its facts, the JavaScript box and its warning, the
  duration, and the download button.
- Live against Cloudflare on 2026-12-01, from the QA rig. After three tunnels in two minutes
  the next was refused with a 429 ("quick tunnel provisioning failed with status 429"), now
  its own message. In one run a new name answered NXDOMAIN at 1.1.1.1 for about a minute
  after cloudflared printed it, and trycloudflare.com's negative TTL is 60 s, so a resolver
  asked that early says "no such host" for up to a minute more. So the readiness probe asks
  1.1.1.1 over DNS-over-HTTPS and connects to that address with the name as SNI and Host,
  and a link not seen answering within its wait is still returned, marked as not confirmed
  («El enlace puede tardar un momento en abrir»), and confirmed later. That run found two
  faults in the probe: httpx 0.28's `httpx.get` takes no `extensions`, so the probe always
  failed (a lab fake that took any keyword hid it), and Cloudflare's edge answers
  `/robots.txt` itself with no tunnel behind it (seen after a stop), so a 200 there proves
  nothing; the probe now needs the listener's own lines after Cloudflare's block. Then a
  share gave its link in 9 s, confirmed, and it answered through this machine's resolver
  within 14 seconds of the click. Through Cloudflare every header arrived as sent, the inner
  page carried the script policy and the guard, opening it top-level, another token and the
  root got 404, a POST got 400, the built-in browser drew the page under its banner with its
  script running and no console error, and «Dejar de compartir» and closing the app each
  left no cloudflared and a link answering 530. A request with no fetch metadata (curl, an
  old browser) still gets the inner page, under its `sandbox` policy.

Only a core the desktop started has any of it, so `chat` and every benchmark are unchanged.
Owed: Quick Tunnel creation time and failure rate beyond these few links, behaviour across a
network change or a suspend, and how often recipients' networks block trycloudflare.com.

**In the app, the model writes music as an FL Studio project and installs open-source
plugins for it, and a tool for someone else's program exists only where the program is**
(asked by the person on 2026-12-01: "añade soporte para fl studio de manera nativa, quiero
que pueda editar canciones, descargar plugins ... es un conjunto de herramientas separado
a lmms y que detecte la instalación nativamente en la pc, igual debería suceder con lmms,
si no está instalado no se activa, debería pasar así con todas las herramientas de software
externo"; then, shown the design: "Sí, constrúyelo", plugins from "Solo el registro", and
FL Studio installed by the agent). Read before building, all on 2026-12-01 (cogito-lab
research/2026-12-01-fl-studio):

- FL Studio cannot be driven from outside for this. Its Python API (MIDI controller
  scripts) sets steps, mixer and plugin values and moves the transport, and cannot make a
  channel, load a plugin or a sample, write piano-roll notes, place a playlist clip, or
  open, save or render a project (its manual and API stubs); a dozen MCP servers built on
  it list the same gaps in their READMEs. Image-Line staff answered "We are working on it"
  to a request for an MCP server (their forum, 2026-04-17); none is released.
- The project file holds all of that. PyFLP (GPL-3.0, and the fork kept for 2024 to 2026)
  and DawVert (GPL-3.0) read and write it; both were read for the format and no code is
  taken. FL Studio renders from its command line, `FL64.exe /R /E<format> PROJECT` (its
  manual), in its own window.
- There is no Linux build: it runs under Wine by users' reports, with no statement from
  Image-Line. Its EULA bans reverse engineering "the Products" and says nothing about
  project files; nothing here reads the program's binary. The trial saves projects it
  will not reopen (its manual): the registration events of a file are never changed.

So `flstudio` (`tools/flstudio`) edits the file as `lmms` does, and FL Studio is run only
to open or render it:

- `write` makes a project or changes one: `channels` (a drum, any sample of FL Studio's
  packs or a file of the person's, a native synth at its default, or one of its presets),
  `patterns` (the notes one channel plays in one pattern, as `lmms`'s text or as steps,
  `x...x...x...x...`), `arrangement` (a pattern on a track at bars, `1-16` repeating it,
  in place of that pattern's clips on that track) and `remove`. A new project is FL
  Studio's own empty template, found in the install. An existing one is spliced: every
  event the tool does not build stays byte for byte, and the file as it was before the
  conversation's first change to it is kept as `NAME.flp.bak`. A file changed since the
  session read it is refused once, as with `lmms`.
- `read` returns the version, tempo, channels, each pattern's notes and the playlist;
  `check` is `lmms`'s review over the notes as the playlist plays them; `sounds` lists
  FL Studio's drums, synths, presets and samples; `render` and `open` run FL Studio.
- A pattern is written once and placed many times, which `lmms`'s tracks cannot do.

What our own reading of the format found, on FL Studio 2026.2's 168 projects (saved by
versions 10.9 to 26.1) and 10,091 presets and scores:

- All of them come back byte for byte.
- From 25.2.3 the event 172 holds one byte. It is written `AC 01 01 00` and then a text
  event naming the program, in all 183 files that have it. Read as four bytes, or as a
  length and that many bytes (the fork's rule for 2026), the file still comes back the
  same, but the events after it are framed wrong and the tempo, the current pattern and
  the title are never seen. With one byte every project has its tempo.
- A playlist clip is 32 bytes up to 20.8, 60 from 20.99, 80 from 24.2 and 88 in 2026:
  every playlist of each version divides by its size, where the fork's rule (80 from 24)
  misreads the two 24.0 and 24.1 files. A clip names its track from the last one, 499
  being the top, in every version. What a new clip's record holds past its first 32 bytes
  is what 13,800 pattern clips of those files hold; for 2026 that is 22 clips of one file.
- Event 9 is what makes a project play its playlist: at 0 FL Studio rendered one bar of an
  eight-bar playlist, at 1 all eight.
- Files are changed only for versions 20 to 26; others are read.

`fl_plugins` lists what FL Studio's plugin database and folders hold, searches the Open
Audio Stack registry (data CC0-1.0: 641 open-source plugins on that day, each file with a
URL, a size and a SHA-256; 413 with a zip for 64-bit Windows) and installs one: the zip is
downloaded, its size and SHA-256 checked, and only `.vst3`, `.clap` and `.dll` plugin
files are copied to where FL Studio looks (`Program Files\Common Files\VST3`, `CLAP`,
`VST2`; inside the Wine prefix on Linux), with a record that `remove` reads. Nothing
outside the registry is installed and no installer is ever run, the person's choice. An
install or a removal is asked about every time, automatic mode included
(`ExternalTool.actions`, `guard.auto.PLUGIN`): a plugin is a program FL Studio runs from
then on. Listing and searching are not asked about. OwlPlug and Open Audio Stack's own
manager were read: the first hands an installer to the person, the second runs it
silently; neither is taken.

A tool for a program the person installed is registered only where the program is found,
looked for again for each conversation. `tools/programs.py` holds the ways of looking:
PATH, a Flatpak's exported launcher, an AppImage, Windows' and macOS' folders, and Wine
prefixes (the environment's, Wine's default, winetricks', Bottles', Lutris', PlayOnLinux',
CrossOver's, Steam's, and the ones Wine's menu entries name), read from their files
without running Wine. FL Studio is found by its folder or by the path its installer
writes to the registry; LMMS, until now only on PATH, also as a Flatpak, an AppImage, on
Windows and on macOS; `study_song` is beside either music tool. `cogito doctor` lists
them, and a skill that names FL Studio is hidden without it. Only the PATH install of LMMS
and a plain Wine prefix of FL Studio were tried; the other places follow each program's
packaging and documentation.

Tried against FL Studio 2026.2 (26.2.0.5858, the trial, installed with the person's leave
in a Wine prefix of its own, Wine 11.21) on 2026-12-01: found in 0.05 s; a project the
tool wrote from the template (five channels, three patterns, eight bars) opened with its
channels, steps, notes and clips where they were written, and was rendered through the
tool in 14 s, eight bars at 124 bpm, peak at 91% with nothing clipped. FL Studio closed by
itself after the render; a demo that names a plugin the trial lacks waited on a dialog.
Each kind of sound was then rendered alone: a sample and a channel preset sound, and of
the 27 native synths offered by name, 22 sound at the preset the tool picks (`Default`,
else the first), Wasp and Wasp XT came out silent, and Kepler, Kepler Exo and Transistor
Bass waited on a dialog of FL Studio's own. FL Keys was silent in its first two renders
and sounded in a later one, so a render can come before a sampled synth is ready; the
render's level says when a file is silent. Twelve generators that are not a sound by
themselves (controllers, a video player, ReWire, the slicers and others that play a file
they must be given) rendered silent or waited, and are not offered
(`content.NOT_INSTRUMENTS`).
Shown in the real app on the QA rig: a write and a check as their rows, a registry search,
and the card for an install, which is also put with the automatic mode on. The two
definitions are about 900 and 295 tokens a step (four characters a token), paid only where
FL Studio is installed. Only a core the desktop started registers them, so `chat` and
every benchmark are unchanged. Lab: `tests/tools/test_flstudio_flp.py`,
`test_flstudio_tool.py`, `test_fl_plugins.py`, `test_programs.py` (FL Studio's own files
are read where it is installed).

An audit of the three tools on 2026-12-02 found, and the lab now covers: the commit that
added them left `notes.py` out. `.gitignore`'s `notes*`, meant for working notes, matched
it; the file stayed on its author's disk, where every test passed, and from a clean clone
the tools did not import. `.gitignore` now excepts that file, and a lab test
(`tests/test_core_tracked.py`) asks git for ignored Python files under `core/`.
`write` also wrote the copy of the file as it was, and its own temporary file, through
whatever was at those names: a link planted in a project cloned from someone else made it
overwrite or create a file outside the project, and `render` let FL Studio write through
a link at the audio's name. The project and its `.bak` are now files made new, under a
name made for the call, and renamed into place (open(2): with `O_CREAT` and `O_EXCL` no
link is followed; rename(2): a link at the new name is overwritten, not what it points
to; both read 2026-12-02). A link at the `.bak`'s name or at the render's output is
refused, and the folder a project's name is in must itself be inside the project. Shown
in the real app on the QA rig: with a link at `tema.flp.bak`, the file it pointed at
outside the project held the project's bytes before, and is untouched now.

Not tried: a Windows or macOS install, a Bottles prefix, a plugin downloaded from the
registry and found by FL Studio's scan (the install ran on zips the tests build), and a
registered FL Studio saving a file the tool wrote and the tool reading that back (the
trial's save is below). Not built in the file: effects and mixer routing, automation
clips, changing or removing a channel, a synth designed parameter by parameter, and
plugins that come as an installer. Owed: whether a model writes music in FL Studio a
person keeps.

**In the app, the model sees and changes the project open in a running FL Studio** (asked
by the person on 2026-12-01: "Integra adicionalmente también el modo en vivo, quiero que el
modelo pueda tanto ver como editar los archivos o por medio de la app, quiero esas 2
opciones ... que edite el programa FL en vivo"). `flstudio` writes the file; `fl_live`
talks to the FL Studio the person has open. Each does what the other cannot. The file
holds channels, a pattern's notes and the playlist, which no script can make. Live reaches
the tempo, the rack's and the mixer's knobs, steps, plugin parameters, patterns' names,
markers and the transport: heard at once, and taken back with FL Studio's own undo.

Read on 2026-12-01 (cogito-lab research/2026-12-01-fl-studio, notes/integrations.md): the
MCP servers that drive FL Studio live leave a command in a file and wake a controller
script with a MIDI message (karl-andres/fl-studio-mcp; geezoria/FLStudioMCP, which calls
the wake "required on FL 2026"), or pack commands in SysEx (rosasynthesiz/flstudio-mcp);
one runs whitelisted commands only (flstudio-mcp-mac); one is read-only until write mode
is turned on for the session, reads back after each edit and never saves
(postfader-fl-studio-mcp). All are for Windows or macOS. Taken from them: the file and the
MIDI wake, fixed operations, asking once a session, the read-back. The rest was measured
here, on FL Studio 2026.2 in a Wine prefix, on 2026-12-01 and 2026-12-02 (notes/live.md):

- FL Studio's Python (3.12.1) gives a script no socket, runs no thread between its calls
  and calls nothing while FL Studio sits idle; a MIDI message to the script's device calls
  `OnMidiMsg`. A script opens files only inside its own folder, by the name FL Studio
  gives that folder, and can never remove or rename one. So a request is a file in the
  script's `link` folder, the wake is controller 119, the reply is written in place,
  Cogito removes both files, and the script remembers what it answered. A first version
  wrote through another drive letter and renamed its reply: it loaded and did nothing,
  with no error to read.
- FL Studio ties a script to a MIDI input in its registry (`Devices\MIDI input\DEVICE`:
  `ScriptFolder`, `Type` -3, `Enabled`), written when it closes and read when it starts.
  `connect` installs the script and writes that with `wine reg add` while FL Studio is
  closed; with FL Studio open it tells the person where to set it. Wine wrote such a
  change to its registry file 28 s later with FL Studio running, so the device `connect`
  set is also kept in a note, read for two minutes. On Linux the device is
  the kernel's `Midi Through` port and the message is one event written to
  `/dev/snd/seq`. A request is answered in 10 to 40 ms.
- `fl_live` has seven actions: `connect`, `state`, `track`, `steps`, `params`, `set`,
  `do`. Only fixed operations exist; nothing runs text as code. `set` takes decibels,
  hertz and percentages, and `units.py` turns them into knob positions by laws fitted to
  seven points each, read from FL Studio's own figures (a mixer fader's gain is
  (20^x - 1)/(20^0.8 - 1); the largest residual is 0.0002 of the knob). What is reported
  back is read from FL Studio a quarter of a second later: a mixer track's mute and the
  transport show only after the script's call has returned. Steps get an undo point of
  their own, since FL Studio keeps none for them. `patterns.clearPattern` is not used: it
  opens a window and does not return until the person answers.
- The trial. Asked to save, it opens its purchase window and then writes a file whose
  short values are scrambled: the tempo read 252,586, and the registered mark (event 28)
  is 0 where all 168 of FL Studio's own projects have 1 or 3. The trial did not open that
  file again. So `fl_live` does not save in a trial, and `flstudio` refuses such a file
  where before it reported what it misread (a deterministic fix). The scrambling is the
  trial's lock and is left alone.
- The two work together: `flstudio` writes, and its `open` loads the file in the FL Studio
  already running, which asks the person first when it has unsaved changes; `open` says
  so.

The person is asked once a session before `connect`, `set` or `do`
(`ExternalTool.session_only`, `actions`), never remembered past it; reading is not asked
about. `fl_live` is registered only where FL Studio is found in a Wine prefix, in a core
the desktop started: `chat` and every benchmark are unchanged. Its definition is about 815
tokens a step (four characters a token): each list declares only the key that says which
thing, and the other keys are checked when the call is read, which saved about 430.

Shown in the real app on the QA rig against the real FL Studio: the card once, then
connect, state, a change (tempo, two channels, a mixer track, a pattern's steps) and play,
with no further card; FL Studio's window showed each and played. With the tools alone: a
project written and opened, changed live (tempo, three channels, two mixer tracks, an
equalizer band, steps in two patterns, a plugin parameter, a marker), then a channel added
in the file and loaded in the running FL Studio, where `fl_live` read it. Lab:
`tests/tools/test_fl_live_device.py` (the real script against a stand-in for FL Studio's
API, under the same limits on files), `test_fl_live_link.py`, `test_fl_live_tool.py`, and
a check that every `midi` name the script uses is in the installed FL Studio's `midi.py`.

Not tried: a registered FL Studio (saving, and reading the file it saves), a project with
hundreds of channels. Not built: Windows and macOS, where the device would be a loopback
MIDI port (the tool is not registered there); a plugin's presets and one effect's bypass,
whose calls did not read back. Owed: no model has used it. The measurement is whether
Qwen3.8-Flash on Motoris mixes and programs steps a person keeps, and in how many calls.

**The FL Studio tools after their audit** (asked by the person on 2026-12-02, «arregla
todo incluyendo los puntos de la auditoria»). An audit of `flstudio`, `fl_plugins`,
`fl_live` and `tools/programs.py` (nine audit skills over four slices, each finding checked
blind by a verifier) left 53 findings in a plan of 41 items. The two most severe are in the
entry above. The person decided six questions before any code changed, shown each choice
with an example:

- The `.bak` is written once, at a conversation's first change to a file, as a new file,
  and never overwritten later in that conversation. The result says which version it holds:
  the person's file, the conversation's own first version, or that it replaced a backup an
  earlier conversation left.
- `arrangement` replaces a pattern's clips only on the track it names, and says how many
  it took off. Two items for one pattern and track in one call are refused.
- `flstudio write` is refused while the live link sees the same project open in FL Studio
  with unsaved changes. A write that goes ahead says the open copy is older, and `fl_live
  do save` is held once after it, in each conversation, until FL Studio is told to reopen
  the file.
- `read`, `check` and `open` are confined to the project, as `write` and `render` were.
- `fl_live` keeps one approval a session, and its card names every action it covers.
- `flstudio` may import `lmms`'s `score`, `review` and `mmp`'s view, and nothing else.
  The package docstring says so.

The rest were deterministic fixes. Each has a lab test that fails before and passes after:

- File. The parser checks the size before reading and stops at 64 MB or 1,000,000 events
  (FL Studio's 47 demo songs are under 8 MB and 20,000 events; both limits are choices).
  One call places at most 20,000 clips, and a project the reader would refuse is not
  written. `bars` must be ASCII digits from 1 to 9999, and a reversed range is refused. A
  write that did not read the file no longer counts it as read. Drums are told by a word
  of the channel's name (before, «Chord Stab» and «Atom Keys» were drums).
- Notes and rendering. `check` reads each pattern's notes once (806 to 47 ms on a project
  of 400 clips) and keeps the project's index until an event changes. A clip plays the part
  of its pattern between its start and end offsets, moved to the clip's start; with no
  offsets it plays the pattern's own length. That is what FL Studio 2026.2 rendered on
  2026-12-02: one hit, at beat 2, for a clip one beat in over hits on beats 1 and 4. It
  does not loop a pattern inside a longer clip, so audit item P2.21, which assumed it did,
  was not applied.
- Render. FL Studio's `/R` writes over an existing audio file in place, through a hard
  link, and has no switch for the output's name (tried the same day). So it renders a copy
  of the project under a hidden name made for the call, and its audio is renamed over
  `NAME.FMT` only when FL Studio exits 0 and wrote a non-empty file. A render stopped,
  timed out or killed by a signal says which.
- Text from a file, the registry or FL Studio reaches the model as one capped line under a
  line saying it is data, not instructions: pattern names, plugin names and licences,
  record paths, a server's redirect.
- `fl_live`. `connect` no longer takes over a MIDI input that runs another controller's
  script, and reassigns when its own input is gone. A hello left by a killed FL Studio is
  no longer an «old script» error. A link error after a change was sent says the change may
  already be in FL Studio. `do undo` takes back only this conversation's own steps: not
  past them, not after a change FL Studio keeps no undo step for (the equalizer), and not
  when the project no longer reads as the change left it. A scripting API other than 45
  is warned about.
- The undo guard was checked against the real FL Studio 2026.2 on 2026-12-02. Its history
  hint is `N/M`, N counted back from the newest (`1/1` at start, `1/2` after one change,
  `2/3` after an undo), as the lab's stand-in had it. Two things the stand-in did not have
  let `do undo` take back the person's own edit there. First, the history holds
  `UndoCapacitySelect` steps (100 by default, from FL's registry); once full, the hint
  stays `1/100`, so a change that fills it is no longer offered for undo. Second, FL never
  calls the script's `OnProjectLoad`, not even for a project opened from its own menu, so
  "another project was loaded" could not be seen from the script's hello. The mark now
  keeps what the change's read-back showed, and undo goes ahead only while the same reads
  show the same. On the real program both cases are now refused, and 9 kinds of change
  that make an undo step were each undone.
- The single-writer checks held on the real program. A project with a stored title pinged
  that title, and `changed` went to 1 after a `set`; the write was refused and the file was
  left as it was. A project the tool made has no stored title and pings `""`, so such a
  write is only warned about. A full `state` of FL Studio's largest demo projects (282
  channels, 126 mixer tracks), a 2,048-parameter plugin's `params` and `steps` took 11 to
  48 ms each. 120 full states in one request took 115 ms, while FL kept playing. So item
  I.1, which feared a read could hold FL's interface, needs no cap.
- `fl_plugins`. An install is all or nothing: it names its targets before moving anything,
  puts back what it placed when a step fails, and writes its record to a new file renamed
  into place. An unreadable record is kept aside as `NAME.corrupt`. `remove` trashes only
  files inside FL Studio's plugin folders, never through a plugin folder that is a link.
  It leaves a file the person replaced since (the hash install recorded) and a file
  another package's record names. The registry's cache is checked before it is written,
  and the last good one is used when a fetch fails. A download is hashed as it streams to
  a file under Cogito's cache, not in memory or a tmpfs (peak 434 to 33 MB on a 200 MB
  zip). Redirects are followed by hand, never to `http`, and the result names the host. A
  broken, encrypted or folder-only zip is answered, not raised. A zip with two builds of
  one plugin installs the 64-bit one.
- `programs`. A Bottles command is `bottles-cli run -b BOTTLE -e EXE -- ARGS`: there is no
  `-a` in Bottles' `run` (its parser's source, 51.9 to 67.7; no Bottles was run here). A
  path with a quote, `$`, a backtick, `!` or a control character is refused. A program's
  log is read from its last 4 KiB, and a thread keeps it small while the program runs. A
  stop sends SIGTERM to the group and SIGKILL after 2 s. `Ran` says whether the run was
  stopped or timed out, apart from its exit status.
- `check_tree` fails when git ignores a Python file under `core/`.
- After a reset, `flstudio` forgets the projects it read and the backups it wrote, and
  `fl_live` forgets its undo mark. That is main's ON_RESET hook from 04836fa; these tools
  came from another branch.
- `lmms` and `flstudio` share their project-file helpers in `tools/project_writes.py`
  (18 copied definitions before, none after). Every message stays in each tool's words.
  Joining them closed three gaps `flstudio` still had and `lmms` no longer did. A NUL byte,
  a link loop or a link to a name too long to look at raised. A project name over 226
  characters could not be written. A render that touched full scale was called fine.
  `render` also refuses a path outside the project before it looks whether it exists.
- A render (`lmms`) or a study (`study_song`) ended by SIGHUP or SIGINT from elsewhere was
  called stopped or timed out. `lmms` now reads `Ran`'s flags, and `study_song` gives
  ffmpeg's own signal as 128 plus its number.

An adversarial review of the result (five areas, each finding re-run by an independent
skeptic) confirmed 33 more and refuted none. All of them are fixed above. Among them: a
write the tool itself could no longer read (97 MB), a backup message that was false after
the person saved, an undo that went past the tool's own steps, a Bottles command no Bottles
accepts, and a plugin left unrecorded by a zip with two builds.

A second review, of what changed after the first (five areas, each finding re-run by two
skeptics), confirmed 21 more and refuted none. All are fixed:

- Clip windows. `read` and `write` counted the song from the clips' stored lengths, where
  `check` plays a clip with no offsets at its pattern's own length, so after a pattern grew
  they said 4 bars and `check` 7. Both now use one rule. A note held past a clip's end is
  cut there, as FL Studio cut the hits of a half-bar window. A clip whose end offset, or a
  stray far note, would play past the longest song `check` reads is refused, naming the
  track, the bar, the pattern and the note; before, a crafted end offset made `check` read
  11 million bars for minutes. With every pattern clip muted, `check` says it read the open
  pattern alone.
- `fl_live`. A reset keeps the session's id, so a save held before it went through
  unwarned after it; the hold is now per conversation. The undo check read at most eight
  pattern steps and never a plugin parameter; it now reads all of a change, and a change
  it cannot read back (a colour, any playlist track change, a parameter its read does not
  reach) offers no undo and says why. A change
  made with steps still to redo was counted as one step. A change of a kind that makes no
  undo step was sent to Ctrl+Z when the history was full. A read FL refuses after the first
  now means the project changed. The lab's stand-in keeps no undo step where FL keeps none.
- Shared helpers. A closed folder outside the project is answered as outside it (for
  `lmms`, by `write` and `render`; its `read`, `check` and `open` work outside the project
  on purpose), and a sample in a closed folder names the closed folder. A backup name too long is named as the
  backup's. A render's level is measured on each channel and over up to an hour, so a mix in
  antiphase is not called silent and one clipping side is called too loud. A change keeps a
  private project, and its `.bak`, private.
- Signals. `programs.run` gives a program ended by a signal from elsewhere as 128 plus the
  signal, as a shell does, and the render and open messages name the signal. `study_song`
  no longer blames the file for an ffmpeg ended from outside. «Detener» while `lmms` reads a
  sample's length ends ffmpeg and writes nothing. `lmms` counts its sample-clip tracks.

A third review, of those 21 fixes, confirmed 24 more and refuted none. All are fixed:

- `check`'s limit is also 7,200 bars, so a song in 1/16 within the beat limit no longer
  takes minutes (the review's cost grows with the square of the bars). `write` refuses a
  clip that would play past that limit and names the last bar it may start at. A crafted
  time signature (a denominator of 255) is a structured error, not a crash. An error about
  the open pattern names no clip, and a playlist of audio clips alone is said to hold no
  pattern.
- A rewind or redo keeps the session id, so a held save went through after it. The loop
  now fires `ON_REWIND`, and `fl_live` counts it like a reset. Nothing subscribes to it in
  `chat` or a benchmark.
- The undo check reads every step a change wrote, past the pattern's length, and keeps
  what its reads showed before each undo, so a redo that is not the tool's is refused.
  `fl_device.py` changed, so a copy installed before this asks for `connect` again.
- `put()` keeps the mode of a project reached through a link inside the project, makes its
  scratch file 0600 when a mode is kept, and keeps a mode only as far as the filesystem
  allows. A backup is blamed for a name too long only when its name is past the folder's
  own limit. A render of exactly an hour is not called cut short. A home folder of a user
  who does not exist is an error, not a crash.
- An ffmpeg that crashes (SIGSEGV, SIGABRT) is not told to be tried again, and one that
  traps SIGINT or SIGTERM and exits 255 is called stopped. `Ran` and `Decoded` say which
  signal ended a program, so a program's own exit 137 is not called a signal. A stop is
  checked before ffmpeg starts and before a sample error is answered.

Lab: the `test_flstudio_*`, `test_fl_*` and `test_programs` files and
`test_project_writes_review`, among them `clip_offsets`, `song_length`, `check_bounds`,
`render_own_name`, `single_writer`, `live_real_undo`, `review_file`, `untrusted_text`,
`protocol_contract` and `fl_plugins_review`. The tools are registered only in a core the
desktop started and only where FL Studio is found, so `chat` and every benchmark are
unchanged.

Not done. Item I.2 needs a project saved by FL Studio 25.0 to 25.2.2, to tell where event
172's one-byte form starts; none was found. Whether selecting a pattern alone makes an undo step was not measured on
the real FL Studio. A file that already holds clips past `check`'s limit, or a later call
that lengthens a pattern, can still give a song `check` refuses, and says so. A plugin folder under a linked parent folder
still resolves. A download's final move into the prefix is a copy across filesystems. An
odd-shaped record hides the others until the person clears it.

**In the app, the model makes pixel art in the person's Aseprite** (asked by the person on
2026-12-01: "dale herramientas para que pueda tener soporte nativo a aseprite, necesito que
pueda usar todo lo que ofrece el programa con ayuda del modelo, de manera nativa, estas
herramientas se activan si detecta que el software esté instalado"; then, shown both shapes,
files first and "también en vivo en mi ventana"). Read before building, all on 2026-12-01
(cogito-lab research/2026-12-01-aseprite): Aseprite's CLI and scripting docs and its source
(`cli_processor.cpp`, `script/engine.cpp`, `script/security.cpp`); the two most used
integrations, from their source, diivi/aseprite-mcp (123 tools, one `aseprite --batch
--script` a call, rows of characters with a legend, an enlarged image with a grid and
rulers) and with-pebbly/aseprite-ai-artist (18 tools, an extension that dials out over
WebSocket); pixel-mcp's issue 19 (pixels lost where a cel is not at 0,0); Hong et al.'s
PixelBench (arXiv 2611.20628: 83.8 with the rendered image, 79.9 without); ARC grids as
text (arXiv 2511.15717: a cell a token 86.0, packed text 73.5, an image 60.2, both together
best). The numbers are theirs. `aseprite` (`tools/aseprite`) has six actions:

- `write` creates a sprite or changes one. `cels` are whole images as rows of text, one
  symbol a pixel: symbol n is palette entry n, `.` is transparent, as PICO-8's cartridge
  text and aseprite-ai-artist do. `ops` run in order: twelve that draw (pixels, line,
  rect, ellipse, fill, paste, erase, replace, move, flip, outline, copy) and the structure
  (layers, frames, durations, tags, slices, canvas, crop, scale, rotate, colour mode,
  palette, and 39 of the program's commands by name: the ones that change the sprite and
  nothing else). Ragged rows are refused with each row's length, never padded. Coordinates
  are the canvas's whatever a cel's own offset. If one op fails nothing is saved, and the
  error names the op and what to send.
- `read` returns the layers, frames, tags, slices and palette, and the pixels as rows
  with rulers and as one enlarged image: nearest-neighbour, about 384 px a frame, on a
  checkerboard, with a coarse grid. Rows have a space between symbols up to 32 pixels wide
  and are packed beyond; one result spends about 2,200 tokens on them.
- `export` goes through the program's own command line: PNG, GIF, WebP, a sheet and its
  JSON. The CLI exits 0 whatever happened, so a call succeeds only when the picture exists.
  A file the conversation did not write is replaced only when the call says so.
- `script` runs the model's Lua against the program's API, for everything else: every
  other command, tilemaps, selections.
- `open` shows the file in the program's window. `help` gives the vocabulary on demand,
  read from the install: its 64 palettes, the 169 commands of its `gui.xml`, the API's
  classes from its Lua registry.

Every change runs inside `aseprite -b` through one Lua driver (`driver.lua`), so a file is
always one the program wrote. Drawing is done pixel by pixel in the driver, never through
`app.useTool`, which draws with the brush, ink and symmetry the person last used. In batch
mode a script is asked nothing and has `os.execute`, `os.remove` and `io.open`, so the
program runs inside the harness's bubblewrap prefix with one writable folder and no
network, and the tool moves what it wrote into the project, each file recorded in the undo
store first. Each run has a config folder of its own, in that one folder: the person's
own would load their extensions into a run with no window. Where there is no sandbox the
driver takes away what deletes, moves, runs or sends (`os.execute`, `os.remove`,
`os.rename`, `io.popen`, `io.output`, `debug`, `package.loadlib`, `WebSocket`, precompiled
chunks) and holds what saves a file to the call's folder (`io.open`, the API's `saveAs`
and `saveCopyAs`, the commands that write) before a script runs: best effort, not a
boundary. A sprite the session has not read, or that changed since, is not changed:
refused once, as `lmms` does. Aseprite is the person's install; its EULA forbids
distributing copies, so Cogito ships none. The tool is registered only where the program is
found (PATH, a Steam library, the usual folders) and only in a core the desktop started.
Steam's build gets `--noinapp`, so the person is not shown as playing on every call.

The open window: Aseprite's Lua has a WebSocket client and no server, so Cogito's extension
(`bridge.lua`, the same driver with the bridge after it) dials out to the core on
loopback, to one fixed port (`live.py`, RFC 6455 written out, since the core has no
WebSocket library). The port is fixed so the extension reads no file, which Aseprite would
ask the person about; so another program can take it first, or dial the core. Each side
therefore proves it holds the token Cogito wrote into the extension, a SHA-256 over the
token and the other's nonce, before anything is asked or answered; the token is never
sent. A sprite that is open in the window is changed
and read there: the job's steps inside one `app.transaction`, so one Ctrl+Z of the
person's undoes it and a failed step undoes the ones before it. The window then saves
with its own File > Save. A script never runs there: the window is the person's program
with whatever trust they gave it. `aseprite_connect` installs the extension. It is a tool
of its own because the guard asks about a tool: asked on every call, automatic mode
included, and offered only while the extension is missing. Aseprite itself asks the person
to allow the socket the first time, and Cogito does not answer that for them.

Tried on Aseprite 1.3.18.6 (Steam, Linux) that day. A batch job takes 40-70 ms, 37 ms
inside the sandbox, where a script's `os.remove`, `io.open` and `saveCopyAs` outside the
call's folder all fail. `sprite:saveAs` and `app.open` in the window make Aseprite ask the
person about each file, so the extension uses the menu commands instead. A read inside a
transaction marked the sprite as changed, so reads run outside one. A project under `/tmp`
is hidden by the sandbox's own `/tmp` and is bound back read-only. In the real window on a
virtual display (Xvfb): the extension connected in 3.4 s, a change took 0.1 s and was saved,
a failed step left the sprite as it was.

Shown in the real app on the QA rig, which found what the tests had not: on a machine
where Aseprite's window was never opened it makes its config folder at start, the sandbox
refuses that, and it aborts (exit 134); hence the config folder of its own. Then: a sprite
written, animated and exported, each call a row that opens onto its result; a failed op
drawn as failed with nothing saved; the card for `aseprite_connect` and the extension in
the rig's config; and, with the real Aseprite on a virtual display, a change made from
the app drawn and saved in its window.

A review of the first build, by a reader who had not written it, reproduced ten faults
against the real program, all now closed and covered. The `command` op refused a list of
names by exact case, and Aseprite finds `runscript` and `savefilecopyas` whatever the
case: it now runs a list of allowed ones, the driver's own, which is what the window runs
too. Without a sandbox an export wrote wherever a tag named `../../x` or a
`filename_format` led, and the tool then said nothing was written: the sprite's names
are looked at first and that option is a name, never a path. The best-effort hardening
let `..` through its prefix test and left `io.output`, the save methods and `WebSocket`.
A link planted at the tool's scratch name was written through. An export or a script
replaced files the conversation had never seen. Entry 0 of an indexed sprite is its
transparent colour and nothing said so: a new one keeps that entry for it. A grayscale
sprite has no symbols: it is drawn in colour and converted last. After `remove_frame` the
next op drew one frame late. A link left in a script's folder was copied from wherever it
led. A 4096-pixel sprite sent a 4130-pixel image: the canvas stops at 2048 and the image
at 1568.

An audit of this code on 2026-12-02 found faults that are closed one at a time, each with
a lab test that fails before. Before an export or a script the window saves what the
person had not saved, and that work was then marked as read: a script ran on a picture the
model had never seen, and after an export the next change went through with no read. What
the window saves now counts as unread, so the script or the change is refused once, until
the sprite is read. After a drawing op with `"frame": "all"` or a list, the ops that named
no frame drew on its last frame only, where the help says they use the same: they now draw
on every one of those frames, followed as frames are removed, and a frame that is added is
still the one the ops after it draw on. The `command` op passed a model's `ui` on to the
program, where the help says it is always false, and in the window `ui = true` can open a
dialog that holds it: `ui: true` is refused with what to send, `ui: false` is left out,
and the driver keeps it false whatever a job says. When the window saved the person's
unsaved work before an export or a script, nothing kept what the file had been: the tool
now asks the window what it has open, and where that work is unsaved it keeps the file for
undo before the window writes, and names the key in its result. The definition says that
export and script make the window save. A change made in the window lands on what the
person has not saved too, and the copy kept for undo was of the file before that work, so
undoing the model's change took their work out of the file: the window now saves their
work first, and the copy has it. That change still goes on without a new read, unlike a
script: the person sees it land and one Ctrl+Z takes it back. A frame named twice in
`frame` was acted on twice: `[2, 2]` removed frame 2 and the one after it, and a move or a
flip ran twice. The call's check and the driver now take each frame once. The driver
changed what the window runs three times in all, so the extension's version is 4.

More from the same audit, closed the same way. Without a sandbox, a script's `load` took
text only, but `loadfile`, `dofile` and `require` still took a precompiled chunk, and
`require` handed a library the script had written under OUT to the system's loader (seen
in Aseprite 1.3.18.6: "file too short" for thirteen bytes named `lib.so`). All of them
now take Lua as text, and `require` looks for Lua files and nothing else. Before a client
had proved the token, the core read frames of up to 64 MiB from it, gave it a new wait
with every byte, and started a thread for every connection. It now reads frames of 8 KiB
at most, gives the upgrade and the proof one wait of ten seconds together, and hears four
such connections at once. A page in a browser is turned away at the upgrade by the origin
it names. Aseprite's own client names one too, the address it dialled (`Origin:
ws://127.0.0.1:PORT`, seen in 1.3.18.6), and that one is let in. Layer, tag and slice
names went into a result as the file has them, as many as it has: a layer whose name held
a line break wrote lines that read as the tool's own (made in Aseprite and read back, it
wrote `Palette (DB32): ...` and `Undo with ...`), and 3,000 layers wrote 3,001 lines. A
name with a control character is now written quoted and escaped, a long one is cut with
its length, a result lists sixty of each kind and says how many it left out, and `read`
says the names are text from the file.

A review of the bridge's tests found four more. One error from accept(), such as a core
out of file descriptors, ended the listening until the core restarted, and a thread that
would not start did the same and kept its place among the four. The listener now waits
and tries again, from 5 ms up to a second, and a client with no thread gives its place
back and is hung up on. On Linux the socket kept listening after close() while accept()
waited on it, so the next client was still taken and could become the window. close()
now shuts the socket down, and a window proved after close() is let go. A proof in
letters outside ASCII raised a TypeError in the core instead of being refused; the
proofs are now compared as bytes. Fixing those showed one more: a window that went away
looked at the window and then cleared it outside the lock a new window is set under, so
a window set in between was cleared and taken for gone while it stayed on the line. The
look and the clearing now hold that lock.

The rest of the same audit, closed the same way, then reviewed again and fixed again. A
run without the window, a job or an export, got the core's whole environment, so a script
could print a provider's key. It now gets PATH, the display variables, LANG, the LC_ and
XDG_ variables, the temporary folder and the two Windows system variables, with HOME set
to the call's own stage. Without a sandbox the hardened Lua also loses `os.getenv`, and
`io.open`, `io.lines`, `io.input`, `loadfile`, `dofile` and `require` refuse a path that,
read as text part by part, reaches `/proc`, `/dev/fd` or `/dev/std*`. The checks take
what they call as locals before the script runs, so a script that swaps `string.gmatch`
or `type` does not turn one off. That path check is a cheap guard, not a boundary:
Aseprite's Lua cannot follow a link, so a path through another link still gets through,
and without a sandbox a script reads any file the person's account can read. The sandbox
is the boundary. `write` and `script` look at the sprite's time and size again just before they
put their result in place, so a save the person made while the program ran is not
replaced: the call answers `unread_sprite`. When one of a script's or an export's files
cannot be written, the answer lists what was already written, with each file's undo key.
When the window saved the person's unsaved work first, every answer after that save says
so, with the key that puts the file back, and none says that nothing was changed. A
script leaves in the project only files of a kind Aseprite saves, never under `.git`,
`.github`, `.githooks` or `.vscode`; anything else refuses the call and keeps nothing.
Reading pictures and palettes from outside the project stays as the harness's own `read`
allows it: `aseprite` is registered only in the app, which is never confined.

A step on a cel that reached past the canvas, which is how the person leaves art they
move in later, drew on a canvas-sized copy and wrote it back, so what lay outside the
canvas was lost. The working copy now covers the canvas and the cel: drawing, fill,
replace, outline, erase and a cel's rows act on what the canvas shows, move and flip
carry the whole cel, copy takes the whole source cel, and a move or a copy that still
drops pixels says so. Nothing limited what a scale made: a 64x64 sprite scaled by 64
became 4096x4096 and left the window with no answer. The canvas is now held to 2048 a
side, and the sprite to 67,108,864 cel pixels: width x height x frames x layers, plus
what each cel of a layer that is not the background adds past the canvas, since the
canvas and crop ops keep cels whole and a resize scales them. Each cel is also held to
where a file keeps it: left and top -32768 to 32767, width and height at most 65535
(Aseprite 1.3.18.6 puts a cel past that in the wrong place, or keeps it cut). The driver
checks a step before it runs, from what it will make (`SpriteSize` and `CanvasSize` read
as Aseprite reads their params, and the frames and layers NewFrame and DuplicateLayer
copy, a group's layers included), and again after, where a command's own effect is known;
the window runs that check over the whole job before it opens a transaction. A step is
refused only where it takes the sprite further past a limit than it was, and a refusal
over cels outside the canvas says how to drop them (CanvasSize `trimOutside`); the
working copies a job draws on are held to the budget together. A command that acts on
the whole sprite, a whole layer or the selection runs once whatever frames the step
names (Flip and Rotate unless their target is "mask"), any other once per frame, and
NewFrame and RemoveFrame run from the last named frame to the first, so each acts on the
frame it names. `SpriteSize` and `CanvasSize` params are checked in the call, and a
fraction in a job reaches the driver as sent (Aseprite's Lua floors a float). A box given
by its corners has the 2048 limit `w` and `h` have, and a line's points are held to
-2048..4096: a line to x 5,000,000,000 ran until the 120 s timeout. A new indexed
sprite's palette shift, a transparent entry 0 before the colours of a palette given by
name or list, is said in `help palettes NAME`, in `color_mode`'s description, and in the
write that makes such a sprite while its steps change the palette only by adding colours
(commands that only move or crop pixels leave it as it was). A palette given as a list
checks each channel; `duplicate_frame` and `copy_frame` copy the frame they name instead
of adding an empty one; a true-or-false field sent as "false" means false; and NaN or
infinity anywhere in a call, a command's params included, is refused like any bad number
and never written into a job.

The extension's folder is made 0700 and each of its files is written new and renamed
into place, the two that hold the token with mode 0600, so a file is private from the
moment it exists and a link left there is replaced, not followed; what could not be made
private is said in `aseprite_connect`'s result. A bridge for a new token closes the
others first: after the extension was removed and put back, the old token's bridge kept
the port and the window never connected while `aseprite_connect` said all was well. A
window whose hello names an older extension, or none, is sent no job: its driver may not
know a step, and its answers are not the ones this core reads. It is still asked what it
has open, to save, to reload and to open a file, which every version answers the same
way, so export, script and a change still have it save the person's work first; a change
for it is made on the file, which it then reloads, and read, write and help say why and
what puts it right.
Aseprite's WebSocket dials again at once when the line breaks, so two windows took the
core from each other about 36,000 times a minute (two real windows, measured): the
newest current window wins, the one it replaced is told `replaced` and stops dialling
until Aseprite restarts, and help says so while no window is connected. An older window
is never told (it would not know the message) and never hung up on (it would dial
straight back): it stays on the line and never takes a current window's place. `open`
starts Aseprite only when no window is connected, and says what a connected window
answered when it could not open the file.

The window sent a read's pixels as hex inside its JSON report, so eight RGB frames of
1024x1024 made a 67,110,052-byte message, past the core's 64 MiB, and the window was cut
off. The core now asks for the pixels as one binary WebSocket message after the report
(`sendBinary` works in 1.3.18.6); a window that is not asked sends hex as before, so an
older core still reads it. In the window a read carries at most 32 MiB of pixels, half of
one message, and the frames past that are named, to be read with `frame` or `region`; a
read on a file has no such limit (still eight frames a result). A message from the window
past 64 MiB is let go once it would pass the limit (up to 64 MiB of it is held while it
comes in Aseprite's 32 KiB frames), the window stays on the line, and the request it
answers is told: a read, or a change whose report was let go, gets an error, and a change
whose report came gets a note that there is no image of it. A text answer whose id cannot
be read goes to the first request sent to that window that it has not answered.

When a read shows only some frames, two are called the same picture only if they are
next to each other in the sprite. The grid and the rulers of a region that starts off the
step fall on the sprite's own multiples of it. On a large canvas the facts count whole
pixels at once and the board under the art is made once per sheet: eight RGB frames of
1024x1024 take 0.78 s for facts and image instead of 1.98 s, with the same text and PNG.
The help topics are listed once, in `reference.TOPICS`. The driver and the bridge changed
what the window runs, so the extension's version went to 5; a lab test holds the digest of
the extension's script, as `live.bridge_source` writes it, for each version, so the next
change to it cannot go in without a look at it.

The plan's last items, after it reached main. `aseprite` decides where it may write with
the rule `lmms` and `flstudio` already share (`project_writes.outside` and `stamp`, in its
own words): the file and the folder its name is in must both be inside the project and
outside `.cogito`, so a link outside that leads in is refused like any path outside, and
a NUL byte or a link loop gets an answer instead of an error. Without a sandbox a
script's `app.command` gave every command but twenty known to write or open files (in
1.3.18.6, 163 of 183, 124 of them outside the `command` op's list, among them ones that
write the clipboard or open files); it now
gets only the `command` op's commands, whatever the case of the name. Python reads that
list and the symbol table from driver.lua's own text at import, so they cannot drift,
and an import stops when their shape changes. On an indexed background layer the
transparent index shows that entry's colour in the window, and a read or write says so
and names the colour, where the entry has full alpha. A job sent to the window carries a
deadline and, when the core stops waiting, a `cancel`; the window starts neither a job
past its deadline nor one cancelled, and answers that it did not run it, so a change the
core gave up on is not made later. A change with no answer keeps the file as it was for
undo and gives its key, since a job already running can still land. A read the window
answers while the sprite has unsaved changes there does not count as a read of the file,
and the next change made on the file asks for a read first. The window runs new code, so
the extension's version is 6.

Lab: `tests/tools/test_aseprite_tool.py`, `test_aseprite_live.py`, `test_aseprite_paths.py`,
`test_aseprite_steps.py`, `test_aseprite_bridge.py`, `test_aseprite_preview.py`,
`test_aseprite_help.py` and `test_aseprite_project_rule.py`, 351 tests, 91 of them against
the installed program. The
definition is about 1,225 tokens a step at four characters a token (2,130 by the
harness's floor); `aseprite_connect` adds about 90 while it is offered.

The built-in skill `pixel-art` sets the order of work and is hidden where the tool is not
registered. Its figures come from Derek Yu's pixel art tutorial (one-pixel lines,
selective outlining), Slynyrd's Pixelblog (hue-shifted ramps) and diivi's animation guide
(idle 2-6 frames at 150-300 ms, walk 6-8 at 80-120 ms, attack 4-6), read 2026-12-01. That
a shadow is cooler and a highlight warmer, and the canvas sizes it names, are common
practice with no source read: hypotheses.

Not built: drawing text (the API has none), tilemap painting as ops (reachable through
`script`), tweening, LibreSprite (a different, JavaScript API), Windows and macOS runs.
Owed: whether a model draws sprites a person keeps, how often rows are refused as ragged,
what the image adds over the rows for Qwen3.8-Flash, and whether the person allows the
socket when Aseprite asks. `chat` and every benchmark register neither tool, so their
requests do not change.

**In the app, a project has sessions, and Diseño has eight themes and a choice of font**
(asked by the person on 2026-12-02: "Modifica Cogito para que sea por sesiones de un proyecto
en vez de una sola instancia por proyecto ... agrega más tipos de temas orientados al
frutiger aero y que puedas cambiar la fuente, primero analízalo bien con claude design").
The analysis and the design are a Claude Design canvas (sources and the code map in cogito-lab
research/2026-12-02-project-sessions); shown it, the person chose a sidebar of sessions,
several working at once, all six new themes, and bundled plus installed fonts. This replaces
principle 1 of the v2 design handoff, "Un proyecto = una carpeta + un hilo continuo. Sin
sesiones." Read before building, all on 2026-12-02: Claude Code's desktop app (a sidebar of
sessions per project, archive, a notification when a session not in view finishes), Codex's
app (threads grouped by project, archive), Zed's threads sidebar (a header per project,
archive, restore) and VS Code's agent sessions view; none generates titles with a model in
its docs. Frutiger Aero (Aesthetics Wiki, CARI) has no published palette: every colour here
is ours, and measured.

- The core already kept each conversation apart (a root and its folds). `GET
  /projects/conversations` lists a project's from its journals, with a title taken from the
  person's first message (or theirs, renamed) and whether it is open or working; `POST
  /sessions {"conversation": "<root>" | "new"}` opens one; `GET /sessions` names the open
  ones; `PUT /projects/conversations/{root}` saves a title or the archived mark in
  `<project>/.cogito/conversations.json`. Archive only, never delete. History, rewind, redo
  and recall stay inside the window session's conversation; a question or approval belongs
  to the session that asked it; one Estella process per project graph, shared by its
  sessions and released with the last. Without `conversation`, `POST /sessions` behaves as
  before except that it never continues an archived conversation, a mark only the app
  writes.
- The window lists the sessions with what each is doing (working, waiting for an answer,
  finished unseen, failed), keeps each one's thread, draft and settings when another is
  shown, replays what a hidden one received when it is shown again, names the session in
  its notifications, and reopens every open session after a core restart. At most 8 stay
  open (a choice; the idle one shown longest ago closes). Under 900 px of width the sidebar
  no longer fits beside the composer: it starts closed there and opens over the thread. «Reiniciar contexto» became
  «Nueva sesión».
- One core serves every project (asked on 2026-12-02: "Solve the remaining ones"): a switch
  no longer restarts it and goes ahead while sessions work. The project left keeps its
  sessions that work, wait or ended unseen, listed under «Otros proyectos» and named
  «<proyecto> · <título>» in notifications, whose click opens that project on that session;
  the tray counts them all. Its idle ones close and its shares stop, on the local network
  and over the internet (`DELETE /shares?project_root=`). A switch waits only for a project
  still opening or a core being brought back; a core restart reopens every project's
  sessions. A project's `.mcp.json` servers run in a pool of its own, stopped with its last
  session, so two projects may name different programs alike. Skills, the web state,
  Estella's pools, pages, terminals and the automatic mode were already per session or per
  project root. A session the core finishes opening after a switch timed out is closed by
  main, which used to restart the core. History holds only answered questions, so main
  keeps the ones each open session still waits on (`sessions:asks`) and the window draws
  them again when it draws that session from history. Until a switch is over, the
  window's calls stay on the session it still shows; a core restart tells the window
  nothing before the new ids; a refused switch says whether a project is opening or the
  core restarting; a session whose build fails lets go of its project's pools. Lab:
  `tests/desktop/test_ipc_one_core.mjs`, `test_sessions_elsewhere.mjs`,
  `test_session_asks.mjs`, `test_project_busy_note.mjs`,
  `tests/server/test_project_shares_route.py`, `test_one_core_skills.py`,
  `tests/tools/test_mcp_project_pool.py` and `tests/cli/test_project_pools_on_failure.py`.
- Browser tabs are the session's: the model's `browser` in that session, the person's «+»
  while it is shown, or a popup of its tab opens one. The strip shows the shown session's;
  showing another hides them and closes none. Another session's model, and the window
  while that session is not shown, get the error an unknown tab gets. Closing or archiving
  a session closes its tabs; a core restart moves them to the session's new id, and closes
  them when the restart is given up. A session holds at most 30 tabs (the window's limit
  before sessions), all sessions together 60. Partition, downloads, schemes, permissions
  and the CDP method set stay per project. Lab: `tests/desktop/test_browser_main.mjs`,
  `test_browser_tabs.mjs` and `e2e/test_browser_host.mjs`.
- On Cogito Motoris, which answers one request at a time, two sessions working at once end
  when they would one after the other (70.7 s against 70.5 s, medians of four runs each),
  and each request waits about twice as long for its first token (8.3 s against 4.0 s):
  with fast read-only tools Cogito's side between requests is 13-47 ms, little to overlap;
  long tools (shell, tests, browser) leave the model to the other session (not measured).
  Motoris parks a waiting conversation and restores it in tens of milliseconds; with room in
  its conversation cache a follow-up found 99.8% of its prompt held. That cache is sized
  from the RAM free at start (1-6 GB in the person's log, 814 skipped parks in 7,335
  requests); without room the session reads its prompt again (9,671 tokens, 6.6 s, in one
  run). cogito-lab measurements/2026-12-02-sessions-on-motoris.md.
- A review of the whole branch (2026-12-03, each finding checked by a second reviewer) found
  15 defects, each fixed with a lab test that failed first. A session that finished opening
  after the window left its project was selected there; a project shown again on a session
  still open was not recorded as recent, so the next launch opened another one; one folder
  reached through a link and through its real path counted as two projects; the history
  shimmer stayed over a session swapped back to. A build that failed after claiming a
  conversation kept it, its journal's lock and the store; a close stopped at its first
  failing step; `DELETE /sessions/{id}` closed on the event loop, holding every other
  session's stream for seconds. Main now sweeps a session left by a timed-out open or a
  refused close, keeps each session's marks over a retried restart, starts no second core
  while the supervisor restarts one, withdraws a closed session's question notifications,
  keeps the tray's detail per session, cancels every session's resume before quitting, and
  hands each conversation's open its own result. Lab: `test_ipc_one_core.mjs`,
  `test_status_sessions.mjs`, `test_session_swap.mjs`, `tests/server/test_recent_projects_route.py`,
  `test_delete_session_off_loop.py` and `tests/cli/test_session_release_on_failure.py`.
- Themes: Platino and Grafito are today's light and dark; Cielo, Aqua, Pradera, Cristal,
  Aurora and Laguna override the tokens under `data-theme` on the app's own document only
  (gallery pages and browser tabs never get it), with glass and a drawn scenery that
  `prefers-reduced-transparency` and the «Efectos de cristal» switch turn off. Every text
  pair of every theme measures 4.5:1 or more on its worst ground, glass composited over each
  stop of the scenery. Fonts: Nunito Sans, Hind, Varela Round, Atkinson Hyperlegible Next,
  Figtree and Inter (OFL, Fontsource 5.3.0, SHA-256 in `fonts.css`) beside Open Sans and IBM
  Plex Mono, and on Linux every family `fc-list` reports; the size is the window's zoom.

Lab: `tests/server/test_project_conversations_route.py`, `test_open_conversation_by_id.py`,
`test_history_scoped.py`, `test_approvals_per_session.py`, `test_conversation_title.py`,
`tests/graph/test_project_conversations.py`, `test_estella_shared_pool.py`,
`test_recall_scoped.py`, `tests/desktop/test_ipc_sessions.mjs`, `test_core_sessions.mjs`,
`test_status_sessions.mjs`, `test_sessions_model.mjs`, `test_sessions_view.mjs`,
`test_session_swap.mjs`, `test_themes.mjs` and `test_appearance.mjs`. Shown in the real app
on the QA rig: two sessions working at once, one shown and one hidden mid-reply and back
with nothing lost or doubled, a hidden one finishing as «Terminó» with a notification naming
it, rename, archive and restore, a window reload and a killed core each bringing every
session back, and Aqua, Aurora and Pradera chosen from Diseño. With one core: a switch
while a session works (0.5-3 s; the first open of a project 4-10 s; the core never
restarted), that session's row under «Otros proyectos» going from working to «Terminó»
with a notification «alfa · …» whose click opens it, a browser permission and a shell
approval drawn again after a switch and answered, two sessions each with its own tab and
one refused the other's («there is no tab b1»), an idle session's tab closed with it at a
switch, and a killed core keeping the tab of another project's session. `chat` and every benchmark
are unchanged. Open, not decided here: whether Cogito should start Motoris with a fixed
`--conversation-cache-mib`.

**In the app, the model edits video in OpenShot** (asked by the person on 2026-11-30:
"editar cualquier tipo de video con las indicaciones que le dé", on an editor they can
also open; and on 2026-12-02: "añade soporte para alguna herramienta de edición de video
que podamos usar". Shown three choices with an example of each, they chose OpenShot 4.1.1
and its AppImage downloaded to `~/Applications`). Read before building, all on 2026-12-02
unless dated (cogito-lab research/2026-11-30-video-editor, README.md and BUILT.md):

- OpenShot 4.1 (2026-10-31) has a command line made for scripts and agents: the
  editor's executable followed by `--cli` (its guide, doc/agent_cli.rst at v4.1.1, and
  src/cli.py and src/classes/agent/ in its repository). A session keeps one project
  open; a batch of edits is checked on a copy first and applied as one undo step; frames
  come back as PNGs; an open editor window is a session too, with the same project and
  undo history. Its release notes name Claude Code and Codex as users.
- Kdenlive and Shotcut have no scripting: a tool would write their MLT XML by hand, and
  Kdenlive marks a generated project modified or refuses it (bug 495897, open since
  2024-11-06; read 2026-11-30). Blender's sequencer takes Python, but a person cutting
  video would not choose it. DaVinci Resolve's free version cannot be scripted from
  outside (the Arch wiki's page; read 2026-11-30).

`video` (`tools/video`) wraps that command line and writes no project format of its
own. The project file (.osp) is the state:

- A call starts `session serve` on the project with no display at all and a session
  folder of its own in Cogito's cache, sends its commands, saves and stops it. Nothing
  stays running between calls and nothing can go stale. Starting one takes 1.2 s; a
  command 0.16 s. OpenShot keeps its settings, recent projects and logs in
  `~/.openshot_qt`, so what the tool runs gets a home of its own in Cogito's cache, and
  the person's own OpenShot is left as it was; their fonts are still found. The session
  folder names the process it is for: when that process has ended (Cogito was killed
  mid-call), the next call ends the host it left and removes the folder.
- `edit` takes `steps`: OpenShot's own edits written flat, `{"method": "clip.add", "as":
  "c", "file_id": "$v", "track": 1, "position": 0}`. `steps.py` turns each into
  OpenShot's `{"method", "params", "as"}` and does four things a model gets wrong:
  `"$v"` where an id goes becomes OpenShot's reference to the earlier step's result,
  `track` 1, 2, 3 from the bottom becomes the layer number, a path is read from the
  project folder, and `clip.set` may give its properties beside `id`. What OpenShot
  refuses comes back with its own message and the step's number, and nothing is applied.
- `cut` is the one step that is not OpenShot's. It takes stretches out of the timeline
  and closes the gaps, from the timeline as it is: clips are split at each stretch's
  ends, what is inside is removed, and every clip after a stretch is moved earlier once,
  by all that was cut before it. Ten silences are forty commands whose ids and positions
  depend on each other; that arithmetic is the harness's, never asked of the model (1b).
  `keep` keeps only the stretches named; `clip` gives the stretches in that clip's source
  seconds; `margin` leaves a little at both ends. A cut is the only step of its call. One
  that needs more than OpenShot's 256 commands a batch (one stretch with hundreds of clips
  after it) has its splits and removals in one batch and the moves that close the gaps in
  further ones, each naming the pieces by what the first made. OpenShot saves only a few
  actions of history in the file, so the file as it was before such a cut is kept in
  Cogito's cache and `undo` puts it back whole (in the window the cut was made in, its
  parts are undone one by one in that one undo). In a window opened after the cut, once
  the person has changed something in the window since, or once someone else has saved
  the file, nothing OpenShot answers tells whether the project's last changes are still
  the cut's parts (its revision moves on every change and save, and the timeline does
  not show an effect or a fade), so each undo takes back one step and says the cut went
  in that many parts, why that count no longer holds, and that the step may be one of
  them, a change of the person's or an earlier change. It says so for every step until
  the next edit or until nothing is left to undo, since changes of the person's on top of
  the parts can make taking the cut back need more steps than it had parts. The
  edit's result says one undo
  takes back all the parts; only where no copy could be kept and there is no window does
  it say one at a time, and then each undo says how many of the parts it has taken back.
  A cut that fails or is not saved leaves no copy. A copy goes when its conversation
  ends (its session is closed, or a reset, `POST /sessions/{id}/reset`, begins another on
  it, which also forgets what the ended one read, so the next reads a project first); it names the process that kept it, and a sweep removes it only once that process
  has ended (by age, 12 hours, where the process cannot be named), so a conversation
  open overnight can still undo. What a conversation knows of its last edit is its own
  and is not shared: a conversation that did not make the last edit (another one, or one
  resumed after the app restarts or the project is opened again), or whose last edit is
  no longer the file's last change (the file changed, it has undone since, or the person's
  window has moved past it, even with changes not saved yet), undoes one step and says it may be an earlier edit, its own or another
  conversation's, whole or one part of one made in several parts, or a change of the
  person's, never "the last change". When the copy is gone, or the window the cut was made in
  has closed, undo with no window takes the parts back from the file's history, and says
  how many it took when OpenShot no longer keeps them all (4.1.1 gave back two of a three-part cut's
  parts); it never says it undid the whole change when it did not. An undo stopped by
  «Detener» or not answered between its steps saves what it took back and keeps the count
  of parts for the next undo; with no window it says that whether the file still holds the
  rest is not known, and an undo of one part at a time with no window asks OpenShot
  whether anything is left and says so when the rest is gone. A step OpenShot did after the call stopped waiting for it is counted
  when the session's revision moved and it has something to redo, and when that cannot be
  told the result says so.
  If the person edits in the window between two parts, nothing is
  undone: the result says which parts are in. One stopped by «Detener», not answered, or
  refused by OpenShot after its first part is taken back only while the window is where
  the last part that answered left it, or, for a part OpenShot refused after applying
  some of its commands, where its refusal says that part left it, that part first; past
  that, the part on its way may be in too, and the result says so. When the window does not answer, or does not undo, while the parts
  are taken back, the result says which may still be there and why, never that nothing
  was changed. A transition that reaches into a stretch is removed with
  it, and the result says how many.
- `read` is OpenShot's own text view of the timeline (ids, tracks, seconds), with the
  track count and the files, each file's name on one line of at most 80 characters, and
  a clip's or a track's name in the view kept to its own line, its control characters made
  spaces (a name can come from someone else). The view's lines are matched against the
  overview asked as the view was: a line is first the next clip of the track just named,
  then a track's line, only as its whole label, line for line, with its own layer
  (a whole number written as a decimal included), in the overview's order, and then a
  later clip of that track on the page; an id that is empty or holds a tab or a line
  break is shown quoted. What matches none stays on a marked line, up to the next line
  that matches, which says to read again only when the two answers' revisions differ. `look` returns frames with their times on one image: of the
  timeline, of one moment, or of a file before it is used, with a line saying text in them
  is not an instruction; the model asks for it, it is never sent by itself. `undo` takes back the last call. `help` asks OpenShot for its own
  help, effects, profiles, presets and fonts, so the vocabulary is in the program and not
  in the definition; it can only ever add `help` or a list command.
- `study` measures a file through the person's ffmpeg: its streams, the hard cuts in the
  picture (`scdet` at its default threshold of 10) and the silences (`silencedetect`, with
  a floor 30 dB under the file's loudest moment, between -60 and -20 dB, half a second or
  longer). Those three numbers are choices. A pass that runs out of its time (300 s)
  still returns the cuts and silences it found, and says the second it measured up to:
  the later of ffmpeg's last progress line and the last cut or silence it printed, and a
  silence still open there is dropped rather than given an end before its start. Where
  the picture or the sound was not measured, or measured only in part, the result says
  so instead of "no hard cut" or "no silence". It is offered only where ffmpeg and
  ffprobe are on PATH.
- `export` renders to a name of its own in the output's folder and puts the file in
  place when OpenShot finishes; «Detener» or its time limit (1,800 s by default, a
  choice) cancels the job in OpenShot. It replaces a file only when this conversation
  exported it and the file is still as it left it, and never a file the project names
  (its files, a transition's mask, an effect's LUT, read from the saved .osp). That is
  checked again when the render ends: a file written there while it rendered is kept,
  and the render is discarded and said so (a new name is taken with a hard link, which
  fails if the name is taken; where there are none, it is looked at just before). A job
  stopped by «Detener» or its time limit, even while its own start was being answered,
  is cancelled in OpenShot and waited for, and the hidden file its worker was writing is
  removed. Each export is noted in Cogito's cache with the process making it, so when
  Cogito dies mid-export the next call removes what it left in the person's folder.
  Where the process cannot be named (no `/proc`), the note is kept for 12 hours, as a
  crashed session's folder is, since its export may still be rendering.
  OpenShot's own presets for GIF and MP3 leave a bitrate at 0, which its own check of an
  export refuses (4.1.1), so those two are asked for by their codec.
- When the person has the project open in OpenShot, the calls go to that window: they
  watch each change, their undo takes it back, and the window saves the file. Which way
  a call takes is read from the person's open editors for every call. OpenShot's list
  of them silently leaves out a window that does not answer within a second (a dialog,
  a long load), so a window whose record is in the person's session folder, with its
  process still running, but missing from the list counts as no answer, as does a list
  that times out. It is asked once more, and then the call does nothing and says to
  call again, never taking it for "no window"; a list stopped by «Detener» stops the
  call. Where a process's start time cannot be read (no `/proc`), whether it is the
  window that wrote the record cannot be told, so a record counts only for 12 hours
  after it was written, as the cache's leftovers are kept. `open` starts the
  editor; while one it started is still running and has not answered (for up to five
  minutes, a choice), a second `open` waits for it instead of starting another, since
  two windows on one project would save over each other, and every other call on that
  project is refused and says the editor is still opening: OpenShot writes the window's
  record before it loads the project, and a change made to the file meanwhile could be
  lost when that window saves. The tool never stops or discards anything in the person's window. When the
  window cannot save a change, every batch of it is taken back there, and an undo that
  cannot be saved is redone as many times as it undid; a change the person made in
  between, even just before the save, is not undone, and the result says what stayed in
  the window or which steps OpenShot did not redo.
- An edit or an undo to a project the model has not seen as it is (its file changed, or
  its window's revision moved) is refused once, with the timeline as it is now: the last
  change may be the person's, even one the timeline's text does not show (an effect, a
  fade). Two OpenShot windows on one project are refused: each would save over the
  other. A read that could not read the timeline is an error and does not count as
  seen, and a read, like the timeline an edit or an undo reads back, counts the window's
  revision from before its text was read, so a change the person makes during it is
  shown first too. OpenShot's `history undo` takes no expected revision, so an undo in
  the window checks the revision right before each step it sends, and an undo in parts
  stops at a change of the person's, or where the window does not say where it is, and
  says which of the two. A window that
  only opened the
  file reads the same as what the model was last shown, and is not a change: OpenShot
  marks a project changed as soon as it loads it, so that mark cannot be used.
  With no window, an edit or an undo whose file someone else saved after the call
  loaded it is not saved over theirs: it is refused the same way, with the project as it
  is now (or, when it cannot be read then, the call stopped, with the same refusal and
  a word to read it). The file is checked just before the save, so the race is narrower, not gone.
- At 29.97 and 23.976 frames a second OpenShot loads a clip that used its whole file
  as ending past it (an 8 s file, 8.008 s), and then refuses every change to that clip.
  Before a batch changes such a clip the tool sets its end back to the file's length,
  which `file list` gives, when the excess is under a frame and a half; the model's step
  numbers are kept, so a refusal still names the model's step. A clip whose speed was
  changed keeps its timeline length where a plain clip keeps its out-point, so a slowed
  clip "ends" seconds past its file and OpenShot refuses to move, fade, cut or set
  anything on it; a trim would cut those seconds off, so such a step is refused before
  anything is sent, saying why. A speed reset still works and is let through, and a
  reversed clip, whose length is its file's, is trimmed like a plain one.
- A setting that names a file (a LUT's `lut_path`) is read from the project folder and
  must be a file that is there: OpenShot reads it from wherever it was started, and a
  project that names a missing one can no longer be opened.
- What was applied is saved even after «Detener», and when a save's answer is lost the
  file itself says whether it was written, so a result never says "nothing was changed"
  of a file that changed.
- It writes inside the project folder only, never under `.cogito`, and does not even
  read a project outside it: loading one makes OpenShot write its `_assets` folder beside
  it, and an `_assets` folder that is a link is refused for the same reason. Its paths
  answer to the rules `write` answers to in the app: a hard link to a file of `.cogito`
  (the refusal says to copy the project to a new name), what the guard protects (the
  system, `~/.ssh` and the like), and what the person's terminal loads at start or a file
  named like `sudo` are refused. No approval is asked:
  like `lmms` it changes files of the project, and `open` starts a program of the
  person's. OpenShot is not confined to the project folder (bubblewrap): no code of the model's
  runs in it, only the fixed edits above.
- A call about a file it only reads names that file on its row. The tool also keeps a
  small sheet of the timeline's frames after each change (`metadata["preview"]`), which
  the row shows through the `image` row detail the Blender change added.
- The built-in skill `edit-video` carries the workflow: study and look at the footage,
  build the project in one edit, change one thing per call, look at milestones, export
  and ask. It loads by itself on 16 of 16 requests for video editing and on none of 12
  other requests, over the skills on the author's machine.

A review that ran the tool against the real OpenShot with scripts written to break it
found, and the lab now covers: `cut` and every change failing on a 29.97 or 23.976
project for a clip that used its whole file (above); `undo` taking back the person's
change without showing it first; "nothing was changed" said of a file «Detener» had
stopped after it was saved; `read`, `look` and `export` of a project outside the folder,
or under `.cogito`, making OpenShot write beside it; numbers that are not finite (a
`track` of 1e999, a `count` of "inf", a range of "nan") raising instead of being refused;
GIF and MP3 exports always failing on OpenShot's presets; a part export starting a frame
early (4.1 s times 30 is 122.99999999999999); empty folders left by a path too long to
make; an export `end` past the timeline refused in frames the model never sent. A session
host's AppImage runtime ends before the program it started: stopping one now waits for
its whole process group.

A second review, five reviewers each with its own lens and each finding re-run by an
independent skeptic, confirmed 33 more and refuted one; all are fixed and in the lab:
the slowed-clip trim above, cuts past 256 commands, `margin` with `keep` (refused),
`ripple` read strictly, OpenShot's batch numbering and command-line hints passed on to
the model (now said as the step and the tool's own actions), a LUT path that broke the
project, an export over a mask, an `_assets` link, the person's `~/.openshot_qt`
written, control characters in a path, a `help` that raised on one effect, the sweep
signalling a reused pid (it now checks the host's own session folder and process
group), reads that failed counting as seen, exports stopped mid-answer leaving hidden
files, «Detener» taking up to 18 s more (now about 2), an undo of the person's change
the text did not show, two windows, the last frame of a `look`, a closed window told as
refused steps, an undo message that said two things, export lengths rounded to whole
seconds (now frames and hundredths), `read` with `end` giving the window as the length,
source seconds of a retimed clip (now marked), the effect operations' help, the broken
GIF and MP3 presets named directly, an export refusal that blamed the wrong cause, and
`study` sending the model to look at a sound file.

A third round re-ran those 33 against the fixed code (34 of 37 checks held; the three
that did not are below) and attacked the new code, confirming 20 more, all fixed: a
multi-part cut that `undo` could take back only in part (OpenShot keeps 15 actions of
history in the file); a person's edit between two parts undone blindly; a speed reset
blocked, and a reversed clip refused, by the slowed-clip rule; half frames rounded to
even; an effect OpenShot lists but cannot describe answered with its traceback; the
partials and the hidden scratch of an export whose caller died left in the person's
folder; «Detener» against a frozen host (an extra 10 s on every command's margin, now
at most the command's own wait); a failed `file list` read as a success; a read window
past the end; OpenShot's remaining command-line hints; a path too long to look at
raising; a partial whose name holds `[` read as a pattern; and an owner file that did
not parse keeping its folder forever.

Its version is asked once per install (`--version`, which opens no window) and kept by
the program's path, time and size: an OpenShot before 4.1 would open its editor when
given `--cli`, so it is never run that way and its tool is not registered. Only an
answer with a version is kept: a `--version` that timed out, failed or printed none is
asked again at the next look, and after a second failure in a row it is left alone for
five minutes (a choice), its cause kept beside it.

Tried against the 4.1.1 AppImage on this machine on 2026-12-02 (SHA-256 equal to the
release's own and to GitHub's digest):

- An `edit` call takes 3.8 to 5.0 s, `read` 2.1 s, `look` 2.0 to 2.8 s, and an export of
  6.5 s of 640x360 video 5 s; with the project open in a window, 2.4 s, 1.0 s and 0.7 s.
- Eighteen steps of fifteen kinds the guide names were applied in one call, and each of
  the 41 edits the tool offers has its own help in the installed OpenShot.
- Two stretches cut from a three-clip, two-track timeline left the pieces where the
  arithmetic says, and the exported file was 6.5 s long by ffprobe.
- On a clip built to hold two hard cuts and one silence, `study` found all three to the
  frame, and `cut` with that clip's id and a margin took the silence out.
- In a real editor window on a display of the test's own: `open` started it, the next
  edit appeared in it, a change made in the window was shown before the next edit, and
  the file held what the window held.
- On a display that is Wayland only (the QA rig's), the AppImage's editor does not
  start; `open` says so with OpenShot's own output and the calls go on with the file.
  With an X display it starts. Not tried on the person's own screen.
- Every kind of output the tool offers (mp4, m4v, mkv, mov, webm, avi, gif, mp3, wav)
  was written and measured by ffprobe; a part from 4.1 to 6 s had 57 frames.
- Shown in the real app on the QA rig: the skill loaded by itself, a clip studied,
  looked at, built into a project, its silence cut and the result exported, each as its
  row with the frames (with the Blender change's `image` row detail beside it in that
  tree); a refused step's row and its fix; and, with the project open in
  an OpenShot window, an edit made from the app appearing in that window.

Its definition is about 945 tokens a step (four characters a token; 900 without
`study`), and the steps' guide, 610 tokens, is returned by `help` when asked. Paid only
where OpenShot 4.1 is found and only in a core the desktop started: `chat` and every
benchmark are unchanged. Lab: `tests/tools/test_video_steps.py` (the steps and `cut`,
with a player that applies OpenShot's split, remove and set), `test_video_tool.py` (a
fake OpenShot), `test_video_lost_update.py` (another writer saving while a call runs),
`test_video_export_race.py` (a file written where an export is going while it renders),
`test_video_live_save_failure.py` (a window that cannot save a change in several parts),
`test_video_sweep_identity.py` (an export whose process cannot be named, swept by another
conversation),
`test_video_undo_parts.py` (an undo of an edit in several parts after its window closed,
or was opened again, or its copy went, or the person changed the window, an undo by
another tool on the project or after a restart, an undo stopped between its steps (also
when the file's history kept only some parts), the
person's unsaved change in the window of a one-step edit, and its copies let go when the conversation ends or its
context is reset), `test_video_view_lines.py` (the text view's lines against the
overview: a page of a longer timeline, a part read past the first page, labels and
transitions shaped as lines, quoted ids, a view and an overview that disagree), `test_video_take_back.py` (what an edit or an undo says when its
parts cannot all be taken back, and the read-backs counted as seen from before),
`test_video_window_records.py` (a window record whose process's start time cannot be
read, and the calls made while an editor `open` started is still loading),
`test_video_study_partial.py` (a `study` pass cut short by its time limit),
`test_video_real.py` and `test_video_live.py` (the real one, and a real window, where
installed), `tests/desktop/test_video_row.mjs`.

Not run: Windows, macOS, the Flatpak, the Snap, a package, a project with hundreds of
clips, 4K footage, a long export. Not built: transitions by mask (OpenShot's own masks
are inside the AppImage, at a path that changes each run; a crossfade is two tracks and
a fade), anything that reads speech, and a session kept between calls. Owed: no model
has used the tool, only scripted calls. The measurement is whether Qwen3.8-Flash on
Motoris makes the cut that was asked for, in how many calls, and how often `study`'s
floor finds the silences of a real recording.

**In the app, the model builds 3D models in Blender** (asked by the person on 2026-12-01:
"añade el soporte para blender, quiero que puedas usar todas las herramientas para manejar
blender de manera nativa, pueda crear modelos 3d, como meshy tripo fast3d etc ... en caso de
que detecte blender en el sistema"; then, shown two choices with an example of each, "Código
+ generador local" and "Archivo .blend sin ventana"). Read before building, all on
2026-12-01 (cogito-lab research/2026-12-01-blender; the numbers below were checked again
against each paper's text, `notes/verification.md`):

- Blender makes no mesh from text. Meshy and Tripo run 3D diffusion models, and every
  hosted API needs an account or a key (their docs and pricing pages).
- The integrations that exist keep one tool that runs Python, plus inspection, a picture
  and docs of the installed version: `mcp-for-blender` (formerly ahujasid's `blender-mcp`,
  its source: `execute_blender_code`, `get_scene_info`, `look`), and Blender Lab's own
  server, whose `_for_cli` tools run Blender in background mode on a file (secondary
  sources; its own site refused the fetch).
- A general model's Blender Python runs first time in 0.69-0.70 of cases and in 0.97 after
  up to two retries with the traceback; about 90% of the failures are Blender 5.0 API
  mismatches (3DCodeBench, arXiv 2606.01057, their numbers). Retrieval over Blender's
  documentation cut errors per generation from 3.29 to 2.43 (LL3M, arXiv 2508.08228,
  theirs).
- A helper layer with bounding-box queries and placement helpers took 4.25 refinement
  rounds against 6.08 for raw Blender scripting, with the same success (aDSL, arXiv
  2608.17975, theirs).
- Pictures do not help every model: a model's own camera moved results by +16.4% for one
  model and -16.5% for another (3DHarnessBench, arXiv 2609.06535, theirs), and render
  critique lowered four of five backbones a little in 3DCodeBench.
- Code does well on architecture (72%), furniture (64%) and mechanical parts (56%) and
  badly on characters (19%): overall win rates by category against every system compared
  (Nova3D, arXiv 2607.22738, the authors' own comparison).

`blender` (`tools/blender`) is one tool. Each call is one `blender --background
--factory-startup --disable-autoexec` with a driver that ships in the package
(`inblender/`), and the `.blend` in the project is the state:

- `run` loads the file, or starts an empty scene, runs the model's Python with `bpy` and
  `kit` and saves. A script that fails leaves the `.blend` as it was; files it wrote
  elsewhere in the project stay, and the result says so. The driver saves a copy only
  when the script ended, and the core then swaps it in and keeps the file as it was as
  `NAME.blend1`. That file is a copy taken into Cogito's cache before the call (a reflink
  where the file system has them), never a hard link, which a write in place would change
  too. A file changed since the session read it is refused once, as with `lmms`.
- An error is answered from the running Blender, not from a list: the closest real
  attributes of that object, the real keys of that collection, the real keywords of that
  operator. Eight removed names and eight moved operators add what replaced them; the lab
  checks every row against the installed version.
- After a run the driver measures: each part's evaluated size and centre, and which parts
  touch nothing, with the nearest part, the gap and the move that closes it. Two parts
  touch when they come within 0.002 times the smaller one's diagonal (a choice: 1 mm
  between a 0.5 m seat and its legs). Parts that stand on z = 0 do not float. A part of
  more than 300,000 faces is checked by its box only, and the result says so. The harness checks and the model is told (1b). That this
  helps a model build its own object is our hypothesis: no paper read measures it.
- `kit` is 39 helpers in metres and degrees (primitives by real size, `lathe`, `extrude`,
  `tube`, `bounds`, `place`, `align`, `bevel`, `boolean`, `mirror`, `material`, lights, a
  camera). A helper that creates a name replaces an object already called that, so a
  corrected script can be sent again.
- `look` returns fixed views (three-quarter, front, right, top) on one labelled image
  with the axes drawn; the model asks for it, it is never sent by itself. `read` is the
  scene as text, `docs` the installed Blender's own types and operators (written down by
  it once per install and kept) and the `kit` reference, `render` the scene's own render,
  `import` and `export` models, `open` the person's Blender on the file.
- On Linux, where bubblewrap works and Blender is not a Flatpak, the process runs in
  bubblewrap. A call that changes the project writes the project (its `.cogito` stays
  read-only), the call's own job folder and Cogito's shader cache (`<cache>/blender/gpu`,
  kept across calls so shaders are compiled once); a call that only reads writes those two
  only. It has no network, and the desktop's sockets (`/run/user/UID`) and the session and
  system buses are hidden, so a script cannot ask systemd to run a command outside it.
  Where Cogito's cache is inside the project (the home folder opened as one), the driver,
  the windows' job folders, the kept files and the written-down API are bound read-only.
  A Flatpak Blender, or a machine where bubblewrap cannot start, runs the call without the
  sandbox, and the result says so once a session.
- Before a script runs, a check of its calls refuses plain file deletions and program
  starts (`os.remove`, `shutil.rmtree`, `subprocess`, `bpy.ops.wm.path_open`, a star
  import of those modules), as the guard reads inline code. It catches mistakes and is
  not a boundary: a script can always hide a call from a reading of its text. In live
  mode and in a call without the sandbox it is the only check.
- The window's row shows the picture of what was built (a row detail of kind `image`,
  served by the artifacts route as a PNG `data:` address).
- The built-in skill `model-3d` carries the workflow: name the parts with real sizes,
  block out, read the measurements, look at milestones, shape, materials, render, export.
  Over the 49 skills on the author's machine on 2026-12-05 it loads by itself on 10 of 12
  requests for a 3D model and on none of 16 other requests (cogito-lab
  research/2026-12-01-blender/skill_loading.py). Four of those sixteen are coding requests
  that name 3D ("a 3D scene with three.js", "a 3D chart with plotly", "3D vectors in
  numpy", "a WebGL 3D viewer for STL files"): all four loaded the skill once `terms` kept
  `3d`, at 11 of 12 and 4 of 16. So a short word with a digit no longer decides a match
  alone (`SkillTool.matching`): when it does, the skill must also cover more than a third
  of the message's words. The two it misses are "a 3D scene with a table and two chairs",
  which reads like the three.js request, and a bookshelf named only as a `.blend`. Its
  Spanish description later lost «para un juego»: beside `pixel-art`, which has it too,
  the shared word kept «exporta el spritesheet del héroe para mi juego» from loading
  either skill (2026-12-05).

The person then asked for a second way to work, beside the file ("integra adicionalmente
también el modo en vivo, quiero que el modelo pueda tanto ver como editar los archivos o
por medio de la app, quiero esas 2 opciones"). `open` now starts the person's Blender with
a bridge in it (`inblender/live.py`), and while that window holds the file and answers,
`run`, `read` and `import` go to it. Which of the two ways a call takes is read from the
window's heartbeat for every call; the model is not asked to choose. Read before building:
`mcp-for-blender` and Blender Lab's server both run the model's code from a timer on
Blender's main thread, and the first one's reports name what goes wrong there (#429, an
exception ended its thread and `bpy.context.object` was missing with no context override;
#430, a long script holds the window with no way to stop it; its README tells the person
to save first). Each has an answer here:

- A job runs under the window, its screen and its 3D viewport, so operators work as when
  the person clicks.
- A script is one undo step. One that fails is taken back by Blender's own undo; one that
  ends is saved by the window, and the person can undo it with Ctrl+Z. A script that
  loads, reverts or resets the file is refused, since that drops the person's unsaved
  work and undo history; one that does it anyway is not saved and is not reported as
  undoable.
- A script past its deadline, or one the person stops with «Detener», is halted by a
  watch on its lines that keeps raising until it is out, so a bare `except:` cannot catch
  it for good. A call inside Blender that does not return cannot be stopped so; one that
  returns past the deadline counts as halted, and nothing is saved.
- A job names its file and when it was posted: a window that holds another file by then
  refuses it, and its deadline counts from the post. A job the window took and did not
  answer in time is said to be possibly still running and saving, and the model is told
  to read before sending it again; a window whose process ended while a job waited is
  said to be gone at once, not after the job's whole timeout.
- `read` says what the person has in front of them: the mode, the active object, what is
  selected, whether something is unsaved. `look` with `views` `["window"]` is their own
  viewport. `look`, `render` and `export` read the scene as the window holds it: when it
  has unsaved changes, from a copy the window writes of itself.
- A window that does not answer (the person is doing something in it, or it is frozen) is
  said so; nothing runs on the file behind it. Once it is closed, calls change the file
  again.
- The jobs are files in a folder under Cogito's cache, not a socket, and not in the
  project: a confined call's script, which can write the project, cannot leave a job for
  the unconfined window (where the cache is inside the project, it is bound read-only).
  A window is the process the tool started, as the core saw it: a Flatpak's bridge sees
  pids of its own, and a pid used again after the window was killed or the machine
  restarted is not taken for it. A script that runs in the window is not confined: it
  runs in the person's Blender, as the person. The refusal of scripts that delete files
  or start programs applies to both ways.

Tried against Blender 5.3.0 (the person's, from Steam) on 2026-12-01, on this machine:

- A call takes 1.2 to 1.5 s: Blender starts in 1.1 s and the four views take 0.5 to 0.7 s.
  The first call on a machine compiles shaders, 23 s once here. Inside the sandbox it
  takes the same once the process has a shader cache of its own, and draws the same bytes.
- A script inside the sandbox could not write the home directory or `.cogito` and reached
  no network.
- A chair went out and came back the same size as glTF, GLB, OBJ, STL, PLY, FBX, USD and
  Alembic. Collada is gone since Blender 5.0, and the tool says which formats this
  Blender has.
- In a real Blender window on the private display: a script ran in the window and the
  window saved it; a failing one left the scene as it was; `while True` was halted at a
  5 s deadline and the window took the next call; `bpy.ops.view3d.snap_cursor_to_selected`
  worked; the viewport came back as a picture; and once the window was closed the next
  call changed the file. A file changed by another program reloaded in 0.8 s, and was
  left alone while the window had unsaved changes.
- Shown in the real app on the QA rig: a chair built in two runs, the picture in each row,
  a failed script's row, and the fix the error pointed at.

A review that ran the tool against scripts written to break its rules found, and the lab
now covers: a symlink a script planted at the backup's temporary name made the core, which
is not confined, overwrite a file outside the project (the file as it was is now kept in
Cogito's cache, the driver saves under a name made for the call, and nothing is written
through a name that was already there); a script that saved the file itself left a failed
call with a changed file (the file is read-only to the script, and is put back when it
changed); `.cogito` could be created by a script where there was none; a path with a NUL,
a number past a float, a named pipe as the script file each raised; a link to a `.blend`
was replaced by a file; `kit.resize`, `kit.apply` and `kit.mirror` were wrong on rotated,
parented and arrayed objects; a failed call left empty folders; a render and an export
counted as reading the scene; and the person's Blender opened a file a model wrote with
its own auto-run setting (now off for that window).

Three shared pieces changed with it. `tools.ranking.terms` keeps a short word that holds a
digit (`3d`, `s3`): without it "modelo 3D" lost its topic and the skill did not load.
`guard.sandbox.prefix` takes `visible` (read-only folders bound before the writable ones)
and `devices` (device nodes, for a GPU); a caller that passes neither gets the same argv.
A row's detail has a fourth kind, `image`.

A second review on 2026-12-03 (nine lenses, each finding checked by three skeptics;
cogito-lab research/2026-12-01-blender/REVIEW-2026-12-03.md) confirmed 108 findings, now
fixed. The classes: file safety around a call (a folder swapped for a link, the kept file
as a hard link, the person's own save discarded, a scratch or Blender's `@` file left by a
call that raised or was stopped); the sandbox (the session bus reachable, the cache inside
the project writable, tile names joined into paths); the scan (star imports,
`Path.unlink(p)`, `path_open`, Blender's own `unlink` refused); live mode (a Flatpak's or
a reused pid locking a file, a second window on one file, jobs that named no file, a
halt a bare `except:` swallowed, a job the core gave up on reported as the person's,
stale copies left behind, a dirty window's read counted as reading the file); geometry
(groups measured by their empty, a part under the ground or inside another, dense parts
dropped silently, `kit` helpers on rotated, scaled or quaternion objects); and what the
loop was told (every call, a read included, counted as a workspace change and ran the
build gate). A result may now say whether it changed the workspace and whether that is
source the build compiles (`workspace_changed` and `source_changed` in its metadata, read
by `loop.engine`); only `blender` says so, so every other tool, and every benchmark, is
unchanged. Seven findings were rejected by their skeptics. The tests that claimed what
they did not check were fixed with them.

Its definition is about 1,290 tokens a step (four characters a token; 1,140 before `generate`), paid only where
Blender is installed and only in a core the desktop started: `chat` and every benchmark
are unchanged. Lab: `tests/tools/test_blender_tool.py` (a fake Blender and a fake
window), `tests/tools/test_blender_real.py` (the real one where it is installed),
`tests/tools/test_blender_live.py` (a real window on the private display),
`tests/loop/test_image_detail.py`, `tests/desktop/test_blender_row.mjs`, and the
review's `tests/tools/test_blender_fix_*.py`.

`generate`, the local generator the person chose (2026-12-01, then "y continúa con
TRELLIS" on 2026-12-05): an image in, a mesh out by TRELLIS on the person's GPU,
imported as `import` brings a model in. Read before building: TRELLIS's paper (arXiv
2412.01506) and repository (MIT), FlexiCubes (Apache-2.0), DINOv2 (Apache-2.0), utils3d
(MIT) and rembg (MIT), each licence read on 2026-12-03; cogito-motoris serve/server.py for
`POST /unload?wait=` (#1997, read 2026-12-05).

- Only TRELLIS's mesh path is used. The shipped mesh decoder predicts a colour per vertex,
  so neither the texture bake (nvdiffrast, research only) nor the Gaussian rasterizer
  (non-commercial) is installed. Four checkpoints of `TRELLIS-image-large`, not seven.
- `ingenerator/run.py` runs in the component's own Python: DINOv2 built from its pinned
  code with its weights from a file, rembg's model from a local folder, nothing fetched;
  gradients off and one model on the GPU at a time (the stages called one by one kept
  gradients and ran out of memory); capped by `TRELLIS_GPU_CAP_GB` at what is free less
  0.5 GB, so running out stops it and never a game or Motoris. Its answer is a JSON file:
  the seconds and peak of each stage, or out of memory with the stage and voxel count, no
  surface, a bad image (unreadable, or nothing stands out), or a failure.
- The component (`setup/trellis.py`, a catalog entry, consent `ask`) is offered by the
  tool through the catalog (`capabilities.need`), which shows the person's install card;
  the model is told it was shown and to wait. Linux x64 only, and only where nvidia-smi
  sees a card of 7.5 GB or more. Every file is pinned by SHA-256: TRELLIS at 193e050,
  FlexiCubes at 815e075, DINOv2's code at 7764ea0, utils3d at 9a4eb15 (GitHub archives),
  the checkpoints, configs and pipeline.json at Hugging Face revision 25e0d31 (each equal
  to the LFS sha256 the hub lists), DINOv2's weights, rembg's u2net and a Python 3.11.17
  from python-build-standalone 20261009 (spconv-cu120 2.3.6 needs cumm-cu120 0.4.11, which
  has no wheel past cp311). The venv comes from a hashed lock of the 83 packages the lab
  measured with (`trellis_lock.py`), installed with uv when the machine has it, else pip,
  `--require-hashes --only-binary=:all:`. The service reports the finish step's download
  progress on the card. A failed step removes the component's folder.
- Before a run, a card with less than 7.5 GB free has the Cogito Motoris this core started
  unload its model (`_ServedModel.free_gpu`, injected like `delegate`'s engine factory;
  never one Cogito only attached to), which loads again with the next request; if the
  card is still short, the call is refused naming the processes that hold it. The run is
  stopped by «Detener» and by its `timeout` (600 s by default).

Measured on 2026-12-05 (ours, RTX 5070 12 GB, a game holding 1.1 GB): through the tool
with the real Blender, TRELLIS's dragon took 24 s (13.1 s generating, 9.5 s loading),
peaked at 6.6 GB under a cap of 8.5, and came in as one mesh of 578,890 faces
(`research/2026-12-01-blender/trellis/evidence/generate-dragon-preview.png`). The runner
holds about 7 GB of RAM at its peak. A real install of the component took 95 s: 4.19 GB
downloaded (the wheels were all in uv's cache) and 13.2 GB on disk by size, but uv's
copies on btrfs are reflinks, so the venv took almost no data and much metadata; on this
machine, with no unallocated space left, that put btrfs's metadata past its reserve and
writes failed, so the install was removed. The download sizes are summed from PyPI and
the pinned files (8.93 GB), not measured through the app's card. Not run: `generate`
through the installed component and the app's card itself, a GPU other than this one,
an image that needs rembg (u2net) through the tool. Owed: whether a model chooses
`generate` for organic shapes and code for the rest, and whether the person keeps what it
makes.
Not run: a Blender older than 5.3, Windows, macOS, a Flatpak. Live mode works only in a
window the tool opened: a Blender the person started themselves has no bridge. Owed: no
model has used the tool yet, only scripted calls. The measurement is whether Qwen3.8-Flash on Motoris builds
what was asked, in how many calls, and how often the touch check is right.

**The app uses less memory: a smaller Neo4j, SearXNG on demand, no idle `uv` process**
(asked by the person on 2026-12-12, who first asked for a port to Rust to use as few
resources as possible with the look unchanged, then chose to trim what runs before any
port; cogito-lab research/2026-12-12-rust-port). Measured on the author's machine, the idle
app used about 2.4-2.6 GB, 70% of it Neo4j. Three changes, each measured alone:

- The managed Neo4j's heap is 512 MB (initial and max equal, as Neo4j's manual advises) and
  its page cache 256 MB, down from 2 GB each. On a copy of the author's graph (702 MB of
  data and native indexes, 9,542 sessions), opening every session and 60 full-text searches
  took 16.1-16.2 s at 1.22 GB RSS, against 17.5 s at 3.1 GB. An install that still carries
  the old block Cogito wrote gets the new one the next time `graph up` starts it
  (`refresh_memory`); limits the person set are left alone. Writes were not measured.
- SearXNG is started by the first web search (`searxng.local_url`), which waits up to 10 s
  for it; here it answered 0.3-0.4 s after launch. A conversation that never searches no
  longer holds its 53-67 MB.
- In a development run the core is no longer a child of `uv run`, which waited on it at
  42-59 MB. The app runs `uv sync --inexact` once per run, which is what `uv run` does
  before a command, then the project's own interpreter; if the sync fails it starts
  through `uv run` as before. A packaged build never used `uv`.

Measured in the real app through the QA rig on 2026-12-12 (no Neo4j, software rendering,
which is how the author's launcher runs it): the `uv` parent and SearXNG are gone, and a
search started SearXNG and got its results. Closing the sound effects' AudioContext when
quiet was tried and dropped: Chromium's audio service kept its memory either way. A Rust
shell was not built: with the system webview it would not keep the look or the in-app
browser, and with CEF it is alpha and saves about 0.1 GB. `chat` and every benchmark start
neither Neo4j nor SearXNG, so their requests do not change.

**The app stays fluid while a local model answers** (asked by the person on 2026-12-23:
the whole app gets slow once the model is loaded on this machine, and it "should run
fluidly"). Two causes were read in the code and measured. Cogito Motoris's worker pool
spins on every physical core but one, with its host thread on another, at the app's own
priority (cogito-motoris serve/server.py `engine_nice`, read 2026-12-23), so the window,
the compositor and Neo4j wait for a core. And the window did more than it had to: each
painted piece of a reply rendered the whole reply again, and the orb drew every frame at
rest. Four changes:

- The engine runs at nice +5 (`STRATA_ENGINE_NICE`, Linux; a value the person sets wins)
  and, on Windows, below normal priority. It keeps every core nobody else asks for.
- A reply being written redraws only its last two blocks (`createProseStream`,
  `markdown.js`); the finished message is rendered whole, as before.
- The orb draws about 30 times a second, and 60 while it is touched or changes state.
- The branch in the prompt is read from `.git/HEAD` instead of starting `git` on every step
  (`_head_branch`). Git is still asked where the file does not settle it.

Measured on 2026-12-23 (a cloud machine with 4 cores and no GPU, no Neo4j, software
drawing, a scripted model; four spinning threads stand in for the engine). While a reply
streams beside them, from equal priority to nice +5 with the new window: 51.7 to 60.6
frames a second, the 99th percentile frame 54.5 to 22.6 ms, the window's timers late by
29.1 to 0.2 ms (p95). A 2,500-word reply took 66% of the window's main thread and takes
41%; the window at rest took 33% of a core and takes 25%. The harness's own time per step
went from 33.7 to 25.3 ms (median of 200). The block-by-block drawing was compared with the
whole render at 125,613 prefixes of generated Markdown: no difference.
Owed: all of it on a machine with the real engine, and what nice +5 costs in tokens per
second there. The stand-in spins like the engine's pool but does no work, so it cannot say.

**Reads of one reply run at the same time** (APP-ONLY, from the person's ask of 2026-12-23
for what agent harnesses do today). Claude Code runs a reply's read-only tools concurrently
and the ones that change something one by one (code.claude.com/docs/en/agent-sdk/agent-loop,
read 2026-12-23). `Engine._run_together`, which ran a reply's subagents side by side, now
does the same for calls that follow one another and whose tool says `ToolSpec.parallel`: `web_fetch`,
`grep`, `glob` and an MCP tool its server marks read-only, six at once
(`cli.READS_AT_ONCE`, a choice). The results go back in the model's order. `read` stays
one by one: it takes about a millisecond, and its file tracker keeps what was shown last.
`web_search` does too: its sources have a pace to keep. `chat` and every benchmark keep one
at a time, so nothing there changes.
Measured on 2026-12-23 through `cogito serve` with a scripted model (4 cores): four calls
to an MCP tool that takes 0.5 s, 2,024 to 520 ms; six `grep` of this repository, 88 to
58 ms. Not measured: `web_fetch` on real pages, and how often a model asks for reads
together, which is what decides the gain.

**The person's own hooks and refusals** (APP-ONLY, same ask of 2026-12-23). `[[hooks]]` in
`config.toml` runs a command of theirs before a tool call (`PreToolUse`) or after one
(`PostToolUse`), and `[permissions] deny` refuses calls outright (`loop/user_hooks.py`).
Claude Code and Codex have both; the contract is Claude Code's, so a script written for it
works: JSON on standard input, exit code 2 to refuse or to tell the model something
(code.claude.com/docs/en/hooks and /permissions, read 2026-12-23). Decisions of ours:

- Only the person's own `config.toml` is read. A project cannot bring hooks: a cloned
  repository would then run a command here.
- They come before the guard, so a call they refuse asks nothing, and the guard still judges
  every call they let through. There is no `allow` list: nothing here can lift what the
  guard asks.
- A subagent follows them too. For one that works in a copy of the project, no hook runs
  after a call, since it would run outside the copy's sandbox.
- A hook that fails, or runs past its `timeout` (60 s), is logged and changes nothing.
- A refusal is compared with the call as written (each part of a joined shell command, a path
  by every name it has). It is a rule for the model, not a sandbox.

Checked with a script of 33 cases and through `cogito serve`. Not run on Windows or macOS.
Left out: Claude Code's other events (`Stop` above all), JSON decisions on standard output,
and a place in the window to edit them. A wrong entry stops the core with the
reason, as any other wrong key of `config.toml` does.

**Plan mode** (APP-ONLY, same ask of 2026-12-23). A switch under the message, beside
«Pedir permiso»: the model reads, changes nothing and answers with a plan; «Hacer el plan»
under it leaves the mode and has the plan carried out. Claude Code, OpenCode and Gemini CLI
have one (the pages are named in `loop/plan.py`, read 2026-12-23). Decisions of ours:

- What is refused comes from the tools themselves (`ToolSpec.mutates`, `operates`), as for a
  read-only subagent. The tool list and the system message stay the same, so Motoris keeps
  the prompt it has read; the note about the mode goes after the person's message.
- `shell` runs only what a short list knows to read (`only_reads`: `ls`, `cat`, `git log` and
  a few more, with no redirection or substitution). Anything else is refused.
- The mode is the session's, is not stored, and applies from the next call. The model is
  told when it ends, once.
- A plan is never sent back for announcing steps it has not taken, nor for items open on the
  task list.

Checked with a script of 39 cases, and in the real app with a scripted model: a `write` was
refused while planning and done after «Hacer el plan». Owed: whether a real model plans
better with it, and whether it stays within what reading allows without wasting steps.

**The installers were built and tried, and six things kept them from working** (asked by the
person on 2026-12-23: Windows, macOS, and "an executable, the .deb or whatever, for an easy
installation"). The release workflow could not start, for a reason outside the repository,
so its steps were run by hand on one Linux machine. Found and fixed:

- **`uv sync` failed for everyone without `../cogito-vox`.** uv reads the metadata of every
  extra's source, and that repository is empty on GitHub. The `voice` extra is gone from
  `pyproject.toml` and `uv.lock`; cogito-vox was later replaced (the voice on this computer).
- **The core could not be assembled.** numpy 2.5.3 has no wheel for manylinux_2_17. The
  bundle's floor is now glibc 2.28.
- **The .deb could not be installed wherever git is.** Debian's and Ubuntu's `git` says
  `Breaks: cogito (<= 0.18.2+)`, an old git front end of the same name. The package now has
  an epoch (`1:0.2.0`), so every version of it is newer than that one.
- **`grep` and `glob` did not work on a new machine**, which has neither ripgrep nor fd, nor
  on Debian, which names fd `fdfind`. The installers carry both (`add_tools`, pinned,
  `docs/licenses.md`); the person's own come first (`tools/search.py`, `find_program`).
- **The app was filed under accessories**, and its window was not tied to its menu entry
  (`desktopName`, `category`).
- The .deb recommends git, bubblewrap and Java 21, which Neo4j 2025.01 and later need
  (neo4j.com/docs/operations-manual, read 2026-12-23).

Tried on 2026-12-23. The .deb on Ubuntu 24.04, beside git: installed, opened from its menu
command, finished a turn with a scripted model and its own Python, and left nothing on
purge. The AppImage's core passed `core-check.js`. The Windows installer was made on Linux
and run under Wine 9, with one stand-in (Wine's PowerShell answers every question the
installer asks with yes): it installed, its core started and answered, its ripgrep and fd
ran, and it uninstalled. The core for both Macs was assembled; the app around it needs
macOS to be built. Not tried: a real Windows or Mac, the window on either, numpy under Wine
(it lacks a function numpy calls), the APT repository, and an update from one version to
the next. Still missing for a new machine: Neo4j needs `cogito setup neo4j` and a Java 21,
and on Windows it is not set up at all; without it the app keeps its journal and works.

**The Godot tool** (asked by the person on 2026-12-23: "more tool calls or tools for
different programs"; then, asked which program first, "Godot"). A model can write a Godot
project as text already. What it cannot do is know whether it works, so `godot` is that
half: it plays the game and says what happened.

Read on 2026-12-23: Godot's command line page (docs 4.7) and `main/main.cpp`,
`core/io/logger.cpp` and `editor/export/editor_export.cpp` of 4.7.1, for what each option
really does; and the tool lists of six Godot MCP servers (`tugcantopaloglu/godot-mcp`,
`Arjein/godotty-mcp`, `Erodenn/godot-mcp-runtime`, `nghialxx/godot-mcp`,
`Vollkorn-Games/godot-mcp`, 75 tools in the largest). They agree on running the game,
sending input, reading errors, taking pictures and serving the installed version's
reference. They also have dozens of tools to add nodes and set properties one by one, which
are left out: `write` and `edit` already do that, and each tool's definition is paid on
every step. Theirs keep a game running and talk to it over a socket; here one call plays and
ends, so nothing is left running and a call can be repeated.

- **A run has no window and no real clock.** `--headless --fixed-fps 60` with the driver as
  `--script`: 3 s of a small 2D game took 0.32 s with the sandbox, start to end, and so did
  30 s. With `--script`, the project's autoloads are in the tree before the driver starts;
  with `--check-only` they are not, and every script that names one is a false error.
- **What it did comes back as text**: each node's place, text and script variables at the
  end, with what they were on the first frame. A model that sees no images can play too.
- **An error is told once**, with the first line of the project in its trace and how many
  times it happened. Godot names its own source for an engine error, and a mistake in
  `_process` prints every frame.
- **With no window the game's is 100x100**, so a click landed elsewhere: the driver gives it
  the project's size, and turns a click's place in the game into its place in the window.
- **An import takes about 4 s**, so it runs only when pictures, sounds, models or the
  `class_name`s changed (`project.signature`), not on every edit.
- **Settings and input actions are written by Godot** (`configure`): an action holds whole
  event objects. A setting this Godot does not have, or of another type, is refused.
- **A game is a program.** GDScript deletes files and starts programs where the guard's
  shell rules do not see it. With bubblewrap a run writes only its project, has no network
  and no session bus, and keeps its saves in Cogito's cache. A picture needs a window, so
  `look` also reaches the display. Where there is no sandbox (Windows, macOS, a Flatpak) the
  person is asked once a session, and always before `play`.
- **Export templates are not installed for the person** (1.3 GB): `export` says how.

Tried on 2026-12-23 with Godot 4.7.1 on Linux, by a script of 37 cases: a game made,
configured, checked, played with actions, keys and clicks, looked at on a virtual display,
broken on purpose, and exported for the four systems. A script that wrote outside the
project and started `touch` there wrote nothing. A loop that never ends was stopped with
nothing left running. The Linux export ran, and the web one in Electron's Chromium. In the
real app, a scripted model made, checked, played, looked at and exported a game. Owed: the
exports for Windows and macOS on those systems (the Windows one crashed at start under Wine
9, which says nothing of Windows), the tool itself on Windows and macOS, C# projects (`check`
says they are not checked), Android and iOS, and whether a local model finishes a game with it.

**The Linux installers were tried on machines that are not this one** (asked by the person on
2026-12-23: "try those installers in virtual machines"). Ubuntu 24.04 and 26.04 in QEMU with
their own kernels, Linux Mint 22 in a container, and the core alone in Debian 12 and 13,
Fedora 45, Arch and openSUSE Tumbleweed. What it found, and what changed:

- **The AppImage did not open on Ubuntu 24.04 nor in Arch's base system**: electron-builder's
  default runtime loads `libfuse.so.2`, which they do not install. `toolsets.appimage: 1.0.3`
  carries its own (type2-runtime 20251108; the option's text calls it a beta). It is 12 MB
  smaller. It still needs `fusermount3`, from the `fuse3` package desktops bring.
- **A message sent while the project opened was lost.** The composer takes it before the core
  has a session, and it went to `/sessions//turns`. It now stays in the composer, locked,
  until the thread is drawn (`holdForOpen`): sent any sooner, the history read next drew it
  twice. `Core.send` and `Core.setMode` also wait for the session (`#whenSelected`), so the
  message goes under the plan mode it was written in. Seen on both Ubuntu machines, where the core took some 25 s to start.
- **What failed in the machine and not in Cogito**: with QEMU's emulated AVX the window's
  compositor crashed (a segmentation fault in `VizCompositorTh`), and with a processor
  without AVX it did not. There was no hardware acceleration here for the machines.
- **A new machine has no context store, and the app could not install it**: `cogito setup
  neo4j` is a terminal command and the installers put none on PATH. Rewind and recall were
  off until then. Changed next, below.

**The context store is installed from the app** (chosen by the person on 2026-12-23, from
what the machines above showed). With none, the bar's chip reads «Instalar almacén de
contexto». Pressing it, or «Instalar» where a rewind needed one, puts the component card in
the thread: 321 MB, a bar, and «Cancelar», which every component's download now has.

- **It is a component of the catalog** (`catalog.NEO4J`, `setup/neo4j.py`), pinned by digest
  like the rest, on Linux, macOS and Windows. `cogito setup neo4j` installs the same one;
  `--version` or `--password` keep the older way.
- **Java comes with it**: Neo4j 2026 needs 21 or 25 (its system requirements), and a Windows
  runner had 17. It is Temurin's JRE, 52 MB, used by nothing else. The .deb no longer
  recommends one.
- **The data is outside the program**, in `<data>/neo4j/data`: a new version, a failed
  install or a cancelled one never touches it. A store whose password is gone is moved
  aside, not deleted, and the journals fill the new one.
- **Its own launcher is not used** (`_java_command`). `bin/neo4j` puts its 230 jars, each
  with its full path, in one command, and a Windows runner answered that it was too long for
  a home folder of ordinary length. It turns the letters of «Señor Pérez» into `/u00F1` and
  then finds no settings there; nor can a setting hold such a path, so `data` is a link (a
  junction on Windows). And on Windows it stays beside the server with 195 MB and wants an
  administrator to leave it in the background. Java starts the same server class with the
  arguments the settings file lists, from Neo4j's own folder.
  Not solved: on Windows no Java runs from a folder whose letters are not in the system's
  code page («Иван» on a Spanish Windows). The card says it failed, and nothing is left.
- **It keeps to this machine.** By default this Neo4j reports its use, and announces itself
  to the local network ("Fleet discovery broadcasts have been enabled", its log). Both are
  off, and so is its web page.
- **Open sessions reach it by themselves.** The password is read at each connection, and a
  graph that answers for the first time gets its indexes before what was waiting in the
  journal. A turn made before the store existed can be rewound after, and a rewind first
  waits for the journal to be in it (`Store.caught_up`): on the slower runners it was asked
  meanwhile, and offered to take the conversation back and leave the files.
- **It is not offered** where the settings name another Neo4j, or where one that does not let
  Cogito in holds the port.

Also changed, because the same day's run on a real Windows found it: **every deletion the
person allowed failed there** (`os.getuid` does not exist on Windows). What is deleted there
goes to the project's `.cogito/trash`, from which `cogito undo` brings it back.

Tried on 2026-12-23. In the real app with a scripted model: a turn that wrote a file, the
install cancelled at 85 MB and made again (9-11 s here), the store up 7-9 s later, the four
messages of that turn in it, and that turn rewound, file included. Here Neo4j's archive came
from a local copy of the same files, since its server is not reachable; on GitHub's Ubuntu
and Windows runners everything came from the servers it ships with: installed (6 s on
Windows), up, stopped, up again with its data, under a home called «Señor Pérez». With the
settings above the server takes 490 MB once up and some 700 in use, since its heap is no
longer taken whole at the start (`_LEFT_OUT`). The installed app was then driven on
GitHub's Windows and macOS (arm64) runners, under the same home: window, turn, install from
the bar, that turn rewound. Owed: a Windows and a Mac on a desk.

**The project's tests run before a turn that changed code ends** (APP-ONLY, asked by the
person on 2026-12-23: "run the tests when it finishes"). `tools/test_run.py` finds the tests
of what changed and runs them once the build gate is satisfied
(`loop.engine._maybe_run_tests`); the model reads what fails and gets to fix it before the
person is told the work is done. The build gate still never runs a test, so `chat` and every
benchmark are unchanged. Claude Code has this as a `Stop` hook the person writes and Aider as
`--test-cmd` with `--auto-test` (both read 2026-12-23); each asks for the command. Decisions
of ours:

- **The command is found**, by the manifest nearest to each changed file, so a change in one
  package of a monorepo does not run the others. `[tests.commands]` names it where that is
  wrong. Nothing is installed: no runner, or no `node_modules`, and no test runs.
- **A failure that was already there is not the model's.** What still fails when a turn ends
  is kept per project (`<data>/tests/`), and only new failures send the next turn back. The
  exception is a turn where the model ran tests itself and then changed something: they may
  be what it was asked to fix. A project's first run has nothing to compare with, so the
  message says to leave alone what failed before.
- **Two messages at most**, then one run that only reports, as for the build gate; the
  evidence for two is in `tools/build.py`, and so is the warning that small models repair
  logic errors badly. A model that answers without changing anything is believed. One that
  already ran the whole suite, and passed, does not wait for it again.
- **Two minutes** (`[tests] timeout`). A suite that takes longer is remembered for a week, and
  meanwhile only the tests of what changed run: pytest (its own file and the ones that import
  it), jest, vitest, Go and a Cargo workspace can choose them. The run is `nice`d, since a
  suite takes every core and the window has to stay usable.
- **A failure is read, not pasted**: its name and up to twelve lines of its error, for
  the first eight; the rest are named. Small models do worse with a raw log (`tools/build.py`).
- It is on until the person turns «Pruebas» off, which the window keeps. The row of the last
  run stays outside the turn's group of calls: it says how the turn ended.

Checked on 2026-12-23 with a project for each of pytest, unittest, node:test, vitest, jest,
mocha, bun, Go, Cargo, Maven, Gradle, PHPUnit, RSpec, minitest and make, passing, broken and broken
before; on tomli, more-itertools, google/uuid and range-parser with a bug put in each; and in
the real app with a scripted model: broken and fixed, left broken, an old failure, switched
off, already run, stopped halfway. On GitHub's Windows and macOS (arm64) runners the packaged
core did the same with pytest, unittest, node:test, vitest, jest, mocha, Cargo, Maven and
Gradle, and with Go on Windows. Owed: how often a real model fixes what it is shown, and
what that costs a slow local one; .NET, Swift and Elixir.

**Publishing was rehearsed for 0.3.0** (2026-12-23; the person asked for the next version to
be made ready). No version had been published: the repository had no tag and no release. The
workflow's dry run builds and checks the installers and stops before anything is signed, so
the rest was run by hand with throwaway keys: the update manifest built, signed and verified,
and refused with a key the app does not pin; the release page's text; and the APT
repository, from which a machine with the 0.2.0 .deb updated to 0.3.0. The page now says
which file is for whom and fails on one that was not built. To publish: a `v0.3.0` tag on
main, with both signing keys in the `release` environment.

**A configuration change applies to what is open** (the person, 2026-12-24: "mcp que agrego
y que tengo que reiniciar la app, y eso no me gusta"). An MCP server used to be read once per
conversation, so one added from Conexiones was there only in the next one. Now
`config/watch.py` looks at Cogito's four files (config, models, keys, welcome) every quarter
of a second, and at once after the window's own routes write one, so it does not matter who
made the change: the window, the model, a terminal or an editor. The catalog is read again,
new servers start, and the window hears `config_changed` and redraws (`live-config.js`). Each
open conversation compares its servers with the file before its next request
(`cli._McpLive`, `McpHub.sync`): on the turn's own thread, never during a step, and the model
is told once what joined, failed or went. A message sent right after adding a server waits up
to two seconds for it. In the app only: `chat` and the benchmark read their configuration
once, as before. Measured with a local server: the window hears of it in 16 ms, or 120 ms
when the file is edited by hand, and the next message has its tools.

**The context figure moves while the model works** (the person, 2026-12-24). It changed only
when a request ended, so a long reply or tool left it still: 7.9 s in an 8 s turn here, and
minutes with a slow local model. Between two measurements it is now the last one plus the
loop's own count of what joined since, tool results included, plus what the reply has written
so far, at most ten times a second, marked ≈ in its tooltip. The first measurement also says
how far this model's tokenizer is from that count, and corrects what follows. Folding still
decides on the measured figure alone. It works the same with a local server and an API, since
neither says anything before its reply ends. The longest it stays still is now 0.12 s.

**A session can be deleted** (the person, 2026-12-24: "la opcion de elminar sesiones"). Until
now «Archivar» was the only way out of the list and everything stayed. «Eliminar», in a row's
menu and in «Archivadas», takes it out at the press and offers «Deshacer» for eight seconds;
then `graph/erase.py` erases it. An app that closes before that erases it as it closes, and
one that crashed, at its next start. That module's docstring says
what goes (its messages in the journal, offloaded output, undo copies, its nodes in Neo4j,
its messages in Estella) and what stays (the project's files, the trash, published pages, and
a long document Estella indexed by content, which other sessions may share). This is the one
exception to "the journal is append-only": a journal that also holds another conversation is
rewritten without the deleted one, under its lock, and its checkpoint moves with it. What the
graph or Estella could not take, being down, is kept as ids in `.cogito/erase.json` and tried
again when the project opens. Estella 0.20 has no way to drop a source; ingesting it again
replaces it, so each message becomes a stub. Checked with a real Neo4j and a real Estella: no
file under `.cogito/` and no node held the deleted text, and the other session went on.

**One key per service, recognized when it is pasted** (asked for by the user on 2026-12-24;
replaces «the connection form lists only the Claude API», 2026-10-31). `config/services.py`
is the hand-written table: OpenRouter, Claude, OpenAI, xAI, DeepSeek, Groq and Tavily, each
with its address, its key's shape and the page that makes one. `detect` reads only the
shape. A shape two services share is asked about; a key is never tried on one service after
another, which would hand it to companies it does not belong to. `provider/accounts.py`
tests the key with a free request (the model list, Tavily's usage page), stores it only
after that, once, under `[services]` in `secrets.toml`, and adds the newest model of each
family where the names say so (Claude, OpenAI, xAI, DeepSeek); OpenRouter and Groq are
picked from their list, the most used for programming first. Older versions kept a copy per
model under `[models]`, so a key could not be changed: `consolidate` turns equal copies into
the one key when the app starts. A model taken out is written to `removed-models.json`, so
the daily look for new Claude models does not bring it back. The model being used is never
taken out. No answer, log line or page holds a key, only its last four characters.

A Claude plan's sign-in (`sk-ant-oat`) is refused with the reason: Anthropic keeps it to its
own apps (code.claude.com/docs/en/legal-and-compliance, read 2026-12-24). A Gemini key is
sent to OpenRouter in words, because its tool calls need thought signatures the OpenAI
shape has no place for.

**OpenAI, OpenRouter, xAI and DeepSeek speak the Responses API** (`provider/responses_api.py`,
2026-12-24): GPT-5.4 and later refuse tools with reasoning on Chat Completions. Requests are
stateless (`store: false`); the encrypted reasoning comes back in the transcript and is sent
again only to the model that wrote it. A parameter a service refuses is left out from then
on. Local servers and Groq stay on Chat Completions, byte for byte as before.

**Claude 5.6 and 5.2 check that a thinking block sits in the conversation it was made in**
and refuse the request otherwise (claude-api skill, cached 2026-12-10). A fold and a server
that joins change what comes before a block, so those models are asked with
`block_binding.prefix_mismatch_behavior: "drop_block"`: the block is left out, not the turn.

**The person's Tavily key goes before every source that needs none** (`tools/web/chain.py`):
they added it to search with it. It is read at each search, so no restart; refused or spent,
the search goes on with SearXNG and the rest as without it. Only the app passes it.

**Images, video, 3D, audio and voice have models of their own** (2026-12-24, the user's five
multimedia places; `config/roles.py`, `provider/media/`, `tools/media/`). A frontier model
that also draws is rarely the best at it, so each is chosen apart, in `/roles`. There is no
place for sight: the model that plans or checks sees for itself, the picker says which ones
do, and attaching a picture warns when none in place can.

- One tool, `generate`, hidden until a place has a model, so nobody else pays its
  definition. It asks every time, automatic mode included, with the price the service
  publishes or «sin precio publicado»; a local server is free and is not asked about.
- Lists, voices and prices are read from the service when they are needed, never written
  here: OpenRouter for the five, Tripo and Meshy for 3D, ElevenLabs for sound. A local server
  takes each place too (sd-server, Hunyuan3D 2.1, Stable Audio 3, ACE-Step 1.5, any that
  speaks OpenAI's `/v1/audio/speech`), and the chat model leaves the card first.
- A model has many voices and each line of text uses one, so a dialogue is one request per
  line, joined. «Escuchar» says one Spanish phrase, once, with its price on the button.
- Results go to `media/` in the project and never replace a file.
- With no 3D model chosen, `blender` keeps TRELLIS; with one, it points to `generate`.
- Every tool call says which role and model made it (`by`), live and in a reopened session.
- TRELLIS.2 is not offered: its README asks for 24 GB of VRAM (read 2026-12-24).
- Checked against fake services only. A real key of each is owed.

**The voice runs on this computer, and cogito-vox is gone** (2026-12-24, the user: "no
usariamos cogito vox, descartalo … seria algun modelo lcoal"). `config/voice.py` says which
models and the measurements that chose them; `setup/voice.py` installs each on the person's
yes, from the place Voz; `provider/media/ondevice.py` runs them in a process of their own, on
the processor, at a lower priority than the app, closed after two minutes without work.

- Speaking (Supertonic 3) is one more model of the place Voz, so `generate`, «Escuchar» and
  the voice tools use it as they use a service's. Free, so never asked about.
- `voice_speak` and `voice_listen` are shown to the model only while the person has turned
  them on there (`talk` in `roles.toml`; the old `[voice]` section is ignored). They speak
  with whatever model the place has; listening is always done here. App only.
- The window has the speakers and the microphone, so it plays and records (`voice-io.js`)
  and answers the core like main does for `browser` (`voice_command`). A recording ends 1.2 s
  after the person stops, is not kept, and «Detener» ends either one at once.
- sherpa-onnx 2 took out espeak, so Kokoro and Piper read Spanish as English there: 64 of 84
  words wrong. That is why neither is offered in it; a Kokoro server still takes the place.
- Lost with cogito-vox: talking over the voice to interrupt it. «Detener» does it.
- Tried here on Linux only: both installs for real, said and heard back, and the app with a
  scripted microphone. Windows and macOS are owed.

**Nothing waits for a restart** (2026-12-24, the person: "deberia actualizarse automaticamente
al milisegundo"). `config/watch.py` now also sees a permission kept or withdrawn
(`decisions.toml`) and a skill's folder added or removed in the person's own places, and the
window redraws what lists them, the model's chip included. A change made in the window is
drawn at once; one made outside, by an editor or the model, in 250 ms at most (measured).
Still read only when a session opens: `[hooks]`, `[tests]` and `[permissions]` written by
hand in `config.toml`.

**The first minutes** (2026-12-24, the person asked for a guide to add keys and a clearer
start). `GET /services/local` asks the usual addresses of Ollama, LM Studio, llama.cpp and
Cogito Motoris on this machine for their models, and the keys panel offers what answers with
one press, before any key: a local model is what this app is for. With nothing connected the
panel lists three services and the rest behind a link, so «Empezar» is always in view; each
service has its three steps. A session with nothing in it greets by name and offers three
ways to start (`empty-chat.js`), which fill the message field and send nothing. The welcome has
three steps, approved by the person on 2026-12-24 ("Sí, déjalo así"): the name, optional,
and the theme; the model; the project (`first-project.js`). Choosing the project opens it,
and the recommended components install behind (one box, ticked, with their size); Git comes
up only when it is missing.

**Measured against Hermes** (2026-12-24, `lab/versus.py`, a scripted model, the same small
change through both, on 4 cores; Hermes Agent 0.19.0, the newest on PyPI, while its site ships
a later one). First request: Hermes 11,611 tokens with 17 tools, Cogito 6,345 with 20.
Between one reply and the next request, read and search calls: Hermes 76 to 142 ms, Cogito 19
to 23. Launch to first request: Hermes 2.7 to 3.0 s, Cogito 2.2 to 2.4. A local server with
one slot, whole task (tokens read again, counted with Qwen3's tokenizer): Cogito with one role
15,504, Cogito with three 21,362, Hermes with its one 22,321. The same three roles with a
system prompt each would read 43,435, which is why a role never changes the prefix here.
Changing role costs 40 ms and no reload while the roles share a model. Not compared: quality
with a real model.

**Generating without asking, up to the key's ceiling** (2026-12-24, the person's decision:
"hasta el tope de la llave"). `provider/allowance.py` reads what a key may still spend:
OpenRouter's `/key` (its limit and the lower budget a workspace sets), the prepaid credits of
Tripo and Meshy, and ElevenLabs's period credits with what it may charge past them. While
there is a ceiling `generate` asks nothing, in any mode: the window shows the price and what
is left before and after (`generation` events), and a request that does not fit is not sent.
The service enforces the ceiling whatever happens here. A key with none, or one that cannot
be read, could spend the whole balance: that is said and asked about once in the session. The
places open from the message bar («Puestos»), also his choice.

**The start, and whether Electron is what is slow** (2026-12-24, the person asked to weigh
leaving Electron). Measured with `lab/bench_shell.mjs` on 4 cores: a bare Electron window
paints in 0.23 to 0.27 s and holds 208 MB; COGITO's painted in 0.39 s and could be used at
2.6 to 2.9 s, so the wait was the core's: Python loading its modules, after the window asked
for it. Now it is 1.85 to 1.95 s: the core starts beside the window and not after it, the
bundled interpreter is checked beside it too, numpy is kept out of the Neo4j driver, bashlex
and LangGraph load a second after the session opens, and nothing is garbage-collected while
modules load. Of 443 MB at rest, 208 are Electron's and 134 the core's. Tauri would not
change the wait: others measured the same app in both in late 2026 and got equal memory and a
later first frame on Windows, with an installer about 80 MB smaller, and three web engines to
draw for instead of one. The agent's browser tabs are Chromium's, which macOS and Linux would
not have.

**A turn waits for the network** (2026-12-24, what Hermes does for up to 6 h and we lacked).
When the model's service cannot be reached at all (`provider/reach.py`: no answer, not on
this machine, not through a proxy, and a plain connection fails too) the app's turn waits,
says so, looks every 2 to 30 s for up to 6 h and goes on with the same request. «Detener»
ends the wait at once. `chat` and benchmarks fail after three attempts, as before.

**The window rests when nothing happens in it** (asked by the person on 2026-12-24: the look
stays, the cost does not, since the same machine runs the model). Measured with
`lab/bench_rest.mjs` on a 4-core virtual machine with no GPU, so everything is drawn by the
processor; percent of one core for every process of the app, before and after: at rest 18.6
and 3.0 once the orb has settled, while a reply streams at 60 tokens a second 39.8 and 32.4.
Memory is 436 MB at rest against 420 before: LangGraph adds 25 MB to the core. No GPU
memory was measured, since that machine has none.

- The orb (`liquid-orb.js`, `_pace`) asks for a frame only when one is due: 60 a second while
  touched or changing state, 12 as it works, 5 behind another window, none 8 s after it
  comes to rest or waits for the person.
- A streaming reply is painted at most nine times a second (`paintGap`), three behind another
  window.
- Spinners turn in twelve steps: a smooth turn redraws sixty times a second as long as
  something works.

**The app finds Cogito Motoris's folder and searches the web on Windows** (2026-12-24)

- `provider/connect.find_motoris` looks in the folders its setup remembers, the usual places
  for checkouts and beside the recent projects, one level down, and runs nothing. What is set
  up joins the servers found on this computer, with «Usar».
- SearXNG's source needed one thing on Windows, the `pwd` module it imports to log a failed
  Valkey connection. The launcher answers it with an empty one, waits on the core's own
  process handle (Windows never reparents a child) and opens no console window.

**Interface text follows application style guides** (asked by the person on 2026-12-24:
"hay muchos textos que no son genericos y se ven generados por la ia"): impersonal Spanish,
infinitives on buttons, one term for each thing («clave de API», «límite de gasto», «modelo
principal»), an error says what happened and what to do, and nothing already on screen is
said again.

**The installed app can install its own components** (found on 2026-12-24 by running the
packaged core on GitHub's machines). The bundle left `ensurepip` out, so `python -m venv`
failed there: since 0.2.0 the search engine, the document memory and the voice only
installed when Cogito ran from its source. The bundle keeps it (2 MB), `core-check.js` makes
a venv with the packaged Python on every system before anything is published, and the
installs write no bytecode into the app's folder.

**Each service as its documentation has it today** (2026-12-24, asked for by the user: "que si
le estemos dando el soporte necesario a las apis"; `provider/responses_api.py`, `effort.py`,
`connect.py`, `errors.py`, `media/direct.py`, `media/speech.py`). What was wrong or missing:
OpenAI's system prompt went in `instructions`, which GPT-6.2 on never caches, and replies went
back reordered and without their `phase`; «Más» on Grok sent its own default and «Sin límite» on
DeepSeek and OpenAI fell short of `max`; Groq got a llama.cpp field and listed its speech models
as models to talk to; prices of xAI, DeepSeek (double at its peak hours) and Groq, and what
OpenRouter and xAI say they charged, were not counted; a wrong xAI key (a 400), credit that ran
out (402, 403, 429 or 400, by service) and a retired model all read as a service that failed.
OpenAI's window is 922,000 because that is the most one request may hold. In media: OpenAI
pictures, xAI pictures, video and speech, and ElevenLabs speech with the person's own voices
(its default ones end on 2026-12-31) came in; one failed look no longer loses a job already
paid for, OpenRouter videos carry an idempotency key, and stopping a Meshy job still in its
queue takes it back. A service that does not tell a key's spending limit is said not to tell
it. All of it is checked against answers copied from the documentation; none with a real key.

**MCP servers have one screen, and nothing it reads runs by itself** (the person, 2026-12-24).
`/mcp` and «Herramientas y permisos» mount the same `renderer/mcp-panel.js`. What is pasted (a
command, an address, an install line of another client or a JSON, one server or several) is
only read (`POST /connections/read`) and shown with the program it would run; it is saved and
started on «Agregar», never on Enter, since a paste may end in one. A server imported from
Claude Code, Claude Desktop, Cursor, Codex, Gemini CLI or the project's `.mcp.json` is copied
switched off. Before, an import started at once, and one from the project was approved for it.
«Quitar» acts at the click and can be undone: the core keeps the table and the sign-in in
memory for a minute (`Connections.restore`). A server that stops by itself is said at once
(`McpPool._ended`, 10 ms to the window); one that ran for a minute is started again, one that
stops sooner waits for «Reintentar», so a broken program is not started in a loop. A pasted
Windows path keeps its backslashes.

**The commands are the twenty-three the person chose** (2026-12-24), in four groups: Sesión
(`/new`, `/rewind`, `/compact`, `/context`, `/usage`, `/btw`), Proyecto (`/plan`, `/build`,
`/research`, `/goal`, `/diff`, `/audit`, `/init`, `/memory`), Multimedia (`/image`, `/video`,
`/3d`, `/audio`, `/voice`) and Configuración (`/model`, `/connect`, `/mcp`, `/doctor`). The
other names still work and are left out of the list. A media command sends the ask to the
model with the place that makes it; with no model chosen for that place, it opens the places.

**The app folds a conversation by what its model's window has left, not at 75%** (the person,
2026-12-24). `context.compact.fold_point` keeps room for one full `read` (6,000 tokens), the
handover (1,720) and a reply (4,096 to the step's limit): 64% of 32,768 tokens, 82% of 131,072,
88% of 200,000, and never past 90%. A window too small for that folds at 75%, or halfway between
Cogito's own part of the request and the window when that part alone passes it (8,192 tokens:
about 87%), where folding at 75% would run on every step and free nothing. The context figure
carries the point (`compact_percent`) and the ring marks it. `chat` and every benchmark still
fold at `compact_at`; setting it by hand keeps that share in the app too. A `/compact` that
would free nothing says so instead of folding.

**A status message stays where it was sent for a model whose requests may only grow**
(`Capabilities.append_only`: OpenAI's reasoning models and the Claude ones that check their
own thinking). The task list used to be sent last and taken out of the next request, which
makes these models drop the reasoning of the step before.

**An MCP server gets what it needs and nothing else** (Model Context Protocol security guide for
local servers, SEP-1024 on showing the command before running it, and OWASP's MCP cheat sheet,
read 2026-12-24). A local server's environment leaves out every variable named like a secret; what
it needs goes in its own `env`. A permission given to a server's tool is kept with a digest of the
tool's description and arguments, and asked again when they change, because a server can change
them after it was allowed.

**The store runs on a third of the memory.** Neo4j weighed more than the whole app. Its Java now
uses the collector for small heaps, only the first compiler, and a heap that starts at 64 MB and
gives back what it does not use (`setup/neo4j.py`, `_ADDED`, with the measurement): 839 to 369 MB
after 1,500 messages, with writes and searches as fast. Only the app's own install; a Neo4j the
person runs keeps its settings.

**LangGraph loads with the first letter of a message, not with the app.** It takes 0.65 s and
38 MB in the core, more than half of it `langsmith`, which LangGraph imports and nothing here
uses; leaving that out saved 14 MB and broke its imports. `POST /sessions/{id}/warm` loads it
once, when the person starts to write, so the first message does not wait and an open app at
rest does not hold it. The window went from 440 to 398 MB at rest.

**The app has a budget, and a change that goes past it does not get in** (the person,
2026-12-24: the machine is for the local model). `python -m cogito.dev.check_budget` starts the
real core: 120 MB with a session open, 165 once what a turn uses is loaded, and none of
LangGraph, LangChain, numpy, onnxruntime, Pillow or bashlex before the first message; the
pre-commit hook runs it. `desktop/packaging/check-budget.mjs` starts the whole app with a
scripted model: ready in 4 s, 8% of a core at rest and 45% while 60 tokens a second are written,
450 and 550 MB, and 200 MB of video memory where `nvidia-smi` tells; the release runs it on the
packaged Linux app. Measured on four cores with no graphics card, where the CPU draws the
window: 1.8 s, 3%, 32%, 398 MB and 477 MB. For scale, terminal harnesses, which draw no window,
held 113 to 397 MB idle and 207 to 683 after 64 turns (leonardcser.github.io/harness-lab,
December 2026). Raise a limit only with the figure that asks for it.

**What `generate` makes is a card in the thread, and it weighs nothing until it is used**
(chosen by the person on 2026-12-24; the canvas is «Archivos generados»). `renderer/made-card.js`
draws a picture, a video, a 3D model or a sound with who made it, the price and what the key has
left. While it is made: the seconds and «Detener», which stops that one and lets the turn go on.
Afterwards: where the file is, and «Regenerar» with its price, which asks no text model
(`GenerateTool.again`) and is told to it with the next message (`Engine.note_made`). A call may
make up to four pictures, one after another: the number they asked for, else one by a paid
model and four to choose from by the local one, unless `path` names the file. Reopened threads draw the same cards from the
call's ``made`` detail.

What was read first: Apple's guidelines for generated content (retry beside the result, a real
measure of progress, plain errors), W3C's media player guide and WCAG 1.4.2 (nothing plays by
itself, the position moves with the keys), WCAG 2.5.7 (turning a model has a button besides
dragging), and C2PA's (the file is kept as the service sent it, with its marks of origin).

What it costs: files are read from disk through `cogito-file:`, in pieces, never copied into the
page as text. A video is its first frame until played; a sound is measured once at 8 kHz; a 3D
model is a picture until touched, one is open at a time and drawn only when it moves; what leaves
the screen is let go. Four cores, no graphics card: 409 MB with nothing made, 477 while a reply is
written, 542 with five pictures on screen, 619 with a 720p video playing (29% of a core), 598
with a 50,000-triangle model open, 576 and 3% with all of it closed. The 3D viewer is 300 lines
of WebGL (`renderer/glb.js`) because three.js 0.188 is 2.1 MB to parse; it does not read Draco,
Meshopt or KTX2 files, and says so.

**The terminal is a second window, not a second agent** (2026-12-25, asked for by the person:
"No olvides la versión cli", "La de computadora"; `core/cogito/terminal/`). `cogito` starts the
same `serve` the desktop app starts, with `COGITO_PARENT_PID` and `COGITO_SURFACE=terminal`, and
talks to it over the loopback API. Roles, permissions, commands, keys, MCP, media and sessions
are therefore the app's code, and a session moves between the two. The surface only leaves out
what needs a window: browser tabs, terminal tabs, the microphone and the speaker (`_windowed`).
`cogito chat` is untouched and its requests are byte-identical: benchmarks run it.

What was read first: the command line guidelines (clig.dev), and the interfaces of Claude Code
(classic and full-screen renderers, `-p`, `--output-format`, `-c`, `-r`), Codex (resume, steer,
an external editor, `exec`) and Hermes (typing before it is ready, a queue while it works). From
them: the answer alone on stdout, distinct exit codes, no key ever in a flag, `NO_COLOR`.

- *Printed, not drawn.* A finished line goes to the terminal's own history and this process
  forgets it, so memory does not grow with the conversation, and scrolling, search and copy
  are the terminal's. A full-screen interface loses those. prompt_toolkit draws the last lines
  only: the line being written, what each role does, the message field.
- *Rejected.* Textual (135 ms and 33 MB to import, full screen) and Ink or Hermes' TUI (Node as
  one more process). rich and Pygments are not used: `markdown.py` styles what models write in
  the terminal's sixteen colors, so its theme decides. httpx is not loaded: `http.client` is.
- *What it costs* (Linux, 2026-12-25): 30 MB beside the core, 125 MB in all with a session open
  against 398 for the app; 6 % of a core for this process while a model writes 40 fragments a
  second; ready to type in 0.2 s, and what is typed before the core is ready is sent when it is.
  `check_budget` fails above 42 MB or above 1 % of a core at rest.
- *Safety.* Escape sequences and bidirectional marks in what a model, a tool or a file name says
  never reach the terminal (`markdown.safe`). An answer to a question is ignored for its first
  0.6 s: the Enter was for the message. A key in a message is caught before it is sent, a pasted
  key is never echoed, and neither enters the history file, which only its owner reads. With
  `-p` nobody can answer, so what asks is refused unless `--auto`.
- *The command.* `/usr/bin/cogito` was the window's program; it is now `resources/bin/cogito`,
  which opens the window with `cogito app` or when run without a terminal. On Windows the
  installer puts it on the person's PATH through the packaged Python (`setup/command.py`): NSIS
  cuts a long PATH short.

**Three roles for every change** (2026-12-24, asked for by the user; `loop/crew.py`). The
Architect reads and closes the plan (`close_plan`), the Implementer writes, the Verifier runs
the plan's checks and audits the turn's git diff against its constraints, then approves it for
a commit or returns the exact failures (twice at most, `roles.toml`'s `returns`; `/goal` asks
for 12). A question is just answered. App only: `chat`, benchmarks and the suite holder send
what they always sent.

- LangGraph orders the roles (the user wants LangGraph and LangChain in Cogito) and never
  touches a model call: the loop, the providers and the prefix cache stay ours. It is loaded
  on a thread at the first session (2.6 s cold) and its LangSmith tracing is off whatever the
  environment says.
- Changing role costs no request: `close_plan`'s result is the handoff, and what a role may
  not do yet is refused, never taken out of the tool list, so the server's prefix lasts.
- The diff is between two git trees (`loop/gitdiff.py`, `Snapshots`) written to a folder of
  ours: it includes what a command wrote, leaves out what was uncommitted before, and nothing
  in the person's repository changes.
- A failing check returns the work with no model call. The Verifier is a subagent that shares
  the cached prefix and sees the plan, the results and the diff, never how the code was made.
- A commit is asked for in a message (the person took its button out, 2026-12-25). The core's
  route for it stays, unused by the app: only the audited files, only if they are still what
  was audited, their identity and hooks, no attribution.
- `config/roles.py`: a model per place. With none chosen every role is the model already
  loaded, which is what one graphics card wants. Two different local models are loaded one
  after the other (`cli._ServedModel.hold`); the Researcher (`delegate`) never causes that, and
  uses the loaded model instead.
- Owed: whether three roles beat one on the user's local model, by the suite.

**The composer's `/` commands** (2026-12-24, names in English at the user's request, their
help in the app's language): `commands-view.js` lists them, `commands.js` draws the list and
the panel, `command-actions.js` says what each does. Answers go in a panel over the message
field, never in the thread, so nothing a command shows is read by the model. `/btw`
(`Engine.aside`) sends the conversation's own bytes with one more message and the same tools,
so a server's prefix cache covers all but the question; it works while a turn runs, since it
only reads the transcript. `/compact` is the ordinary fold, forced. `/context` splits the
window by the loop's own count, scaled to what the service last measured. `/diff` compares
the working tree with the last commit (`loop/gitdiff.py`). A message that is only `/word`
and names nothing is not sent; one that starts with a path is.

**The window, in glass** (2026-12-25, chosen by the user on a prototype; `renderer/aero.css`).
Mac OS 9's platinum as Aero Glass, with less on screen.

- A theme is ten numbers and a background; every other colour is worked out from them with
  relative colour syntax, so contrast is settled once for the light themes and once for the
  dark ones. It took the place of 1,400 lines of hand-written values. The roles' hues are
  neighbours on the wheel and each theme turns them its own way; green, amber and red only
  ever mean done, waiting and failed.
- The glass is a veil over a gradient, never `backdrop-filter`: Chromium redraws that for
  every frame of anything under it. The page of the thread is opaque, because a scroller on a
  solid ground keeps its own layer: with a tenth of the background showing through it,
  drawing a reply took 15 % of a core and not 10 %.
- One line per piece of work, not one row per call (`work-line.js`), as Claude Code, Codex and
  Zed do. It says whose work it was and with which model, since there are five of them.
- The orb's gestures are never the only way (Apple HIG, WCAG 2.2 SC 2.5.7): «Detener» stays,
  Enter opens the steps, and a line under the orb teaches each until it is used.
- Six buttons of the composer went into its «+»; what is on shows as a chip beside the
  message. The model menu and the model chip went into the roles' panel: the model is chosen
  where the role is.
- Words: impersonal, the action on its button, no exclamation marks and no first person
  (GNOME HIG, Apple HIG and Microsoft's Spanish style guide).
- An entrance ends (`backwards`, never `both`): held at its last frame, an animation keeps its
  layer for as long as the element lives. That was four full layers of the window, and one
  more for every message.
- Cost, four cores and no graphics card, before and after: just opened 8.7 % of a core and
  7.7 %, at rest 3.8 % both; while a reply is written, 36.9 % and 36.1 %; memory 399 MB and
  400, then 470 and 463.

Every configuration runs the suite 5x, and a comparison needs all five repeats of every
task in both runs. A run recorded when this rule required three is brought to five by
`bench extend --to 5`. It runs repeats 3 and 4 of every task only where the run's own
header was recorded (its Cogito revision on a clean tree, the same instrument, host,
workspace, sandbox, graph, toolchains, Cogito configuration, Cogito Estella version, model,
seed, prompt time and worker count). **Every three-repeat run that enters a decision is
extended to five, whatever a legacy read of it showed.** `--legacy-repeats` can read such
a run at three, labels the result as not satisfying this section, and exits 3. What it
shows never decides whether a run is extended: extending only the runs whose three-repeat
reading disappointed would choose the sample after seeing it. A run with a dirty git tree
can never be a baseline. `bench compare` still reports the exact McNemar test over the
tasks that agreed with themselves (the statistic this rule replaced), labelled as
secondary information. It no longer decides anything.

---

## 7b. The README

`README.md` is the page a stranger reads first, so it stays short and true.

- **Concise.** What Cogito is, what makes it different, how to install, how to develop.
  No measurement narrative, no history, no roadmap; those live elsewhere.
- **Updated in the same commit as the change that makes it stale.** A feature that lands,
  a default that changes, a command that is renamed: the README moves with it, never in
  a later clean-up. An accepted improvement is not finished until the README says so.
- A rejected change never reaches the README. Only what shipped is described.

---

## 8. Commands

```bash
uv run cogito doctor                        # check the GPU, Neo4j, Estella, Motoris
uv run cogito setup                         # first-run provisioning, real sizes shown
uv run cogito models list                   # the selectable catalog, grouped by origin
uv run cogito                               # a session in this terminal
uv run cogito chat --model <id>             # the core alone, as benchmarks run it
uv run python -m cogito.dev.check_layers    # imports flow downwards only
uv run python -m cogito.dev.check_tree      # nothing tracked outside the folder map
uv run python -m cogito.setup.catalog       # the component catalog a release may ship
python3 desktop/packaging/bundle-core.py linux-x64   # the bundled core for one target,
                                                     # before electron-builder

cd desktop && npm start                     # the app against the loopback core
```

Install the hook once per clone:

```bash
git config core.hooksPath .githooks
```

Benchmarks and tests run from `../cogito-lab`.
