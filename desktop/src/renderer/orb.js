'use strict';

import { ORB_HINT, ORB_STATE } from './strings.js';

/**
 * The orb beside the composer is the whole status line: no spinner, no progress bar. It is
 * `<liquid-orb>` (canvas 2D, `liquid-orb.js`, loaded as a classic script before this module, so
 * it is registered by the time `paint()` runs), which draws the seven states and moves with the
 * words, the calls and the context the app tells it about.
 *
 * While there is work it takes two gestures (the person's choice, 2026-12-24): a press opens
 * what is being done, press and hold stops it. `createOrbHint` says so on screen, a gesture at a
 * time, until each is used.
 *
 * `done` is transient, as the design draws it: a sparkle that plays once, then idle. `Orb`
 * schedules that fallback because the element does not know when its sparkle ends relative to
 * other state changes. `error` holds until the next phase moves it, as in the design.
 *
 * The phase -> state table below is this renderer's own copy, separate from the tray's
 * five-state `desktop/src/shared/phase-map.js` (which `main/status-hub.js` reads with
 * `require()`), so this stays a plain same-directory module under the page's
 * `script-src 'self'` CSP. Keep the two tables in sync; `cogito-lab`'s test covers the
 * shared one.
 */

/** Phase (core/cogito/loop/state.py) -> liquid-orb `state` attribute. */
const PHASE_TO_ORB_STATE = {
  sampling: 'thinking',
  parsing: 'thinking',
  // Drawn as thinking, named apart («Resumiendo»): a fold is not the model answering.
  compacting: 'compacting',
  executing: 'working',
  awaiting_approval: 'approval',
  done: 'done',
  interrupted: 'idle',
  failed: 'error',
};

/** States the orb names but `<liquid-orb>` does not draw on its own: the one it draws. */
const ORB_VISUAL = { compacting: 'thinking' };

/** How long the `done` sparkle plays, if nothing interrupts it, before idle. Mirrors
 * `DONE_SETTLE_MS` in `desktop/src/shared/phase-map.js` (the main process's copy, for the
 * tray icon's done -> idle timer); a local copy for the same CSP reason as the table above.
 * Keep both at 1800. */
const DONE_SETTLE_MS = 1800;

/** Build a `<liquid-orb>` filling `element`. `size` is the CSS pixel square it draws at. */
function paint(element, size = 18) {
  element.classList.add('orb');
  element.innerHTML = '';
  const node = document.createElement('liquid-orb');
  node.setAttribute('state', 'idle');
  node.setAttribute('size', String(size));
  element.append(node);
  return node;
}

class Orb {
  /** The state is never drawn as text (the person's choice of 2026-10-24): the orb's own
   * motion and colour show it. Its words («En reposo», «Pensando»…) are the element's
   * accessible name only. */
  constructor(element, size, { onTap = () => {}, onHold = () => {} } = {}) {
    this.element = element;
    this.node = paint(element, size);
    element.setAttribute('role', 'button');
    element.tabIndex = 0;
    this.node.onTap = onTap;
    this.node.onHold = onHold;
    // Stopping from the keyboard is «Detener», which is always there while something works.
    element.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      event.preventDefault();
      onTap();
    });
    this.state = 'idle';
    /** A label other than the state's own word, while this state holds. */
    this._labelText = null;
    this._settleTimer = null;
    this._showLabel('idle');
  }

  _showLabel(name, text = null) {
    this.element.setAttribute('aria-label', text || ORB_STATE[name] || name);
  }

  /** `label`: words other than the state's own, kept while the state holds. A later
   * `set` of the same state without a label keeps it. */
  set(name, label = null) {
    if (!name) return;
    if (name === this.state) {
      if (label && label !== this._labelText) {
        this._labelText = label;
        this._showLabel(name, label);
      }
      return;
    }
    this.state = name;
    this._labelText = label;
    this.node.setAttribute('state', ORB_VISUAL[name] || name);
    this._showLabel(name, label);
    if (this._settleTimer) {
      clearTimeout(this._settleTimer);
      this._settleTimer = null;
    }
    if (name === 'done') {
      this._settleTimer = setTimeout(() => {
        this._settleTimer = null;
        // Only fall back if nothing else claimed the orb while the sparkle played.
        if (this.state === 'done') this.set('idle');
      }, DONE_SETTLE_MS);
    }
  }

  /** Who works (roles-view.js's names), the share of the context in use, words that arrived,
   * a call that ended, a file attached, a letter written: what the liquid moves with. */
  role(name) { this.node.role(name); }
  context(part) { this.node.context(part); }
  tokens(count) { this.node.tokens(count); }
  toolStart() { this.node.toolStart(); }
  toolEnd(ok) { this.node.toolEnd(ok); }
  swallow() { this.node.swallow(); }
  key() { this.node.key(); }

  /** Phases come from loop/state.py. An unknown one leaves the orb alone. */
  followPhase(phase) {
    const name = PHASE_TO_ORB_STATE[phase];
    if (name) this.set(name);
  }
}

/** How many pieces of work a hint is shown in before it is left alone. */
const HINT_TURNS = 3;
const HINT_KEY = 'cogito.orb-hints';

/**
 * Says the orb's gestures in one line over the composer, only while something works: first the
 * press, in a later piece of work the hold. A hint goes once its gesture is used or after
 * `HINT_TURNS`, and does not come back. Short, one at a time and only to who has not used it, as
 * Apple's «Offering help» and Microsoft's «Instructional UI» ask (read 2026-12-25). Pressed
 * long enough, it says what holding does, which can still be let go.
 */
function createOrbHint({ orb, line, storage = null, touch = false }) {
  const seen = { tap: 0, hold: 0 };
  try {
    Object.assign(seen, JSON.parse((storage && storage.getItem(HINT_KEY)) || '{}'));
  } catch {
    // Unreadable: the hints start over.
  }
  let working = false;
  let shown = null;
  let holding = false;
  let timer = 0;
  const save = () => {
    try {
      if (storage) storage.setItem(HINT_KEY, JSON.stringify(seen));
    } catch {
      // Not kept: the hints are shown again next time.
    }
  };
  const draw = () => {
    const text = !working ? '' : holding ? ORB_HINT.holding : shown ? ORB_HINT[shown](touch) : '';
    line.textContent = text;
    line.hidden = !text;
    orb.element.title = working ? ORB_HINT.both(touch) : '';
    if (working) orb.element.setAttribute('aria-description', ORB_HINT.both(touch));
    else orb.element.removeAttribute('aria-description');
  };
  orb.node.addEventListener('orb-press', ({ detail: down }) => {
    clearTimeout(timer);
    if (down && working) {
      timer = setTimeout(() => {
        holding = true;
        draw();
      }, 220);
    } else if (holding) {
      holding = false;
      draw();
    }
  });
  return {
    /** A piece of work began or ended (`fresh`: it began now, not a session shown again). */
    working(on, fresh = false) {
      if (on === working && !fresh) return;
      working = on;
      holding = false;
      if (on && fresh) {
        shown = seen.tap < HINT_TURNS ? 'tap' : seen.hold < HINT_TURNS ? 'hold' : null;
        if (shown) {
          seen[shown] += 1;
          save();
        }
      }
      draw();
    },
    /** A gesture was used: `tap` or `hold`. */
    used(gesture) {
      seen[gesture] = HINT_TURNS;
      save();
      if (shown === gesture) shown = null;
      draw();
    },
  };
}

export { Orb, createOrbHint, paint };
