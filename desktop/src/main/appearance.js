'use strict';

/**
 * Diseño, in «Herramientas y permisos»: the theme, whether it follows the desktop, the two
 * fonts, the size and the glass.
 *
 * Eight themes, each light or dark (`THEMES`). Platino and Grafito are the platinum look
 * the app had as «Claro» and «Oscuro»; the other six are Frutiger Aero themes drawn by
 * themes.css over that base. Electron's `nativeTheme.themeSource` gets the theme's nature
 * ('light' or 'dark'), which drives every stylesheet's `prefers-color-scheme` blocks, native
 * controls and the tray (Electron 44 `native-theme.md`). Following the desktop sets it to
 * 'system' and picks the day or night theme from `shouldUseDarkColors`, again on each
 * desktop change. The page gets the theme id as `data-theme` (renderer/theme.js), so only
 * the app's own document is themed: gallery pages and browser tabs see the nature alone, as
 * they did before.
 *
 * The size is the main window's zoom factor: the stylesheets write their sizes in px, and a
 * zoom scales all of them, the terminal included. Fonts are the bundled ones (fonts.css) and,
 * on Linux, the families fontconfig lists; a name reaches CSS only after `fontName` accepts it.
 *
 * Kept in a small JSON file under `userData`, written the way `window-state.js` writes its
 * own, and applied before the first window exists, so a dark start never shows the light
 * ground first. A window's `backgroundColor`, which paints it until the page draws, is the
 * ground of the theme in use (`--window` in styles.css and themes.css), and changes with it.
 */

const fs = require('node:fs');
const path = require('node:path');
const childProcess = require('node:child_process');

const FILE_NAME = 'appearance.json';

/** Every theme, in the order «Diseño» shows them. `window` is the page's `--window`. The
 * renderer keeps the same table (renderer/appearance.js); a lab test checks they match. */
const THEMES = Object.freeze([
  Object.freeze({ id: 'platino', name: 'Platino', nature: 'light', window: '#d6dce6' }),
  Object.freeze({ id: 'cielo', name: 'Cielo', nature: 'light', window: '#c7e9ff' }),
  Object.freeze({ id: 'aqua', name: 'Aqua', nature: 'light', window: '#95dbf3' }),
  Object.freeze({ id: 'pradera', name: 'Pradera', nature: 'light', window: '#e2f5ff' }),
  Object.freeze({ id: 'cristal', name: 'Cristal', nature: 'light', window: '#e9eff6' }),
  Object.freeze({ id: 'grafito', name: 'Grafito', nature: 'dark', window: '#2b313c' }),
  Object.freeze({ id: 'aurora', name: 'Aurora', nature: 'dark', window: '#0b2547' }),
  Object.freeze({ id: 'laguna', name: 'Laguna', nature: 'dark', window: '#053a33' }),
]);
const BY_ID = new Map(THEMES.map((theme) => [theme.id, theme]));

/** The fonts fonts.css bundles: the interface's, then the code's. */
const BUNDLED_FONTS = Object.freeze([
  'Open Sans',
  'Nunito Sans',
  'Hind',
  'Varela Round',
  'Atkinson Hyperlegible Next',
  'Figtree',
  'Inter',
]);
const BUNDLED_MONO = Object.freeze(['IBM Plex Mono']);

/** «Tamaño», as a percentage of the page's own size. */
const SIZES = Object.freeze([90, 100, 110, 125]);

/** What a first start, or a file that cannot be read, gets: Platino by day and Grafito by
 * night, as «Sistema» did before. */
const DEFAULTS = Object.freeze({
  theme: 'platino',
  follow: true,
  day: 'platino',
  night: 'grafito',
  font: 'Open Sans',
  mono: 'IBM Plex Mono',
  size: 100,
  glass: true,
});
const KEYS = Object.keys(DEFAULTS);

/** The page's ground in the first app (`--window`), light and dark. */
const BACKGROUND = { light: BY_ID.get('platino').window, dark: BY_ID.get('grafito').window };

/** The theme for an id, or null. */
function themeById(id) {
  return (typeof id === 'string' && BY_ID.get(id)) || null;
}

/**
 * A font family name that may be written into CSS: no quotes, semicolons, braces,
 * backslashes, angle brackets or control characters, so it cannot close the quoted name it is
 * put in. Null for anything else.
 */
function fontName(value) {
  if (typeof value !== 'string') return null;
  const name = value.trim();
  if (!name || name.length > 100) return null;
  // eslint-disable-next-line no-control-regex
  if (/["';{}\\<>\u0000-\u001f\u007f-\u009f\u2028\u2029]/.test(name)) return null;
  return name;
}

/**
 * A stored or asked-for state, made whole: every key present and valid. The first app's
 * `{theme: 'light' | 'dark' | 'system'}` maps to Platino, Grafito, or Platino by day and
 * Grafito by night.
 */
function normalize(value) {
  const input = value && typeof value === 'object' ? value : {};
  const legacy = { light: { theme: 'platino', follow: false }, dark: { theme: 'grafito', follow: false }, system: { theme: 'platino', follow: true } };
  // Own keys only: a damaged file's 'constructor' would find Object.prototype's.
  const old = typeof input.theme === 'string' && Object.hasOwn(legacy, input.theme) ? legacy[input.theme] : null;
  const theme = old ? old.theme : themeById(input.theme) ? input.theme : DEFAULTS.theme;
  let follow;
  if (typeof input.follow === 'boolean') follow = input.follow;
  else if (old) follow = old.follow;
  // A file that names a theme but not whether to follow means that theme.
  else follow = themeById(input.theme) ? false : DEFAULTS.follow;
  const day = themeById(input.day) && themeById(input.day).nature === 'light' ? input.day : DEFAULTS.day;
  const night = themeById(input.night) && themeById(input.night).nature === 'dark' ? input.night : DEFAULTS.night;
  return {
    theme,
    follow,
    day,
    night,
    font: fontName(input.font) || DEFAULTS.font,
    mono: fontName(input.mono) || DEFAULTS.mono,
    size: SIZES.includes(input.size) ? input.size : DEFAULTS.size,
    glass: typeof input.glass === 'boolean' ? input.glass : DEFAULTS.glass,
  };
}

/** The theme in use: the chosen one, or the day or night one while following the desktop. */
function effectiveTheme(state, systemDark) {
  if (!state.follow) return state.theme;
  return systemDark ? state.night : state.day;
}

/** What `nativeTheme.themeSource` gets for a state. */
function themeSourceFor(state) {
  return state.follow ? 'system' : themeById(state.theme).nature;
}

/** The state `setup` applied, read by the windows that open later (the toasts). */
let applied = null;

/** The saved state in use, or null before `setup`. */
function current() {
  return applied ? applied() : null;
}

/** The colour a window paints before its page draws, for the theme in use now. Before
 * `setup`, the light or dark platinum ground, as `nativeTheme` says. */
function backgroundFor(nativeTheme, state = current()) {
  const dark = Boolean(nativeTheme && nativeTheme.shouldUseDarkColors);
  if (!state) return dark ? BACKGROUND.dark : BACKGROUND.light;
  const theme = themeById(effectiveTheme(state, dark));
  return theme ? theme.window : dark ? BACKGROUND.dark : BACKGROUND.light;
}

/**
 * What a page of the app needs before it draws, for its URL's query: the theme in use, the
 * glass and the two fonts. renderer/theme.js and toast.js read it at once, so the page does
 * not show the base theme until `appearance:get` answers.
 */
function pageQuery(nativeTheme, state = current()) {
  const saved = state || normalize(null);
  const dark = Boolean(nativeTheme && nativeTheme.shouldUseDarkColors);
  return {
    appearance: JSON.stringify({
      effective: effectiveTheme(saved, dark),
      glass: saved.glass,
      font: saved.font,
      mono: saved.mono,
    }),
  };
}

/** The same state as a command-line switch for the main window's preload
 * (`webPreferences.additionalArguments`), which hands it to renderer/theme.js as
 * `appearance.initial`. The main page's URL stays bare: the QA rig and the e2e runners find
 * the window by `renderer/index.html` at the end of its URL. */
const PAGE_ARGUMENT = '--cogito-appearance=';

function pageArgument(nativeTheme, state = current()) {
  return PAGE_ARGUMENT + pageQuery(nativeTheme, state).appearance;
}

/** The main window's zoom factor for a size. */
function zoomFactor(size) {
  return (SIZES.includes(size) ? size : DEFAULTS.size) / 100;
}

/**
 * The JSON file, `{theme, follow, day, night, font, mono, size, glass}`. A missing,
 * unreadable or corrupt file reads as the defaults, never as an error. A write goes to a
 * temporary file renamed over the old one, as in window-state.js, so a crash mid-write cannot
 * leave half a file.
 */
function createStore(file, { fsImpl = fs, log = () => {} } = {}) {
  return {
    file,
    read() {
      try {
        return normalize(JSON.parse(fsImpl.readFileSync(file, 'utf8')));
      } catch {
        return normalize(null);
      }
    },
    write(state) {
      const temporary = `${file}.${process.pid}.tmp`;
      try {
        fsImpl.mkdirSync(path.dirname(file), { recursive: true });
        fsImpl.writeFileSync(temporary, `${JSON.stringify(normalize(state))}\n`, 'utf8');
        fsImpl.renameSync(temporary, file);
        return true;
      } catch (error) {
        log(`appearance not saved: ${error.message}`);
        try {
          fsImpl.rmSync(temporary, { force: true });
        } catch {
          // Nothing more to do; the old file, if any, is untouched.
        }
        return false;
      }
    },
  };
}

/** fontconfig's family names, one per line, as `fc-list : family` prints them: the first
 * name of each line (the rest are the same face's style names), without the bitmap fonts'
 * file names (`cursor.pcf`) or any name `fontName` refuses; sorted, each once. fontconfig
 * escapes '-', ':', ',' and '\' inside a name with a backslash («Goha\-Tibeb Zemen»), so a
 * line splits only at a bare comma and the name is unescaped. */
function parseFamilies(text) {
  const names = new Set();
  for (const line of String(text || '').split('\n')) {
    const first = line.split(/(?<!\\),/)[0].replace(/\\([-:,\\])/g, '$1');
    const name = fontName(first);
    if (!name || /\.(pcf|bdf|pfa|pfb)(\.gz)?$/i.test(name) || name.startsWith('.')) continue;
    names.add(name);
  }
  return [...names].sort((a, b) => a.localeCompare(b, 'en', { sensitivity: 'base' }));
}

/**
 * The fonts «Diseño» offers: `{bundled, bundledMono, installed, installedMono}`. The installed
 * ones come from fontconfig on Linux and are read once per run; elsewhere, or when `fc-list`
 * is missing or fails, they are empty and the bundled ones remain.
 */
function createFontLister({ platform = process.platform, execFile = childProcess.execFile, log = () => {} } = {}) {
  let listing = null;
  const run = (args) =>
    new Promise((resolve) => {
      try {
        execFile('fc-list', args, { timeout: 5000, maxBuffer: 4 * 1024 * 1024, encoding: 'utf8' }, (error, stdout) => {
          if (error) {
            log(`fc-list ${args.join(' ')}: ${error.message}`);
            resolve([]);
          } else resolve(parseFamilies(stdout));
        });
      } catch (error) {
        log(`fc-list: ${error.message}`);
        resolve([]);
      }
    });
  return function fonts() {
    if (!listing) {
      const installed = platform === 'linux' ? Promise.all([run([':', 'family']), run([':spacing=mono', 'family'])]) : Promise.resolve([[], []]);
      listing = installed.then(([all, mono]) => ({
        bundled: [...BUNDLED_FONTS],
        bundledMono: [...BUNDLED_MONO],
        installed: all.filter((name) => !BUNDLED_FONTS.includes(name)),
        installedMono: mono.filter((name) => !BUNDLED_MONO.includes(name)),
      }));
    }
    return listing;
  };
}

/** The pre-themes `appearance:set` argument: 'light', 'dark' or 'system'. */
const LEGACY_SET = { light: { theme: 'platino', follow: false }, dark: { theme: 'grafito', follow: false }, system: { follow: true } };

/**
 * A change asked for by the page, checked key by key against the current state: the patch
 * merged in, or `{error}`. A theme id alone (a string) chooses that theme; the first app's
 * 'light', 'dark' and 'system' still work. A font must be one the lister offers.
 */
async function applyPatch(current, patch, fonts) {
  let changes = patch;
  if (typeof patch === 'string') changes = Object.hasOwn(LEGACY_SET, patch) ? LEGACY_SET[patch] : themeById(patch) ? { theme: patch, follow: false } : null;
  if (!changes || typeof changes !== 'object' || Array.isArray(changes)) return { error: 'unknown theme' };
  const keys = Object.keys(changes);
  if (!keys.length || keys.some((key) => !KEYS.includes(key))) return { error: 'unknown setting' };
  const next = { ...current };
  if ('theme' in changes) {
    if (!themeById(changes.theme)) return { error: 'unknown theme' };
    next.theme = changes.theme;
  }
  if ('day' in changes) {
    if (!themeById(changes.day) || themeById(changes.day).nature !== 'light') return { error: 'unknown theme' };
    next.day = changes.day;
  }
  if ('night' in changes) {
    if (!themeById(changes.night) || themeById(changes.night).nature !== 'dark') return { error: 'unknown theme' };
    next.night = changes.night;
  }
  for (const key of ['follow', 'glass']) {
    if (key in changes) {
      if (typeof changes[key] !== 'boolean') return { error: `bad ${key}` };
      next[key] = changes[key];
    }
  }
  if ('size' in changes) {
    if (!SIZES.includes(changes.size)) return { error: 'bad size' };
    next.size = changes.size;
  }
  if ('font' in changes || 'mono' in changes) {
    const offered = await fonts();
    if ('font' in changes) {
      const name = fontName(changes.font);
      if (!name || ![...offered.bundled, ...offered.installed].includes(name)) return { error: 'unknown font' };
      next.font = name;
    }
    if ('mono' in changes) {
      const name = fontName(changes.mono);
      if (!name || ![...offered.bundledMono, ...offered.installedMono].includes(name)) return { error: 'unknown font' };
      next.mono = name;
    }
  }
  return next;
}

/**
 * Applies the saved appearance and answers the page. Call once, before the first window:
 *
 * - `appearance:get` → the state: what is saved, plus `effective` (the theme in use),
 *   `nature` ('light' or 'dark') and `dark`.
 * - `appearance:set` (a patch of the saved keys, or a theme id) → the same, after saving and
 *   applying it; `{error}` for anything not offered, which changes nothing.
 * - `appearance:fonts` → the fonts to choose from (`createFontLister`).
 *
 * Every open window's `backgroundColor` follows each change, the desktop's own included while
 * following it, and each window's page is told on `appearance:changed`. `windows()` lists them
 * (BrowserWindow.getAllWindows); `mainWindow()` is the one the size zooms.
 */
function setup({ nativeTheme, ipcMain, store, windows = () => [], mainWindow = () => null, fonts = createFontLister() }) {
  let saved = store.read();
  nativeTheme.themeSource = themeSourceFor(saved);
  const state = () => {
    const dark = Boolean(nativeTheme.shouldUseDarkColors);
    const effective = effectiveTheme(saved, dark);
    const nature = themeById(effective).nature;
    return { ...saved, effective, nature, dark: nature === 'dark' };
  };
  const live = (window) => window && !(typeof window.isDestroyed === 'function' && window.isDestroyed());
  let told = null;
  const repaint = () => {
    const now = state();
    const color = themeById(now.effective).window;
    for (const window of windows()) {
      if (!live(window)) continue;
      if (typeof window.setBackgroundColor === 'function') window.setBackgroundColor(color);
      const contents = window.webContents;
      if (contents && typeof contents.send === 'function' && !(typeof contents.isDestroyed === 'function' && contents.isDestroyed())) {
        contents.send('appearance:changed', now);
      }
    }
    told = `${now.effective}`;
    return now;
  };
  const applyZoom = (window = mainWindow()) => {
    if (!live(window) || !window.webContents || typeof window.webContents.setZoomFactor !== 'function') return;
    window.webContents.setZoomFactor(zoomFactor(saved.size));
  };
  // The desktop changed (while following it), or themeSource did: the theme in use may have
  // changed with it.
  nativeTheme.on('updated', () => {
    if (state().effective !== told) repaint();
  });
  ipcMain.handle('appearance:get', () => state());
  ipcMain.handle('appearance:fonts', () => fonts());
  ipcMain.handle('appearance:set', async (_event, patch) => {
    const next = await applyPatch(saved, patch, fonts);
    if (next.error) return next;
    const zoomed = next.size !== saved.size;
    store.write(next);
    saved = normalize(next);
    nativeTheme.themeSource = themeSourceFor(saved);
    if (zoomed) applyZoom();
    // Electron emits `updated` only when the colours it reports change; a new theme of the
    // same nature, a font or the glass changes none of them, so the windows are told here.
    return repaint();
  });
  told = state().effective;
  applied = () => ({ ...saved });
  return { state, repaint, applyZoom };
}

module.exports = {
  FILE_NAME,
  THEMES,
  BUNDLED_FONTS,
  BUNDLED_MONO,
  SIZES,
  DEFAULTS,
  BACKGROUND,
  themeById,
  fontName,
  normalize,
  effectiveTheme,
  themeSourceFor,
  current,
  backgroundFor,
  pageQuery,
  PAGE_ARGUMENT,
  pageArgument,
  zoomFactor,
  createStore,
  parseFamilies,
  createFontLister,
  applyPatch,
  setup,
};
