'use strict';

/**
 * Puts Diseño's state on the app's own page (src/main/appearance.js keeps and saves it):
 * `data-theme` and `data-glass` on <html>, and the chosen fonts as `--sans` and `--mono`
 * through CSSOM. themes.css draws each theme from `data-theme`; the light and dark base comes
 * from `prefers-color-scheme`, which the main process sets to the theme's nature.
 *
 * Only index.html loads this: gallery pages and browser tabs are other documents and never
 * get `data-theme`. It runs before chat.js, with the state main gave the window (the
 * preload's `appearance.initial`; the toast's comes in its URL), then asks main once more (that
 * state is stale after a reload) and follows every change. Each change
 * is announced as a `cogito-appearance` event on the document, for what paints on its own
 * (the terminal's canvas).
 */

import { DEFAULT_FONT, DEFAULT_MONO, DEFAULT_THEME, fontName, themeById } from './appearance.js';

const SANS_FALLBACK = 'system-ui, sans-serif';
const MONO_FALLBACK = 'ui-monospace, monospace';

/** `--sans` or `--mono` for a family, or null for the stylesheet's own (and for a name that
 * may not go into CSS). */
function fontStack(name, mono = false) {
  const family = fontName(name);
  if (!family || family === (mono ? DEFAULT_MONO : DEFAULT_FONT)) return null;
  return `'${family}', ${mono ? MONO_FALLBACK : SANS_FALLBACK}`;
}

/** Applies a state (`appearance:get`'s, or the URL's) to a document. Unknown values fall back
 * to Platino, no glass, and the stylesheet's fonts. */
function applyAppearance(doc, state = {}) {
  const root = doc && doc.documentElement;
  if (!root) return null;
  const theme = themeById(state.effective) ? state.effective : DEFAULT_THEME;
  const glass = state.glass === true ? 'on' : 'off';
  if (root.getAttribute('data-theme') !== theme) root.setAttribute('data-theme', theme);
  if (root.getAttribute('data-glass') !== glass) root.setAttribute('data-glass', glass);
  for (const [property, stack] of [
    ['--sans', fontStack(state.font, false)],
    ['--mono', fontStack(state.mono, true)],
  ]) {
    if (stack) root.style.setProperty(property, stack);
    else root.style.removeProperty(property);
  }
  const applied = { theme, glass, sans: fontStack(state.font, false), mono: fontStack(state.mono, true) };
  const view = doc.defaultView;
  if (view && typeof view.CustomEvent === 'function' && typeof doc.dispatchEvent === 'function') {
    doc.dispatchEvent(new view.CustomEvent('cogito-appearance', { detail: applied }));
  }
  return applied;
}

/** The state main put in the page's URL (`?appearance=`), or `{}`. */
function stateFromUrl(search) {
  try {
    const value = JSON.parse(new URLSearchParams(search || '').get('appearance') || '{}');
    return value && typeof value === 'object' ? value : {};
  } catch {
    return {};
  }
}

/** Applies the state main gave the window at once (the preload's `initial`, else the URL's),
 * then main's current one, then every change. */
function startTheme(win = globalThis.window) {
  if (!win || !win.document) return;
  const doc = win.document;
  const api = win.cogito && win.cogito.appearance;
  const initial = api && api.initial && typeof api.initial === 'object' ? api.initial : null;
  applyAppearance(doc, initial && Object.keys(initial).length ? initial : stateFromUrl(win.location && win.location.search));
  if (!api) return;
  if (typeof api.onChanged === 'function') api.onChanged((state) => applyAppearance(doc, state));
  if (typeof api.get === 'function') {
    Promise.resolve(api.get())
      .then((state) => {
        if (state && !state.error) applyAppearance(doc, state);
      })
      .catch(() => {});
  }
}

// The main window's page (its preload gives `cogito`); the toast imports the helpers only.
if (globalThis.window && globalThis.window.cogito) startTheme();

export { applyAppearance, fontStack, stateFromUrl, startTheme };
