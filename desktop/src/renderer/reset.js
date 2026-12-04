'use strict';

/**
 * «Nueva sesión» (design «Sesiones», 2026-12-02), where «Reiniciar contexto» was: a new
 * conversation in the project, selected, while the one before stays in the sidebar's list,
 * so nothing is lost and nothing is asked first. Pure and DOM-free, so it is tested without
 * a browser; everything that touches the page is injected.
 *
 * Injected deps:
 *  - `create()`: `window.cogito.sessions.new()`; resolves to `{id}` or `{error, code}`.
 *  - `onCreated(id)`: show the new session (chat.js selects it).
 *  - `announce(text)`: the screen-reader status line, for a refusal.
 *  - `onBusyChange()`: called whenever one starts or ends, so the caller can disable the
 *    button while one is under way (`busy()` reports it).
 *  - `strings`: overridable for tests.
 */

import { SESSIONS } from './strings.js';

function createNewSessionFlow({ create, onCreated = () => {}, announce = () => {}, onBusyChange = () => {}, strings = SESSIONS }) {
  let inFlight = false;

  async function start() {
    if (inFlight) return null;
    inFlight = true;
    onBusyChange();
    let answer;
    try {
      answer = await create();
    } catch {
      answer = { error: 'failed' };
    }
    inFlight = false;
    onBusyChange();
    if (!answer || answer.error || typeof answer.id !== 'string') {
      announce(strings.newFailed);
      return null;
    }
    onCreated(answer.id);
    return answer.id;
  }

  return { start, busy: () => inFlight };
}

export { createNewSessionFlow };
