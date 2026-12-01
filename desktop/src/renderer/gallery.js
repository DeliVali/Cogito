'use strict';

/**
 * The project's artifacts beside «Hilo» (design 2026-12-01): the pages the model published,
 * kept by the core in the project's own folder, listed here and shown in the viewer's strip
 * (`viewer.js`) and panes (`gallery-view.js`).
 *
 * - `refresh()` asks the core for the project's pages (`api.list()`): whether the core has a
 *   gallery at all, and each page's summary. «Artefactos» is in the strip only while there is
 *   at least one page. A page tab whose page is no longer listed closes, unless it joined the
 *   strip after the request went out (a publish can overtake a list).
 * - `handle(event)` takes the core's `page_published`: the page's tab joins the strip without
 *   being shown (the model made it; the person keeps what they are looking at), the page on
 *   screen on «Más reciente» loads the new version, and the list is read again, debounced:
 *   a model that publishes every few seconds does not make the window ask every time.
 * - `open(id)` is a row's «Abrir» or the gallery's row: the page's tab, shown. A page the
 *   window does not know yet (published in an earlier session) is read from main first.
 * - `close(id)` is a tab's ✕: the tab goes and main drops the page's view. The page stays in
 *   the gallery. `remove(id)` is «Eliminar»: main moves it to the trash.
 * - `link({id, url})` and `state({id, state})` are main's pushes: a link the page tried to
 *   open, and a page that crashed, stopped answering, did not load or is ready again.
 * - `clear()` is another project: its tabs and list go, and nothing is known until `refresh`.
 *   Answers to the last project's requests are ignored (`generation`).
 *
 * `api` is `window.cogito.gallery`, or null where the window has none. `viewer` is the viewer's
 * artifacts half; `view` the panes. `timers` is `{setTimeout, clearTimeout}` (the tests').
 */

import { PAGE_ID } from './tool-rows.js';

/** How long the list waits after a `page_published` before it is read again. */
const REFRESH_MS = 400;

const FORMATS = new Set(['html', 'svg']);

/** A page's summary as the core sent it, or null when it cannot be drawn truthfully. */
function cleanSummary(raw) {
  if (!raw || typeof raw !== 'object' || typeof raw.id !== 'string' || !PAGE_ID.test(raw.id)) return null;
  const shared = raw.shared && typeof raw.shared === 'object' && typeof raw.shared.url === 'string' ? { url: raw.shared.url } : null;
  return {
    id: raw.id,
    title: typeof raw.title === 'string' ? raw.title : '',
    kind: FORMATS.has(raw.kind) ? raw.kind : 'html',
    version: Number.isInteger(raw.version) && raw.version >= 1 ? raw.version : 1,
    versions: Number.isInteger(raw.versions) && raw.versions >= 1 ? raw.versions : 1,
    created: typeof raw.created === 'string' ? raw.created : '',
    updated: typeof raw.updated === 'string' ? raw.updated : '',
    shared,
  };
}

/** A page tab's fields (`viewer.js` calls the format `format`; `kind` names the tab's kind). */
function tabOf(summary) {
  return { id: summary.id, title: summary.title, format: summary.kind, version: summary.version };
}

function createGallery({ api, viewer, view, timers = null }) {
  const clock = timers || { setTimeout: (...args) => globalThis.setTimeout(...args), clearTimeout: (...args) => globalThis.clearTimeout(...args) };
  let available = false;
  /** id -> the summary the core last listed. */
  let summaries = new Map();
  /** id -> `refreshes` when its tab joined the strip: a list asked earlier cannot drop it. */
  const joined = new Map();
  /** Pages that already had a tab this project: a later version does not bring a closed one back. */
  const seen = new Set();
  let refreshes = 0;
  let generation = 0;
  let timer = null;

  function addTab(entry, { focus = false } = {}) {
    seen.add(entry.id);
    joined.set(entry.id, refreshes);
    view.ensure(entry.id, { ...tabOf(entry), shared: Boolean(entry.shared) });
    viewer.addPage(tabOf(entry), { focus });
  }

  function dropTab(id) {
    joined.delete(id);
    viewer.removePage(id);
    view.dispose(id);
  }

  async function refresh() {
    if (!api) return;
    const asked = generation;
    const request = (refreshes += 1);
    const answer = await Promise.resolve(api.list()).catch(() => null);
    if (asked !== generation || !answer || answer.error) return;
    available = answer.available === true;
    const list = available && Array.isArray(answer.pages) ? answer.pages.map(cleanSummary).filter(Boolean) : [];
    summaries = new Map(list.map((entry) => [entry.id, entry]));
    view.setPages(list);
    viewer.setGallery(list.length > 0);
    for (const entry of list) {
      if (viewer.hasPage(entry.id)) {
        viewer.updatePage(entry.id, tabOf(entry));
        view.update(entry.id, { ...tabOf(entry), shared: Boolean(entry.shared) });
      }
    }
    for (const id of [...joined.keys()]) {
      if (!summaries.has(id) && joined.get(id) < request) dropTab(id);
    }
  }

  function scheduleRefresh() {
    clock.clearTimeout(timer);
    timer = clock.setTimeout(() => {
      timer = null;
      refresh();
    }, REFRESH_MS);
  }

  /** True when `event` was a page's. */
  function handle(event) {
    if (!event || event.type !== 'page_published') return false;
    if (!api || typeof event.page !== 'string' || !PAGE_ID.test(event.page)) return true;
    if (!Number.isInteger(event.version) || event.version < 1) return true;
    const entry = {
      id: event.page,
      title: typeof event.title === 'string' ? event.title : '',
      kind: FORMATS.has(event.kind) ? event.kind : 'html',
      version: event.version,
      shared: summaries.has(event.page) ? summaries.get(event.page).shared : null,
    };
    // A page was published, so the core has a gallery and «Artefactos» belongs in the strip.
    available = true;
    viewer.setGallery(true);
    if (viewer.hasPage(entry.id)) {
      viewer.updatePage(entry.id, tabOf(entry));
      view.update(entry.id, tabOf(entry));
    } else if (!seen.has(entry.id)) addTab(entry);
    view.published(entry.id, entry.version);
    scheduleRefresh();
    return true;
  }

  /** A page's tab, shown. Resolves to whether it opened. */
  async function open(id) {
    if (!api || typeof id !== 'string' || !PAGE_ID.test(id)) return false;
    if (viewer.hasPage(id)) {
      viewer.showPage(id, { focus: true });
      return true;
    }
    let entry = summaries.get(id) || null;
    if (!entry) {
      const asked = generation;
      const answer = await Promise.resolve(api.page(id)).catch(() => null);
      if (asked !== generation) return false;
      if (!answer || answer.error) return false;
      const versions = Array.isArray(answer.versions) ? answer.versions : [];
      const numbers = versions.map((version) => (version && Number.isInteger(version.n) ? version.n : 0));
      const latest = Math.max(0, ...numbers);
      entry = cleanSummary({
        id,
        title: answer.title,
        kind: answer.kind,
        version: latest || undefined,
        versions: versions.length,
        updated: answer.updated,
        shared: answer.shared,
      });
      if (!entry) return false;
    }
    if (viewer.hasPage(id)) viewer.showPage(id, { focus: true });
    else {
      addTab(entry);
      viewer.showPage(id, { focus: true });
    }
    return true;
  }

  function showGallery() {
    viewer.showGallery();
  }

  /** The tab's ✕: the tab goes and main drops its view; the page stays in the gallery. */
  function close(id) {
    if (!viewer.hasPage(id)) return;
    dropTab(id);
    if (api) Promise.resolve(api.close(id)).catch(() => {});
  }

  /** «Eliminar»: main moves the page to the trash. Resolves to main's answer. */
  async function remove(id) {
    if (!api) return { error: 'unavailable' };
    const asked = generation;
    const answer = await Promise.resolve(api.remove(id)).catch(() => ({ error: 'failed' }));
    if (asked !== generation) return answer;
    if (answer && !answer.error) {
      dropTab(id);
      summaries.delete(id);
      seen.delete(id);
      refresh();
    }
    return answer;
  }

  /** A link the page tried to open (main's `gallery:link`). */
  function link(message) {
    if (message && typeof message.id === 'string') view.linkOffered(message.id, message.url);
  }

  /** A page's state (main's `gallery:state`). */
  function state(message) {
    if (message && typeof message.id === 'string') view.setState(message.id, message.state);
  }

  /** Another project: its tabs and list go, and nothing is known until `refresh`. */
  function clear() {
    generation += 1;
    clock.clearTimeout(timer);
    timer = null;
    available = false;
    summaries = new Map();
    for (const id of [...joined.keys()]) viewer.removePage(id);
    joined.clear();
    seen.clear();
    view.clear();
    viewer.setGallery(false);
  }

  return {
    refresh,
    handle,
    open,
    showGallery,
    close,
    remove,
    link,
    state,
    clear,
    isAvailable: () => available,
    page: (id) => summaries.get(id) || null,
  };
}

export { createGallery, cleanSummary, REFRESH_MS };
