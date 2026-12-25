# Cogito

A coding agent with full control of the machine: the terminal, the files, the web, the
browser and the desktop. It has a Python core and an Electron desktop app.

It runs on [Cogito Motoris](https://github.com/DeliVali/cogito-motoris), a local engine,
and on the Claude API. Any OpenAI compatible host works too.

The bet is that **the harness beats the model**: tools built well enough that a modest
local model does good work. Every harness change is kept or reverted by a measurement.
[CONTRIBUTING.md](CONTRIBUTING.md) has the rules and the record.

## What the agent does

### Memory

- The transcript, the tool calls and the session history are stored in a Neo4j graph. When
  the context window fills, old turns leave the window and stay in the graph. The Neo4j
  Cogito installs runs with a 512 MB heap and a 256 MB page cache.
- The exact values a tool printed (hashes, identifiers, paths) are carried across that
  fold as written, never paraphrased.
- After a fold, the app looks up what your message refers to in the part that left the
  window and puts it back in front of the model before it replies.
- [Cogito Estella](https://github.com/DeliVali/cogito-estella) finds the sentences that
  answer a question about your notes, a page or the conversation, in whatever language you
  ask, without spending model tokens.
- A message too large for the model is saved whole. The model gets its beginning, its end
  and the path to read the rest.

### Safety

- A deletion waits for your approval, and the card says whether it goes to the trash or
  cannot be undone. `cogito undo` restores what went to the trash.
- In the app, deleting files inside the project folder is not asked about when they go to
  the trash. The folder itself, anything outside it and anything permanent still ask.
- Operating system files, your keys and the session's own record are refused, not asked.
- In the app, installing or upgrading system packages needs your approval.
- «Automático», under the message, answers these questions for you, permanent deletions
  included. What is refused stays refused, and adding an MCP server is still asked.
- «Plan», beside it, has the model read and propose a plan without changing anything. «Hacer
  el plan» carries it out.
- Your own rules go in `config.toml` (app only). `[permissions] deny` refuses calls, and
  `[[hooks]]` runs a command of yours before or after a tool call, with the same input and
  exit codes as Claude Code's hooks:

  ```toml
  [permissions]
  deny = ["shell(git push*)", "read(.env)"]

  [[hooks]]
  event = "PostToolUse"          # or PreToolUse, which can refuse the call with exit 2
  matcher = "Edit|Write"
  command = "jq -r .tool_input.file_path | xargs ruff format -q"
  ```

### Editing and checking

- When the model finishes after changing source, the harness compiles or typechecks what
  changed and sends the errors back.
- In the app it then runs the project's own tests, and the model fixes what its change broke
  before the turn ends. It finds the tests of Python, Node, Go, Rust, Java, PHP and Ruby
  projects, or a `make test`, and installs nothing. «Pruebas», under the message, turns this
  off. For another command, or a longer limit than two minutes, in `config.toml`:

  ```toml
  [tests]
  timeout = 300

  [tests.commands]
  "~/code/app" = "make check"    # "" runs nothing for that project
  ```

- Placeholder edits such as `// ... existing code ...` are refused before anything is
  written. Files keep their own line endings.
- A tool call cut off by the output limit is refused, never run.

### The web

- `web_search` and `web_fetch` need no key and no setup. In the app they are on for every
  model.
- The app downloads its own search engine (SearXNG, listening only on this machine),
  starts it at the first web search, and rotates through thirteen engines, four per search. Tavily, Firecrawl and DuckDuckGo
  answer when it cannot.
- A search reads its top two results and adds the passages that answer the query. The same
  search within six hours reuses its results.
- `web_fetch` reads any address, local ones included, and returns only the part that
  answers what was asked.
- When a local model states a value that nothing it retrieved holds, the app sends the
  answer back once to check it.

### The browser, the screen and the terminal (app only)

- `browser` opens pages in tabs beside «Hilo», on the app's own Chromium. The model uses a
  page by its elements, several actions per call, and can read its text, HTML, scripts,
  network, console and storage, or run JavaScript in it. Each session has its own tabs:
  another session's model cannot see them, and they close with their session.
- `computer` takes screenshots and uses the mouse and keyboard through the desktop's
  portals, which ask once. It runs several actions per call and opens programs by name.
  Linux only.
- Terminal tabs sit beside «Hilo». When the model needs something only you can do, such as
  a `sudo` command, it asks with the exact line, runs it in a tab where you type the
  password, and reads what it printed. A shell block in a reply has a ▶ that runs it there.

### Artifacts (app only)

- `artifact` publishes a page the model writes, HTML with its CSS, JS and images or an
  SVG, into the project's own folder of them (`.cogito/pages/`). Each project keeps its
  own. Every publish is a new version, and a small change goes as an edit instead of the
  whole page again.
- The «Artefactos» tab beside «Hilo» lists them. Each page opens in a process of its own,
  with its own storage, no access to the app, and the network limited to a few script CDNs.
- «Compartir» serves a page on your local network at a private link with a QR code until
  you stop it. «Exportar» saves it as one self-contained `.html` file.
- «Internet» shares it through a Cloudflare Quick Tunnel for an hour or a day, after Cogito
  downloads `cloudflared` on your yes. Visitors get the version you saw, framed under a
  banner, with its JavaScript unless you untick it (never for a page that reaches for WebRTC
  or the clipboard); a page with a password field is not shared, and secrets found in it are
  shown before the link exists. Links stop when Cogito closes or the project changes.
  Cloudflare can see what passes through it.

### Music with LMMS (app only)

- `lmms` writes notes as an [LMMS](https://lmms.io) project you open in LMMS to hear,
  see in the piano roll and edit. It reads back what you changed, keeps what it was not
  asked to touch, and renders the song to an audio file. Install LMMS yourself; Cogito
  does not ship it.
- A track can use any of LMMS's presets across its twelve synths, or a sound the model
  designs: oscillators, envelope, filter and LFO. A render says when the mix clips.
- A track can play an audio file as an instrument, cut it into slices to reorder, or
  place it as clips on the timeline, from your files or LMMS's sample library.
- Tracks and the whole song take effects (reverb, delay, eq, compressor, distortion and
  more), and values move over time: a filter that opens, a fade, a tempo change.
- The LADSPA effect plugins on your machine are found by themselves and used by name,
  with their own controls; one you install later is found too.
- A guide for each of 22 genres (tempo, chords, drum pattern, sounds, form) is read
  before writing in one, and a built-in skill sets the order of work: style, sounds,
  sections, check, render, ask.
- `lmms` also checks what it wrote: the key and chords its notes add up to, and what
  looks wrong (a miscounted bar, a bass note outside the chord, clashing notes, an
  instrument out of its range). Given a reference recording, it says when the piece is
  too close to it.
- `study_song` measures a recording you give it (tempo, key, chords, sections, drum
  pattern) so the model can write a new piece in that style. It returns no melody, and
  its values are estimates. It needs ffmpeg.

### Music with FL Studio (app only)

- `flstudio` writes and changes [FL Studio](https://www.image-line.com/fl-studio/)
  projects: channels (FL Studio's own drums, samples, synths and presets, or your files),
  patterns' notes, and where each pattern sits on the playlist. It reads back what you
  changed, keeps what it was not asked to touch, checks its notes as `lmms` does, and has
  FL Studio open or render the project.
- `fl_plugins` lists FL Studio's plugins and installs open-source ones (VST3, CLAP) from
  the Open Audio Stack registry after checking each download's SHA-256. It asks you
  before every install, in automatic mode too, and never runs an installer.
- `fl_live` works on the project you have open in FL Studio, while it runs: it reads
  tempo, patterns, channels and the mixer, and changes volumes, pans, mutes, routing,
  the mixer's equalizer and sends, step patterns, plugin parameters, names, markers and
  the transport. You hear each change at once and FL Studio's undo takes it back. It
  asks you once per conversation. New channels, piano roll notes and playlist clips go
  through `flstudio` and the file; the two work on the same project. So far it works
  with FL Studio under Wine on Linux, and it never saves from a trial copy, whose saved
  projects do not open again until FL Studio is registered.
- FL Studio is found where it is installed: on Windows, on macOS, and on Linux inside a
  Wine prefix. Install it yourself; Cogito does not ship it.

### Video with OpenShot (app only)

- `video` edits video in an `.osp` project you open in
  [OpenShot](https://www.openshot.org) and keep editing: it places and trims clips, adds
  titles, fades, effects, speed changes and music, and exports the result. It works
  through OpenShot's own command line, so it needs OpenShot 4.1 or newer.
- The model cannot watch video, so the tool gives it the timeline as text, frames with
  their times on one image, and, with ffmpeg installed, where a file's picture cuts and
  where it is silent. One step takes stretches out of the timeline and closes the gaps.
- Each change is one undo step. A step OpenShot refuses changes nothing, and the tool
  says which step it was.
- It works in two ways, and picks by itself. With no window, each call opens the project
  file, changes it and saves it. While you have the project open in OpenShot, it works
  there, live: you watch each change and undo it with Ctrl+Z, and the model is shown what
  you changed before it edits again.
- It writes inside the project only, an export never replaces a file the project uses,
  and your own OpenShot settings and recent projects are left as they are. OpenShot is
  found on PATH, as an AppImage or a Flatpak, and in the usual Windows and macOS folders.
  Install it yourself; Cogito does not ship it.

A tool built on a program of yours (LMMS, FL Studio, OpenShot, ffmpeg, Blender, Godot) is there
only where that program is installed, for `video` OpenShot 4.1 or newer. `cogito doctor`
lists which were found.

### Pixel art with Aseprite (app only)

- `aseprite` makes and edits sprites as `.aseprite` files, through your own
  [Aseprite](https://www.aseprite.org): the tool appears when Cogito finds it, on PATH
  or in a Steam library. Cogito does not ship it.
- The model writes pixels as rows of text, one symbol a pixel, and draws with
  operations: lines, shapes, fills, outlines, moves. It gets back the rows and an
  enlarged image. Layers, frames, tags, durations, slices, palettes, canvas and colour
  mode are operations too, and so are Aseprite's own filters, by name.
- It exports PNG, GIF, WebP, or a sprite sheet with its JSON, and runs Lua against
  Aseprite's API for whatever the operations do not cover.
- Aseprite runs without its window and, on Linux, sandboxed: it can write one folder and
  nothing else. Cogito moves the result into your project, and `cogito undo` restores
  what was there.
- With Cogito's extension in Aseprite (installed on your yes), a sprite open in your
  window is drawn there as the model works, and one Ctrl+Z undoes each change. After
  Cogito updates the extension, restart Aseprite: an older one is not drawn on as the
  model works (it shows a change once it reloads the file, with no Ctrl+Z for it), and
  Cogito says so.
- Operations make and grow the canvas up to 2048 pixels a side.
- A built-in skill sets the order of work: size and palette, silhouette, colour, look at
  the result, animate by copying frames, export.

### 3D models with Blender (app only)

- `blender` builds and changes 3D models in a `.blend` file you open in
  [Blender](https://www.blender.org): the model writes Python for Blender, and each call
  runs it in a Blender with no window and saves the file. A script that fails leaves the
  `.blend` as it was (files it wrote elsewhere stay), and its error names what exists in
  your Blender version.
- After every change the tool measures each part and says which ones touch nothing and
  how far to move them. The thread shows a picture of what was built, and the model can
  ask for one too.
- It renders the scene and imports and exports glTF, FBX, OBJ, STL, PLY, USD and Alembic.
- It works in two ways, and picks by itself. With no window, each call changes the file.
  On Linux, where bubblewrap works and Blender is not a Flatpak, it can write only inside
  the project and its own job and shader folders, and has no network; otherwise it runs
  without that sandbox and the result says so. A check of the script refuses plain file
  deletions and program starts: it catches mistakes, it is not a boundary. Once it has
  opened the file in your Blender, it works there, live: you watch each change and undo
  it with Ctrl+Z, a script that fails is undone, the model reads what you selected and
  can look at your viewport, and the window saves the file.
- `generate` makes a coloured mesh from a picture of one object (a character, an animal,
  a plant: what code builds badly) with [TRELLIS](https://github.com/microsoft/TRELLIS)
  on your NVIDIA graphics card, and imports it standing on the ground. It takes about
  half a minute. The generator is a 9 GB download (13 GB on disk) the app offers the
  first time it is needed and installs only when you say yes; Linux x64 only. A Cogito
  Motoris the app started unloads its model while it runs and loads it again with your
  next message. When something else holds the card, it says what.
- Blender is found on PATH, as a Flatpak, in Steam, and in the usual Windows and macOS
  folders. Install it yourself; Cogito does not ship it.

### Games with Godot (app only)

- `godot` makes, tests and exports games with your [Godot 4](https://godotengine.org). The
  model writes the scripts and scenes as files; the tool runs Godot on them.
- It plays what it makes. A run has no window and no real clock: it sends the keys, clicks
  or input actions the model asks for, and says what went wrong with its file and line, what
  the game printed, and where every node ended with the values of its script. Three seconds
  of a small game take about a third of one.
- It can look at the game too, with pictures at the seconds it chooses. That opens a window
  for a moment.
- It reads the class reference of the Godot you have, so Godot 3 names are caught.
- It exports for Linux, Windows, macOS and the web. Godot needs its export templates for
  that, which you install once from its editor (about 1.3 GB); the tool says so when they
  are missing.
- On Linux, where bubblewrap works and Godot is not a Flatpak, a game the model runs can
  write only inside its project and has no network, and its saves are kept apart from
  yours. Elsewhere Cogito asks once a session before it runs one. It always asks before it
  opens the game for you to play.
- Godot is found on PATH, as a Flatpak, in Steam, in the usual folders, and where people
  unpack it (Downloads, Applications). `COGITO_GODOT` names another. Install it yourself;
  Cogito does not ship it.

### Long work (app only)

- A turn has no time or step limit. It ends when the model answers, when it loops, or when
  you press «Detener».
- A message sent while a turn runs joins that turn at its next step.
- The model keeps a task list (`todo`) you see in the thread. A turn that would end with
  items open goes back to them once.
- The model can hand a question to a subagent (`delegate`), which works in a context of
  its own and returns only its findings. Up to three run at once. The row opens onto the
  calls the subagent makes, and one that reaches its step limit reports what it found. A
  writer subagent changes a copy of the project in a sandbox and returns a patch.
- Web pages, searches of the project and read-only MCP calls asked for in one reply run at
  the same time.
- A dev server is left running in the background, and the model is told its PID and port.
  A download or build that outlives its timeout moves to the background too, and the model
  is told when it ends.
- Before each tool call the model says in one short line what the call is for.

### MCP servers and skills

- Add a server under `[mcp.servers.NAME]` in `config.toml`, or in the app's Conexiones
  form: a command, an address, a `docker run` line, another client's install line
  (`claude mcp add …`, `codex mcp add …`, `gemini mcp add …`) or its JSON.
- «Importar…» copies the servers Claude Code, Claude Desktop, Cursor, Codex or Gemini CLI
  already have, and a project's `.mcp.json`. They arrive switched off.
- A server on your computer does not see the keys in your environment. If a tool's
  description or arguments change after you allowed it, Cogito asks again.
- Remote servers sign in with OAuth from the app.
- The model can add a server itself when you ask (`mcp_add`). You approve every time.
- A server can carry hundreds of tools. The model is shown the few that fit the message
  and finds the rest with `mcp_find`.
- A tool that may change something asks first.
- Agent Skills live in `~/.cogito/skills` or a project's `.cogito/skills`, one folder each
  with its `SKILL.md`. `.agents/skills` and `.claude/skills` are read too. A skill loads
  when a message matches it, when the model asks, or when you pick it with «/».
- Two skills ship with Cogito: one adds servers and skills, the other finds and removes
  dead code.

### Models

- Local and API models share one list, `models.toml`.
- An entry with `serve = "motoris"` is started, watched and stopped by Cogito. In the app,
  one that dies is started again and the request is asked again. Motoris is a fork of
  [Strata](https://github.com/Niko1221/Strata) that places the weights across VRAM, RAM and
  SSD, so a model larger than the GPU still runs.
- Claude goes through the official SDK with prompt caching. When the app starts it adds
  the newest Claude model of each family your key can reach.
- A bolt in the composer sets how much the model thinks: a thinking budget on Motoris, the
  effort level on Claude.
- A PNG, JPEG, GIF or WebP you attach goes to the model as an image when the model can see
  one. A model that cannot is told what was attached.
- Cogito estimates what an API model spends today and this month, and pauses before the
  next request when you reach the budget you set.
- When a provider gives a `retry-after` of an hour or less, the turn resumes at that time.
- If the internet drops in the middle of the work, Cogito waits and goes on by itself when it
  comes back, for up to six hours.
- Cogito can talk to you and listen, if you turn it on in the place «Voz». The voice that runs
  on your computer is a 159 MB download with ten voices; it needs no key, no internet and no
  graphics card. Listening is another 518 MB, and what you say never leaves the computer.

## The desktop app

- The first launch has three steps: a theme and, if you like, your name; a model, either one
  found on your computer (Ollama, LM Studio, llama.cpp, or a Cogito Motoris folder already
  set up) or one key from OpenRouter, Claude, OpenAI, xAI, DeepSeek or Groq, whose service is
  recognized; and the project to open. What Cogito works better with installs while you
  work. The key is stored in a file only you can read.
- Every change goes through three roles: the Architect closes a plan, the Implementer writes
  the code, and the Verifier runs the checks and audits the diff. The message bar shows the
  five of them; pressing one chooses its model, local or API.
- Images, video, 3D models, music and sound effects, and voice each have a model of their own
  in the same list, from OpenRouter, OpenAI, xAI, Tripo, Meshy or ElevenLabs with your key, or from a
  server on your computer. Cogito generates up to the spending limit of your key without
  asking, with the price and what is left in view; a key with no limit is warned about and
  asked once. A voice can be heard before you choose it.
- What it makes appears in the conversation: pictures, video and sound you can play, and 3D
  models you can turn, with the model, the price and where the file is. «Detener» stops one,
  and «Regenerar» makes another version at the price it shows. A paid model makes one picture;
  the model on your computer makes four to choose from.
- `/` in the message opens the commands: `/new`, `/rewind`, `/compact`, `/context`, `/usage`
  and `/btw` (a side question that stays out of the conversation); `/plan`, `/build`,
  `/research`, `/goal`, `/diff`, `/audit`, `/init` and `/memory`; `/image`, `/video`, `/3d`,
  `/audio` and `/voice`; `/model`, `/connect`, `/mcp` and `/doctor`; and the project's skills.
  `/roles`, `/permissions`, `/export` and `/help` work too. A key pasted into a message is held back and never sent to a model.
- A project is a folder with its sessions. Each session is its own conversation, listed
  in the sidebar with what it is doing (working, waiting for you, finished, failed).
  Several can work at once, in one project or several: switching project leaves the other
  one's busy sessions running, listed under «Otros proyectos»; one that waits for an
  answer shows its question again when you open it. Opening a project brings
  back its latest session. Sessions
  are titled by their first message, can be renamed, archived or deleted, one or several at
  once (Ctrl or Shift and a click). A deletion can be undone for eight seconds; after that
  nothing of the session is kept.
  «Nueva sesión» (Ctrl+N) starts one; Ctrl+Tab and Ctrl+Shift+Tab step between them.
- The answer streams as the model writes it, with its Markdown rendered. What a turn does
  stays in one line («Desarrollo modificó 3 archivos», with the model that did it), which opens
  to show the plan, every call and the verdict.
- The orb follows the work: its color is the role's, and it moves with the words and the
  tools. Click it to open the steps, hold it to stop.
- Pick any of your messages to rewind: the conversation and the files the agent changed
  after it go back to that point.
- The sidebar's «Archivos» tab (Ctrl+Shift+E) lists the project's folder with git's marks
  and opens code, Markdown, images, PDFs and tables in a viewer. Files dropped or pasted on
  the window attach to the message. PDF, Word, Excel, PowerPoint and OpenDocument files
  reach the model as text.
- Switching the Architect's model keeps the conversation.
- Closing the window hides it in the tray. A core that crashes restarts with the same
  project and every session that was open, of any project.
- Cogito Estella and the search engine are downloaded by the app, each checked against a
  pinned SHA-256.
- Updates wait until the agent is idle and are checked against Cogito's own Ed25519
  signature before they install.
- «Configuración» → «Apariencia» sets one of eight glass themes (Platino, Cielo, Aqua, Pradera,
  Cristal, Grafito, Aurora and Laguna), or a day and a night theme that follow the desktop; the
  interface and code fonts (seven bundled, or any installed on Linux); the size; and whether
  a turn's work starts folded.

The app's interface is in Spanish.

## In a terminal

`cogito` in a project's folder opens the same agent without the window: the three roles, the
`/` commands, permissions, MCP servers, keys and sessions are the app's own, and a session
started in one opens in the other.

```bash
cogito                               # a new session here
cogito "fix the failing test"        # with a first message
cogito -c                            # go on with the latest session; -r to choose one
git diff | cogito -p "review this"   # one answer on stdout, for scripts
cogito app                           # the window
```

- The conversation is the terminal's own text: its scrolling, search and copy work, also over
  ssh and in tmux. Only the message field and the line that says what each role is doing move.
- A message sent while it works goes into the running task. Esc stops it, Shift+Tab switches
  between normal, automatic and plan, `@` attaches a file, `!` runs a command of your own,
  Ctrl+O opens the last result whole and Ctrl+G writes the message in your editor.
- With `-p` the answer goes to stdout and the rest to stderr; `--output-format json` or
  `stream-json` for programs. What needs permission is refused, and said, unless `--auto`.
- It takes about a third of the window's memory. The browser, the terminal tabs, artifacts'
  viewer and talking by voice stay in the window.

The .deb and the Windows installer add the command; open a new terminal after installing. On
macOS, link it once:
`sudo ln -sf /Applications/COGITO.app/Contents/Resources/bin/cogito /usr/local/bin/cogito`.
The AppImage has no command.

## Install

Get it from [Releases](../../releases). Each installer carries its own Python, ripgrep and
fd; the app updates itself, and the .deb updates with the rest of the system.

- **Linux**: the `.deb` on Ubuntu, Debian and Mint, the `.AppImage` elsewhere. x86-64 only.
- **Windows**: `COGITO-Setup-….exe`. It has no publisher's certificate, so SmartScreen may
  ask: «More info», then «Run anyway». It needs [Git for Windows](https://git-scm.com/download/win).
- **macOS**: the `.dmg`, `arm64` for Apple silicon and `x64` for Intel. It is not signed with
  an Apple Developer ID: open it once, then allow it under System Settings → Privacy &
  Security → «Open Anyway» ([Apple's steps](https://support.apple.com/102445)).

To run it from source you need Python 3.12 or 3.13, [uv](https://docs.astral.sh/uv/),
Node.js, [ripgrep](https://github.com/BurntSushi/ripgrep) and
[fd](https://github.com/sharkdp/fd). The context graph (Neo4j, with a Java of its own) is
installed from the app: «Instalar almacén de contexto», in its bar, or `cogito setup neo4j`.

```bash
git clone https://github.com/DeliVali/Cogito.git
cd Cogito
uv sync
uv run cogito setup neo4j     # the context graph, 321 MB; the app offers it too
cd desktop && npm install && npm start
```

Linux is where Cogito is developed and tested. On Windows the agent's shell is Git Bash.
The Windows and macOS installers are installed and driven on GitHub's machines (a turn, the context store, a rewind), not yet on
a desk.

## Development

```bash
uv run cogito doctor          # the GPU, Neo4j, Estella, the sandbox and each Motoris entry
uv run cogito models list     # the model catalog
uv run cogito                 # a session in this terminal
uv run cogito chat            # the core alone, as benchmarks run it
uv run cogito undo            # list what the agent sent to the trash, or restore it
uv run python -m cogito.dev.check_layers
uv run python -m cogito.dev.check_tree
```

Tests, benchmarks and measurements live in a separate repository, `cogito-lab`.
[CONTRIBUTING.md](CONTRIBUTING.md) explains the layers, the folder map and how a change is
accepted.

## License

Apache-2.0. The app downloads and runs SearXNG (AGPL-3.0-or-later) as a separate program;
see [docs/licenses.md](docs/licenses.md).
