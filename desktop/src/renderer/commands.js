'use strict';

/**
 * The composer's `/` palette and the panel its commands answer in. Both open over the
 * thread, on top of the message field, so a command never leaves anything in the
 * conversation.
 *
 *   const commands = createCommands({ input, host, button, skills, run, onSkill, play });
 *   commands.take(text)   // true when the message was a command and has been handled
 *   commands.panel(title, ...content)   // `{body, title, close, shown}`
 *
 * `run(name, arg)` does the command. `skills()` lists the project's skills, and `onSkill`
 * activates one, so `/` reaches them too.
 */

import { COPY, matches, parse, typing } from './commands-view.js';
import { escapeControlChars } from './sanitize.js';

function createCommands({ input, host, button = null, skills = () => [], refreshSkills = () => {}, canUse = () => true, run, onSkill, play = () => {} }, documentRef = document) {
  const el = (tag, className, text) => {
    const node = documentRef.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = escapeControlChars(String(text));
    return node;
  };

  // -- the list -----------------------------------------------------------------------------

  const list = el('div', 'commands-list soft-scroll');
  list.id = 'commands-list';
  list.setAttribute('role', 'listbox');
  list.hidden = true;
  host.append(list);
  let rows = [];
  let at = 0;
  /** Escape closed the list for the word being typed: it stays closed until it changes. */
  let dismissed = null;

  function hide() {
    if (list.hidden) return;
    list.hidden = true;
    rows = [];
    input.removeAttribute('aria-activedescendant');
    input.removeAttribute('aria-controls');
  }

  function mark(next) {
    at = Math.max(0, Math.min(rows.length - 1, next));
    rows.forEach((row, index) => {
      row.node.setAttribute('aria-selected', String(index === at));
      if (index === at) {
        row.node.scrollIntoView({ block: 'nearest' });
        input.setAttribute('aria-activedescendant', row.node.id);
      }
    });
  }

  function draw() {
    const word = canUse() ? typing(input.value) : null;
    if (word === null || word === dismissed) {
      if (word === null) dismissed = null;
      hide();
      return;
    }
    dismissed = null;
    const found = matches(word, skills());
    if (!found.length) {
      hide();
      return;
    }
    let kind = null;
    const nodes = [];
    rows = found.map((item, index) => {
      const heading = item.kind === 'command' ? COPY.groups[item.group] : COPY.skills;
      if (heading !== kind) {
        kind = heading;
        nodes.push(el('span', 'commands-heading', heading));
      }
      const node = el('div', 'commands-item');
      node.id = `commands-item-${index}`;
      node.setAttribute('role', 'option');
      const name = el('span', 'commands-name', `/${item.name}`);
      if (item.arg) name.append(el('span', 'commands-arg', ` ${item.arg}`));
      node.append(name, el('span', 'commands-text', item.text));
      // `mousedown`, so the message field never loses the focus.
      node.addEventListener('mousedown', (event) => {
        event.preventDefault();
        choose(item);
      });
      node.addEventListener('mousemove', () => {
        if (at !== index) mark(index);
      });
      nodes.push(node);
      return { item, node };
    });
    list.replaceChildren(...nodes);
    list.hidden = false;
    input.setAttribute('aria-controls', list.id);
    // Enter takes the one whose name is being typed, before one found by its description.
    mark(Math.max(0, found.findIndex((item) => item.name.startsWith(word))));
  }

  function write(text) {
    input.value = text;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.setSelectionRange(text.length, text.length);
  }

  function choose(item) {
    play('select');
    if (item.kind === 'command' && item.needs) {
      write(`/${item.name} `);
      return;
    }
    write('');
    if (item.kind === 'skill') onSkill(item.name);
    else run(item.name, '');
  }

  input.addEventListener('input', draw);
  input.addEventListener('blur', hide);
  // Before the composer's own Enter, which would send the text.
  input.addEventListener(
    'keydown',
    (event) => {
      if (event.isComposing) return;
      if (event.key === 'Escape' && panel) {
        event.preventDefault();
        panel.close();
        return;
      }
      if (list.hidden) return;
      const stop = () => {
        event.preventDefault();
        event.stopImmediatePropagation();
      };
      if (event.key === 'ArrowDown') {
        stop();
        mark(at + 1 >= rows.length ? 0 : at + 1);
      } else if (event.key === 'ArrowUp') {
        stop();
        mark(at === 0 ? rows.length - 1 : at - 1);
      } else if (event.key === 'Tab' && !event.shiftKey) {
        stop();
        write(`/${rows[at].item.name} `);
      } else if (event.key === 'Enter' && !event.shiftKey) {
        stop();
        choose(rows[at].item);
      } else if (event.key === 'Escape') {
        stop();
        dismissed = typing(input.value);
        hide();
      }
    },
    true,
  );

  if (button) {
    button.addEventListener('click', () => {
      if (!canUse()) return;
      refreshSkills();
      input.focus();
      if (!list.hidden) {
        write('');
        return;
      }
      if (!input.value.trim()) write('/');
    });
  }

  // -- the panel --------------------------------------------------------------------------------

  let panel = null;

  /** Opens the panel, over any other one. `body` takes what the command shows. */
  function open(title, ...content) {
    if (panel) panel.close({ quiet: true });
    const node = el('section', 'commands-panel');
    node.setAttribute('role', 'region');
    const head = el('div', 'commands-panel-head');
    const heading = el('span', 'commands-panel-title', title);
    const shut = el('button', 'commands-panel-close', '✕');
    shut.type = 'button';
    shut.setAttribute('aria-label', COPY.close);
    head.append(heading, shut);
    const body = el('div', 'commands-panel-body soft-scroll');
    body.setAttribute('aria-live', 'polite');
    body.append(...content);
    node.append(head, body);
    host.append(node);
    const handle = {
      body,
      shown: () => panel === handle,
      title: (text) => (heading.textContent = escapeControlChars(String(text))),
      close({ quiet = false } = {}) {
        if (panel !== handle) return;
        panel = null;
        node.remove();
        if (!quiet) {
          play('close');
          input.focus();
        }
      },
    };
    shut.addEventListener('click', () => handle.close());
    node.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') handle.close();
    });
    panel = handle;
    return handle;
  }

  /** One sentence in the panel. */
  const say = (title, text) => open(title, el('p', 'commands-line', text));

  /** `text` is about to be sent. True when it was a command: it has run, or says why not. */
  function take(text) {
    const read = parse(text, skills());
    if (!read) return false;
    if (read.unknown) {
      say(`/${read.unknown}`, COPY.none(read.unknown));
      return true;
    }
    write('');
    if (read.skill) {
      onSkill(read.skill);
      if (read.arg) write(read.arg);
      return true;
    }
    run(read.name, read.arg);
    return true;
  }

  return { take, open, say, el, closePanel: () => panel && panel.close({ quiet: true }) };
}

export { createCommands };
