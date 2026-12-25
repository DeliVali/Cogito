'use strict';

/** What the window says of a switch of the main model that failed (places.js). Pure, so
 * `cogito-lab`'s `tests/desktop/` can import it in Node. */

import { MODEL_PICKER } from './strings.js';

/**
 * What a failed switch shows in the thread, in the service-error card's style: the title
 * and the core's reason, line by line. Shown for `failed` and for any other refusal the core
 * explains with a log, and for a 404. Null when there is no failure to show: the switch happened, or the
 * menu already shows the refusal (a turn running, a switch in flight, a model that cannot
 * be chosen).
 */
function switchFailureView(answer) {
  if (!answer || !answer.error) return null;
  const model = answer.model || {};
  const name = model.label || model.id || '';
  const log = Array.isArray(answer.log) ? answer.log.filter((line) => typeof line === 'string' && line.trim()) : [];
  // A 404 (an unknown model, or no route) is a failure the menu does not show either.
  if (!log.length && answer.status === 404) log.push(String(answer.error));
  if (answer.error !== 'failed' && !log.length) return null;
  return { title: MODEL_PICKER.failedTitle(name), log };
}

export { switchFailureView };
