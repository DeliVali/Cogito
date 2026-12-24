'use strict';

/**
 * The keys panel: paste one key and Cogito says whose it is, tests it with that service and
 * keeps it; then the service's models, to add or use. Below, every service with its state
 * and how to get its key. The welcome's step 2, «Conectar otro servicio…» and `/connect` all
 * show this one (`welcome.js` gives it its frame).
 *
 * A pasted key whose service is known connects at once; a typed one waits for Enter or
 * «Conectar». The key goes to the core once and the field is emptied. Nothing the core
 * answers holds a key: a service shows its last four characters.
 *
 *   const panel = createKeysPanel(api, { play, announce, onUse, onOther, onChoice });
 *   panel.node; panel.focus(); panel.offer(key); panel.chosen(); panel.destroy();
 *
 * `api`: `{services: {list, detect, connect, models, add, remove, disconnect}, openLink}`.
 * `onUse(model)` uses a model (resolves to a sentence when it could not). `onChoice(model)`
 * hears which model the frame's own button would use.
 */

import { ABOUT, KEYS, modelFacts, modelGroups, problemView, serviceState, steps } from './keys-view.js';
import { onConfig } from './live-config.js';
import { escapeControlChars } from './sanitize.js';
import { MODEL_PICKER } from './strings.js';

function createKeysPanel(api, { play = () => {}, announce = () => {}, onUse, onOther = () => {}, onChoice = () => {} }, documentRef = document) {
  const el = (tag, className, text) => {
    const node = documentRef.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = escapeControlChars(String(text));
    return node;
  };
  const button = (className, text, onClick) => {
    const node = el('button', className, text);
    node.type = 'button';
    node.addEventListener('click', onClick);
    return node;
  };
  const asked = (promise) => Promise.resolve(promise).catch((error) => ({ error: error.message }));

  let services = [];
  let own = [];
  /** The service whose models are open: `{id, name, models}`. */
  let opened = null;
  let guide = null;
  let removing = null;
  let choice = null;
  let working = false;
  let gone = false;
  let query = '';
  let everything = false;
  /** The model servers found running on this computer (`GET /services/local`). */
  let local = [];

  const node = el('div', 'keys');
  const block = el('div', 'welcome-block');
  const label = el('label', 'welcome-label', KEYS.fieldLabel);
  const row = el('div', 'welcome-row');
  const field = el('input', 'welcome-field welcome-field--key');
  field.type = 'password';
  field.id = 'keys-field';
  field.autocomplete = 'off';
  field.spellcheck = false;
  field.placeholder = KEYS.placeholder;
  field.dataset.focus = 'key';
  label.htmlFor = field.id;
  const go = button('welcome-square welcome-square--row', KEYS.connect, () => connect());
  row.append(field, go);
  const status = el('div', 'keys-status');
  status.append(el('span', 'welcome-note', KEYS.note));
  block.append(label, row, status);
  const models = el('div', 'keys-models');
  models.hidden = true;
  const here = el('div', 'keys-services keys-local');
  here.hidden = true;
  const list = el('div', 'keys-services');
  node.append(here, block, models, list);

  // A pasted key connects by itself: the button is for one typed by hand.
  go.hidden = true;
  field.addEventListener('input', () => {
    go.hidden = !field.value.trim();
  });
  field.addEventListener('paste', () => setTimeout(() => connect({ pasted: true }), 0));
  field.addEventListener('input', () => {
    if (!working && status.dataset.state) say(null);
  });
  field.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.isComposing) return;
    event.preventDefault();
    connect();
  });

  // -- what happened with the key ---------------------------------------------------------

  function say(state, ...content) {
    if (state) status.dataset.state = state;
    else delete status.dataset.state;
    field.dataset.state = state === 'fail' ? 'fail' : state === 'ok' ? 'ok' : 'idle';
    status.replaceChildren(...(content.length ? content : [el('span', 'welcome-note', KEYS.note)]));
  }

  function busy(text) {
    const line = el('span', 'welcome-testing');
    line.append(el('span', 'welcome-spinner'), documentRef.createTextNode(text));
    announce(text);
    return line;
  }

  function problem(answer) {
    const view = problemView(answer, services);
    const card = el('div', 'welcome-error');
    const title = el('span', 'welcome-error-title');
    title.append(el('span', 'welcome-error-dot'), documentRef.createTextNode(view.title));
    card.append(title);
    if (view.desc) card.append(el('span', 'welcome-error-desc', view.desc));
    if (view.log.length) {
      const log = el('span', 'welcome-error-log soft-scroll', view.log.join('\n'));
      log.hidden = true;
      const toggle = button('welcome-link welcome-error-detail-toggle', MODEL_PICKER.technicalDetail, () => {
        log.hidden = !log.hidden;
        toggle.setAttribute('aria-expanded', String(!log.hidden));
      });
      toggle.setAttribute('aria-expanded', 'false');
      card.append(toggle, log);
    }
    if (view.link) {
      const actions = el('span', 'welcome-error-actions');
      actions.append(button('welcome-link', KEYS.open, () => api.openLink(view.link)));
      card.append(actions);
    }
    play('close');
    announce([view.title, view.desc].filter(Boolean).join('. '));
    say('fail', card);
  }

  function askWhose(key, candidates) {
    const ask = el('div', 'keys-whose');
    ask.append(el('span', 'keys-ask', KEYS.whose));
    for (const candidate of candidates) {
      ask.append(
        button('welcome-square welcome-square--small', candidate.name, () => {
          if (candidate.id === 'other') onOther(key);
          else connect({ service: candidate.id });
        }),
      );
    }
    announce(KEYS.whose);
    say('ask', ask);
    ask.querySelector('button').focus();
  }

  async function connect({ pasted = false, service } = {}) {
    if (working) return;
    const key = field.value.trim();
    if (!key) {
      field.focus();
      return;
    }
    working = true;
    let answer;
    try {
      say('busy', busy(KEYS.testing('')));
      const whose = await asked(api.services.detect(key));
      if (gone) return;
      const candidates = whose.candidates || [];
      if (whose.problem || whose.error) {
        // Pasted text that is no key may be half of one: say so, never clear it.
        problem(whose);
        return;
      }
      if (!whose.service && !service) {
        askWhose(key, candidates);
        return;
      }
      const known = services.find((s) => s.id === (whose.service || service));
      say('busy', busy(KEYS.testing(known ? known.name : '')));
      if (!pasted) play('click');
      answer = await asked(api.services.connect(key, whose.service ? undefined : service));
      if (gone) return;
      if (!answer.ok) {
        problem(answer);
        return;
      }
    } finally {
      working = false;
    }
    field.value = '';
    go.hidden = true;
    guide = null;
    play('done');
    say('ok', el('span', 'welcome-ok', KEYS.connected(answer.name)));
    announce(KEYS.connected(answer.name));
    if (answer.kind === 'models') {
      showModels({ id: answer.service, name: answer.name, models: answer.models || [] });
      const first = (answer.models || []).find((m) => m.id === answer.suggested);
      if (first && first.entry) choose({ id: first.entry, label: first.label });
    }
    await refresh();
  }

  // -- a service's models -------------------------------------------------------------------

  function choose(model) {
    choice = model;
    onChoice(model);
    drawRows();
  }

  function showModels(next) {
    opened = next;
    everything = false;
    query = '';
    models.hidden = !next;
    models.replaceChildren();
    if (!next) return;
    const head = el('div', 'keys-models-head');
    head.append(el('span', 'welcome-label', `${KEYS.models.toUpperCase()} · ${next.name.toUpperCase()}`));
    models.append(head);
    if (next.models.length > 8) {
      const search = el('input', 'welcome-field keys-search');
      search.type = 'search';
      search.placeholder = KEYS.search;
      search.setAttribute('aria-label', KEYS.search);
      search.addEventListener('input', () => {
        query = search.value;
        drawRows();
      });
      models.append(search);
    }
    const rows = el('div', 'keys-rows soft-scroll');
    models.append(rows);
    drawRows();
  }

  function drawRows() {
    const rows = models.querySelector('.keys-rows');
    if (!opened || !rows) return;
    const { groups, more } = modelGroups(opened.models, query);
    const out = [];
    for (const group of groups) {
      if (group.title) out.push(el('span', 'keys-group', group.title));
      for (const model of group.models) out.push(modelRow(model));
    }
    if (!groups.length) out.push(el('span', 'keys-group', KEYS.noModels));
    if (more > 0) out.push(el('span', 'keys-group', KEYS.more(more)));
    const at = rows.scrollTop;
    rows.replaceChildren(...out);
    rows.scrollTop = at;
  }

  function modelRow(model) {
    const line = el('div', 'keys-model');
    if (choice && model.entry === choice.id) line.classList.add('is-chosen');
    const tick = el('input', 'keys-tick');
    tick.type = 'checkbox';
    tick.checked = Boolean(model.entry);
    tick.setAttribute('aria-label', KEYS.inMenu(model.label));
    tick.addEventListener('change', () => toggle(model, tick));
    const text = el('span', 'keys-model-text');
    text.append(el('span', 'keys-model-name', model.label), el('span', 'keys-model-facts', modelFacts(model) || model.id));
    text.title = escapeControlChars(model.id);
    line.append(tick, text);
    const active = activeId() !== null && model.entry === activeId();
    const use = button('welcome-square welcome-square--small', active ? KEYS.inUse : KEYS.use, () => useModel(model, use));
    use.disabled = active;
    line.append(use);
    return line;
  }

  const activeId = () => {
    for (const entry of [...services.flatMap((s) => s.models || []), ...own]) if (entry.active) return entry.id;
    return null;
  };

  async function added(model) {
    if (model.entry) return { id: model.entry, label: model.label };
    const answer = await asked(api.services.add(opened.id, model.id));
    if (!answer.model) {
      problem({ ...answer, service: opened && opened.id });
      return null;
    }
    model.entry = answer.model.id;
    return { id: answer.model.id, label: answer.model.label || model.label };
  }

  async function toggle(model, tick) {
    play('select');
    if (tick.checked) {
      const entry = await added(model);
      if (gone) return;
      if (entry) choose(entry);
      else tick.checked = false;
      return;
    }
    if (!(await removeEntry(model.entry, model.label))) {
      tick.checked = true;
      return;
    }
    model.entry = null;
    if (!gone) drawRows();
  }

  async function removeEntry(id, name) {
    const answer = await asked(api.services.remove(id));
    if (gone) return false;
    if (!answer.ok) {
      play('close');
      say('note', el('span', 'keys-ask', answer.problem === 'in_use' ? KEYS.inUseRemove(name) : String(answer.error || '')));
      return false;
    }
    if (choice && choice.id === id) choose(null);
    return true;
  }

  async function useModel(model, control) {
    if (working) return;
    working = true;
    control.textContent = KEYS.loading;
    const entry = await added(model);
    const refused = entry ? await onUse(entry) : null;
    working = false;
    if (gone) return;
    if (refused) say('note', el('span', 'keys-ask', refused));
    drawRows();
  }

  // -- the services ----------------------------------------------------------------------------

  function serviceRow(service) {
    const line = el('div', 'keys-service');
    line.dataset.connected = String(service.connected);
    const head = el('div', 'keys-service-head');
    head.append(el('span', 'keys-dot'), el('span', 'keys-service-name', service.name), el('span', 'keys-service-state', serviceState(service)));
    if (service.connected) {
      if (service.kind === 'models') head.append(button('welcome-link', KEYS.models, () => openModels(service)));
      if (service.where === 'app') {
        head.append(
          button('welcome-link', KEYS.remove, () => {
            removing = removing === service.id ? null : service.id;
            drawServices();
          }),
        );
      }
    } else {
      const open = guide === service.id;
      const toggle = button('welcome-link', open ? KEYS.hide : KEYS.get, () => {
        play(open ? 'close' : 'open');
        guide = open ? null : service.id;
        drawServices();
        list.querySelector(`[data-guide="${service.id}"]`)?.focus();
      });
      toggle.dataset.guide = service.id;
      toggle.setAttribute('aria-expanded', String(open));
      toggle.setAttribute('aria-label', `${open ? KEYS.hide : KEYS.get}: ${service.name}`);
      head.append(toggle);
    }
    line.append(head);
    if (!service.connected && guide === service.id) line.append(guideNode(service));
    if (service.connected && removing === service.id) line.append(removeNode(service));
    return line;
  }

  function guideNode(service) {
    const box = el('div', 'keys-guide');
    if (ABOUT[service.id]) box.append(el('span', 'keys-about', ABOUT[service.id]));
    const ordered = el('ol', 'keys-steps');
    for (const step of steps(service)) ordered.append(el('li', '', step));
    box.append(ordered);
    if (service.key_page) {
      box.append(
        button('welcome-square welcome-square--small', KEYS.open, () => {
          play('click');
          api.openLink(`key:${service.id}`);
          field.focus();
        }),
      );
    }
    return box;
  }

  function removeNode(service) {
    const box = el('div', 'keys-whose');
    box.append(
      el('span', 'keys-ask', KEYS.removeAsk(service.name, (service.models || []).length)),
      button('welcome-square welcome-square--small', KEYS.remove, async () => {
        const answer = await asked(api.services.disconnect(service.id));
        if (gone) return;
        removing = null;
        if (!answer.ok) {
          play('close');
          say('note', el('span', 'keys-ask', answer.problem === 'in_use' ? KEYS.inUseRemove(answer.model.label) : String(answer.error || '')));
        } else {
          play('select');
          if (opened && opened.id === service.id) showModels(null);
          if (choice) choose(null);
        }
        await refresh();
      }),
      button('welcome-square welcome-square--small', KEYS.cancel, () => {
        removing = null;
        drawServices();
      }),
    );
    return box;
  }

  async function openModels(service) {
    if (opened && opened.id === service.id) {
      play('close');
      showModels(null);
      drawServices();
      return;
    }
    play('open');
    showModels({ id: service.id, name: service.name, models: [] });
    models.querySelector('.keys-rows').replaceChildren(busy(KEYS.loading));
    const answer = await asked(api.services.models(service.id));
    if (gone || !opened || opened.id !== service.id) return;
    if (!answer.ok) {
      showModels(null);
      problem({ ...answer, service: service.id });
      return;
    }
    showModels({ id: service.id, name: service.name, models: answer.models || [] });
    drawServices();
  }

  /** What runs on this computer, ready to use with a press: it needs no key at all. */
  function drawLocal() {
    here.hidden = !local.length;
    const rows = local.flatMap((server) =>
      server.models.slice(0, 4).map((model) => {
        const line = el('div', 'keys-service');
        line.dataset.connected = 'true';
        const row = el('div', 'keys-service-head');
        line.append(row);
        const use = button('welcome-square', KEYS.use, async () => {
          if (working) return;
          working = true;
          use.textContent = KEYS.loading;
          const answer = await asked(api.services.addLocal(server.base_url, model));
          const refused = answer.model ? await onUse(answer.model) : String(answer.error || '');
          working = false;
          if (gone) return;
          if (refused) say('note', el('span', 'keys-ask', refused));
          refresh();
        });
        row.append(el('span', 'keys-dot'), el('span', 'keys-service-name', `${model}`), el('span', 'keys-service-state', server.name), use);
        return line;
      }),
    );
    here.replaceChildren(el('span', 'welcome-label', KEYS.localLabel), ...rows, el('span', 'welcome-note', KEYS.localNote));
  }

  function drawServices() {
    // The connected ones first, so what is set up is seen without reading the list.
    const sorted = [...services].sort((a, b) => Number(b.connected) - Number(a.connected));
    // With models to choose from, the services without a key step back, so the choice and
    // the button that goes on fit in one window.
    const first = !services.some((s) => s.connected);
    if ((opened || first) && !everything) {
      const more = button('welcome-link keys-other', KEYS.others, () => {
        everything = true;
        drawServices();
      });
      // Nothing connected yet: the three a person is likeliest to have, then the rest.
      const shown = first ? services.slice(0, 3) : sorted.filter((s) => s.connected);
      const own = first ? [button('welcome-link keys-other', KEYS.other, () => onOther(''))] : [];
      if (own.length) own[0].dataset.focus = 'other';
      list.replaceChildren(el('span', 'welcome-label', KEYS.servicesLabel), ...(first ? [el('span', 'welcome-note', KEYS.which)] : []), ...shown.map(serviceRow), more, ...own);
      return;
    }
    const other = button('welcome-link keys-other', KEYS.other, () => onOther(''));
    other.dataset.focus = 'other';
    list.replaceChildren(el('span', 'welcome-label', KEYS.servicesLabel), ...sorted.map(serviceRow), other);
  }

  async function refresh() {
    const answer = await asked(api.services.list());
    if (gone || !Array.isArray(answer.services)) return;
    services = answer.services;
    own = answer.own || [];
    drawServices();
    drawRows();
    if (!api.services.local) return;
    const found = await asked(api.services.local());
    if (gone || !Array.isArray(found.servers)) return;
    local = found.servers;
    drawLocal();
  }

  const stop = onConfig(['keys', 'models'], () => {
    if (!working) refresh();
  });

  return {
    node,
    ready: refresh(),
    focus: () => field.focus({ preventScroll: true }),
    /** A key that came from elsewhere (typed in the message field by mistake). */
    offer(key) {
      field.value = key;
      connect({ pasted: true });
    },
    chosen: () => choice,
    destroy() {
      gone = true;
      field.value = '';
      go.hidden = true;
      stop();
    },
  };
}

export { createKeysPanel };
