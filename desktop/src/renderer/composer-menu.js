'use strict';

/**
 * «+» in the composer: one button for what a message can carry and how it is taken (files, the
 * commands, how much the model thinks, the automatic mode, the plan mode, the project's tests),
 * where six buttons were. Claude, ChatGPT and Gemini gather theirs behind the same button. The
 * buttons in the menu are the ones the modules already drive (attach-tray.js, auto-mode.js,
 * thinking-control.js); this opens it, moves between them, and keeps in sight, as a chip above the
 * message, each mode that is not the usual one, so none stays on unseen.
 */

const CLOSE_MS = 140;

/**
 * `chips`: where the modes in force are drawn. `modes()`: `[{text, button}]`, those that are not the
 * usual ones; pressing a chip presses its button. Returns `{close, sync}`.
 */
function mountComposerMenu({ button, menu, chips, modes, play = () => {}, documentRef = document }) {
  const items = () => [...menu.querySelectorAll('.menu-item')].filter((node) => !node.hidden && !node.disabled);
  let leaving = 0;

  function close({ focus = false } = {}) {
    if (menu.hidden || menu.classList.contains('is-closing')) return;
    menu.classList.add('is-closing');
    button.setAttribute('aria-expanded', 'false');
    play('close');
    leaving = setTimeout(() => (menu.hidden = true), CLOSE_MS);
    documentRef.removeEventListener('mousedown', outside, true);
    if (focus) button.focus({ focusVisible: false });
  }

  function open() {
    clearTimeout(leaving);
    menu.classList.remove('is-closing');
    menu.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    play('open');
    documentRef.addEventListener('mousedown', outside, true);
    items()[0]?.focus({ focusVisible: false });
  }

  function outside(event) {
    // The thinking levels open as a menu of their own, from this one.
    if (!menu.contains(event.target) && !button.contains(event.target) && !event.target.closest?.('.thinking-menu')) close();
  }

  button.addEventListener('click', () => (menu.hidden || menu.classList.contains('is-closing') ? open() : close()));
  menu.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      close({ focus: true });
      return;
    }
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const all = items();
    all[(all.indexOf(documentRef.activeElement) + step + all.length) % all.length]?.focus();
  });
  // A switch or the thinking levels stay open to be seen changing; the rest leave for elsewhere.
  menu.addEventListener('click', (event) => {
    const item = event.target.closest('.menu-item');
    if (item && !item.matches('.auto-mode, .thinking-button')) close();
  });

  function sync() {
    const on = modes();
    chips.hidden = !on.length;
    chips.replaceChildren(
      ...on.map(({ text, button: from }) => {
        const chip = documentRef.createElement('button');
        chip.type = 'button';
        chip.className = 'mode-chip';
        chip.textContent = text;
        chip.setAttribute('aria-label', `Quitar: ${text}`);
        chip.title = from.title;
        chip.addEventListener('click', () => from.click());
        return chip;
      }),
    );
  }

  return { close, sync };
}

export { mountComposerMenu };
