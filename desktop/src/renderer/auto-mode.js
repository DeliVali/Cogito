'use strict';

/**
 * The composer's automatic mode: a switch in its «+» menu (composer-menu.js) that lets the
 * guard's questions be answered without a card (`POST /sessions/{id}/auto`, `guard/auto.py`
 * in the core). What the guard refuses stays refused, and the core still asks about the project folder itself, keys and credentials,
 * Cogito's own files, a whole folder in the home directory, and a deletion whose targets
 * cannot be known.
 *
 * The choice is this window's own and is kept in localStorage, which may be unavailable:
 * then it lasts until the window closes. The core forgets it with the session, so `sync()`
 * sends it again when a project opens and before each message. Every send waits for the
 * one before it, so the core ends on what the switch shows.
 */

/* The two switches beside it are made here too. The plan mode has its own words
 * (`PLAN_MODE`) and nothing stored: each session starts without it. The project's tests at
 * the end of a turn (`TESTS_MODE`) start on, and what is kept is that they were turned off. */

import { AUTO_MODE } from './strings.js';

const STORAGE_KEY = 'cogito.auto';

/** What was stored, or `initial`: only the other choice is ever kept. */
function readStored(storage, key, initial) {
  try {
    const kept = storage && storage.getItem(key);
    return kept === 'on' || kept === 'off' ? kept === 'on' : initial;
  } catch {
    return initial;
  }
}

function writeStored(storage, key, initial, on) {
  try {
    if (!storage) return;
    if (on !== initial) storage.setItem(key, on ? 'on' : 'off');
    else storage.removeItem(key);
  } catch {
    // Private mode or blocked storage: the choice lasts for this window only.
  }
}

/**
 * `button`: the switch. `send(on)`: tells the core, resolves to a truthy value when it took
 * it. `storage`: `window.localStorage` or null. `words`: what the switch says.
 * `key` and `initial`: where the choice is kept, and what it is until then. Returns `{on, setAvailable, sync}`.
 */
function createAutoMode({
  button, send, storage = null, words = AUTO_MODE, play = () => {}, key = STORAGE_KEY, initial = false,
}) {
  if (!button) return { on: () => initial, set() {}, onChange() {}, setAvailable() {}, sync: async () => {} };

  let changed = () => {};
  let on = readStored(storage, key, initial);
  let busy = false;
  // Sends go out one after another: a sync and a click never cross on the way to the core.
  let queue = Promise.resolve();

  function draw() {
    button.setAttribute('data-on', on ? 'true' : 'false');
    button.setAttribute('aria-pressed', on ? 'true' : 'false');
    const [label] = button.querySelectorAll('.auto-mode-label');
    if (label) label.textContent = words.name;
    button.title = on ? words.onTitle : words.offTitle;
    changed();
  }

  // Sends not answered yet. With none, a send goes out at once rather than a microtask
  // later: a message sent right after a `sync` then reaches the core after it.
  let inFlight = 0;

  /** Tell the core `value`, or what the switch shows when it goes out. */
  function tell(value) {
    const run = async () => {
      try {
        return Boolean(await send(value === undefined ? on : value));
      } catch {
        return false;
      } finally {
        inFlight -= 1;
      }
    };
    inFlight += 1;
    const sent = inFlight === 1 ? run() : queue.then(run);
    queue = sent;
    return sent;
  }

  button.addEventListener('click', async () => {
    if (busy) return;
    busy = true;
    const next = !on;
    on = next;
    draw();
    play('select');
    if (await tell(next)) {
      writeStored(storage, key, initial, next);
    } else {
      // The core did not take it: the switch shows what is really in force.
      on = !next;
      draw();
      button.title = words.failed;
      play('cancel');
    }
    busy = false;
  });

  draw();
  return {
    on: () => on,
    /** Shows `value` without telling the core or storing it: each session keeps its own
     * choice, and `sync` then tells its session (chat.js, on selecting a session). */
    set(value) {
      on = value === true;
      draw();
    },
    /** `heard()` after each change of what the switch shows. */
    onChange(heard) {
      changed = heard;
    },
    setAvailable(available) {
      button.hidden = !available;
    },
    /** Send the choice again, whatever it is: a new session in the core starts off, and
     * the last word the core gets is what the switch shows. */
    async sync() {
      await tell();
    },
  };
}

export { createAutoMode };
