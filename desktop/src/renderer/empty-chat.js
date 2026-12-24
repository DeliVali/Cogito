'use strict';

/**
 * What a session with no messages shows: a greeting by the person's name and three ways to
 * start. Pressing one writes it in the message field for the person to finish and send.
 */

const COPY = {
  hello: (name) => (name ? `Hola, ${name}.` : 'Hola.'),
  ask: '¿Qué hacemos en este proyecto?',
  starts: [
    ['Entender el proyecto', 'Explícame este proyecto: qué hace, cómo está organizado y cómo se corre.'],
    ['Corregir un error', 'Corrige este error y comprueba que quedó: '],
    ['Investigar antes de decidir', 'Investiga y compárame opciones para '],
  ],
  hint: 'Escribe / para ver los comandos.',
};

/** `empty()` says whether the session shown has nothing in it; `write(text)` fills the field. */
function createEmptyChat({ column, skeleton, name, empty, write }, documentRef = document) {
  const el = (tag, className, text) => {
    const node = documentRef.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  const node = el('div', 'empty-chat');
  const hello = el('div', 'empty-chat-hello');
  const starts = el('div', 'empty-chat-starts');
  for (const [label, text] of COPY.starts) {
    const button = el('button', 'empty-chat-start', label);
    button.type = 'button';
    button.addEventListener('click', () => write(text));
    starts.append(button);
  }
  node.append(hello, el('div', 'empty-chat-ask', COPY.ask), starts, el('div', 'empty-chat-hint', COPY.hint));

  function sync() {
    // Under the skeleton as it fades, not after it.
    const read = skeleton.hidden || skeleton.classList.contains('is-leaving');
    const show = !column.childElementCount && read && empty();
    if (!show) {
      node.remove();
      return;
    }
    hello.textContent = COPY.hello(name());
    if (!node.isConnected) column.after(node);
  }
  const watch = new MutationObserver(sync);
  watch.observe(column, { childList: true });
  watch.observe(skeleton, { attributes: true, attributeFilter: ['hidden', 'class'] });
  return { sync };
}

export { createEmptyChat };
