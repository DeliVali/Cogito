'use strict';

/**
 * One live thread, several sessions (design «Sesiones», 2026-12-02). The window draws one
 * session at a time in its one thread; the others keep what they were showing, set aside,
 * until they are selected again. This module holds that bookkeeping and nothing of the DOM,
 * so the lab can drive it with fakes; chat.js gives it the DOM work:
 *
 * - `capture()`: take the live session out of the page and answer its view record (the
 *   thread's nodes, the turn's state, the composer's draft, …).
 * - `restore(record)`: put a captured record back in the page.
 * - `load(sid)`: draw a session that has no record yet, or whose record can no longer be
 *   trusted, from the core's history.
 * - `handle(event)`: the window's own event handler, for the live session.
 * - `classify(event)`, for an event of a session that is not live: `'shared'` for what is
 *   the project's, not the session's (a page published), handled at once; `'elsewhere'` for
 *   what needs nothing from that session (the core sends an install's progress to every
 *   session, so the live one's copy is drawn; a terminal's output is read again when its
 *   session is shown), dropped; anything else, `'session'`, waits.
 *
 * Events of a session that is not live wait in its buffer, which `select` replays through
 * `handle`, in order. Streamed text is merged as it waits, so a long answer takes a few
 * entries, not thousands. Past `capacity` entries the buffer is dropped and the session is
 * drawn again from history when it is next selected (`load`). An action that finished for a
 * session after it left the page (a reply to a request it made) waits there too (`defer`).
 */

const DEFAULT_CAPACITY = 2000;

/** Events whose text joins the one before them while they wait: the same sample's stream. */
function mergeable(previous, event) {
  return (
    previous &&
    previous.type === 'text_delta' &&
    event.type === 'text_delta' &&
    previous.sample === event.sample &&
    previous.kind === event.kind &&
    typeof previous.text === 'string' &&
    typeof event.text === 'string'
  );
}

/** A tool call's streaming progress: only its latest counts. */
function supersedes(previous, event) {
  return (
    previous &&
    previous.type === 'tool_call_progress' &&
    event.type === 'tool_call_progress' &&
    previous.sample === event.sample &&
    previous.index === event.index
  );
}

function createSessionSwap({
  capture,
  restore,
  load,
  handle,
  classify = () => 'session',
  capacity = DEFAULT_CAPACITY,
}) {
  /** sid -> `{saved, buffer, stale}`. */
  const records = new Map();
  let live = null;
  /** Old id -> new, from every core restart (`remap`): a reply to a request sent before
   * the new ids arrived names the old one. */
  const aliases = new Map();
  const current = (sid) => aliases.get(sid) || sid;

  function record(sid) {
    let entry = records.get(sid);
    if (!entry) {
      entry = { saved: null, buffer: [], stale: false };
      records.set(sid, entry);
    }
    return entry;
  }

  function queue(sid, item) {
    const entry = record(sid);
    if (entry.stale) return;
    const last = entry.buffer[entry.buffer.length - 1];
    if (item.event && last && last.event) {
      if (mergeable(last.event, item.event)) {
        last.event = { ...last.event, text: last.event.text + item.event.text };
        return;
      }
      if (supersedes(last.event, item.event)) {
        last.event = item.event;
        return;
      }
    }
    if (entry.buffer.length >= capacity) {
      // Too much to replay: the session is drawn again from history instead.
      entry.buffer = [];
      entry.stale = true;
      return;
    }
    entry.buffer.push(item);
  }

  /** An event from main: drawn now when its session is live (or it names none), set aside
   * for its session otherwise, unless `classify` says it is shared or needed elsewhere. */
  function deliver(event) {
    const sid = event && typeof event.session === 'string' ? event.session : '';
    if (!sid || sid === live || live === null) {
      handle(event);
      return 'handled';
    }
    const kind = classify(event);
    if (kind === 'shared') {
      handle(event);
      return 'handled';
    }
    if (kind === 'elsewhere') return 'dropped';
    queue(sid, { event });
    return 'queued';
  }

  /** Runs `fn` now if `sid` is live, else when it is next selected. An id a core restart
   * replaced counts as its new one. */
  function defer(given, fn) {
    const sid = current(given);
    if (!sid || sid === live) {
      fn();
      return true;
    }
    queue(sid, { run: fn });
    return false;
  }

  /**
   * Make `sid` the live session: the one live now is captured, `sid`'s record restored and
   * its waiting events replayed, or it is loaded from history when it has no record, it is
   * `fresh` (the caller knows it changed) or its buffer overflowed. Answers false when `sid`
   * was already live.
   */
  function select(sid, { fresh = false } = {}) {
    if (!sid || sid === live) return false;
    if (live !== null) record(live).saved = capture(live);
    live = sid;
    const entry = record(sid);
    const saved = entry.saved;
    const replay = entry.buffer;
    entry.saved = null;
    entry.buffer = [];
    if (!saved || entry.stale || fresh) {
      entry.stale = false;
      load(sid, saved);
      return true;
    }
    restore(saved);
    for (const item of replay) {
      if (item.run) item.run();
      else handle(item.event);
    }
    return true;
  }

  /** The live session, captured nowhere: a project switch starts from nothing. */
  function reset() {
    records.clear();
    live = null;
  }

  /** A session that is gone: its record and what waited for it. */
  function forget(sid) {
    records.delete(sid);
    if (live === sid) live = null;
  }

  /** Keeps only the records of `open` (the window sessions main still has) and the live
   * one: a session main closed (archived, or one of the oldest idle ones) frees its view. */
  function retain(open) {
    const keep = open instanceof Set ? open : new Set(open || []);
    for (const sid of [...records.keys()]) {
      if (sid !== live && !keep.has(sid)) records.delete(sid);
    }
  }

  /** After the core restarted, every id changed: `{old: new}`. Records not live are
   * marked stale, since whatever their turn was doing died with the old core. */
  function remap(map) {
    const movedTo = (sid) => (map && typeof map[sid] === 'string' ? map[sid] : null);
    for (const [old, now] of aliases) if (movedTo(now)) aliases.set(old, movedTo(now));
    for (const old of Object.keys(map || {})) if (movedTo(old)) aliases.set(old, movedTo(old));
    const moved = new Map();
    for (const [sid, entry] of records) {
      const next = map && typeof map[sid] === 'string' ? map[sid] : null;
      if (!next) continue;
      if (sid !== live) {
        entry.stale = true;
        entry.buffer = [];
      }
      moved.set(next, entry);
    }
    records.clear();
    for (const [sid, entry] of moved) records.set(sid, entry);
    if (live !== null) live = map && typeof map[live] === 'string' ? map[live] : live;
  }

  /** Make `sid` live without capturing or loading anything: the first session of a project,
   * which the caller draws itself. */
  function adopt(sid) {
    live = sid || null;
    if (live) {
      const entry = record(live);
      entry.saved = null;
      entry.buffer = [];
      entry.stale = false;
    }
  }

  return {
    deliver,
    defer,
    select,
    reset,
    forget,
    retain,
    remap,
    adopt,
    live: () => live,
    has: (sid) => records.has(sid),
    pending: (sid) => (records.has(sid) ? records.get(sid).buffer.length : 0),
    isStale: (sid) => Boolean(records.has(sid) && records.get(sid).stale),
  };
}

export { createSessionSwap, DEFAULT_CAPACITY };
