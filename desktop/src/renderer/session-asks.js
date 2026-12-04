'use strict';

/**
 * The cards a session still waits on, drawn again when the window draws that session from
 * history. History holds only answered questions, so a session drawn from it (one of another
 * project, shown from «Otros proyectos» or a notification, or one whose view the window
 * dropped on a project switch) would show no card to answer, and its turn would wait until
 * the core gave up. Main keeps each open session's questions as the core sent them
 * (`sessions:asks`); this module reads them for a session just drawn and gives them to the
 * window's own handler, inside that session. It holds nothing of the DOM, so the lab can
 * drive it with fakes; chat.js gives it:
 *
 * - `read(sid)`: main's answer, `{asks: [event]}`.
 * - `later(sid, fn)`: runs `fn` in session `sid`, now when it is shown, else once it is.
 * - `draw(event)`: the window's event handler. A card already drawn is drawn once (its id).
 * - `view()`: what stands for the drawing in place (chat.js's `historyPaging`). A session
 *   drawn again meanwhile reads its questions again, so an older answer is dropped.
 *
 * `restore(sid)` answers a promise settled once they are drawn or set aside for the
 * session; `settled()` the last one, which a notification's click waits for before it
 * looks for the card it names.
 */
function createAskRestorer({ read, later, draw, view }) {
  let last = Promise.resolve();

  function restore(sid) {
    if (!sid) return last;
    const drawing = view();
    last = Promise.resolve()
      .then(() => read(sid))
      .catch(() => null)
      .then((answer) => {
        const asks = (answer && Array.isArray(answer.asks) ? answer.asks : []).filter(
          (event) => event && typeof event === 'object' && typeof event.type === 'string',
        );
        if (!asks.length) return;
        later(sid, () => {
          if (view() !== drawing) return;
          for (const event of asks) draw({ ...event, session: sid });
        });
      });
    return last;
  }

  return { restore, settled: () => last };
}

export { createAskRestorer };
