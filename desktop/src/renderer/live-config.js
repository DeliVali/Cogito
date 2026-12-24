'use strict';

/**
 * Configuration that changes while the window is open. The core watches its own files and
 * sends `config_changed` with the areas that changed (`settings`, `mcp`, `models`, `keys`, `skills`,
 * `welcome`); each screen that draws one of them listens here and reads it again, so no
 * change waits for a restart, a new session or a menu being reopened.
 */

const listeners = new Set();

/** `areas`: the areas a listener draws. Returns the function that stops listening. */
function onConfig(areas, listener) {
  const entry = { areas: new Set(areas), listener };
  listeners.add(entry);
  return () => listeners.delete(entry);
}

function announceConfig(areas) {
  const changed = Array.isArray(areas) ? areas : [];
  for (const { areas: wanted, listener } of [...listeners]) {
    if (!changed.some((area) => wanted.has(area))) continue;
    try {
      listener(changed);
    } catch (error) {
      // One screen that fails to redraw must not keep the others from it.
      console.error('config_changed:', error);
    }
  }
}

export { announceConfig, onConfig };
