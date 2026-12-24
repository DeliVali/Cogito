'use strict';

/**
 * The keys panel as data: its texts, the steps to get each service's key, and what an
 * answer from the core shows. Pure; `keys.js` draws it.
 */

import { failureView } from './welcome-view.js';

const KEYS = {
  heading: 'Elige con qué trabajar',
  fieldLabel: 'PEGA TU LLAVE',
  placeholder: 'De OpenRouter, Claude, OpenAI…',
  connect: 'Conectar',
  note: 'Cogito reconoce de quién es y la guarda solo en este equipo.',
  servicesLabel: 'SERVICIOS',
  localLabel: 'ENCONTRADO EN ESTE EQUIPO',
  localNote: 'Gratis y sin internet.',
  which: '¿No tienes ninguna? Con una de OpenRouter usas modelos de casi todas las empresas.',
  get: 'Obtener llave',
  hide: 'Ocultar',
  others: 'Ver los demás servicios',
  open: 'Abrir su página ↗',
  models: 'Modelos',
  remove: 'Quitar',
  cancel: 'Cancelar',
  use: 'Usar',
  inUse: 'En uso',
  loading: 'Cargando…',
  search: 'Buscar un modelo',
  popular: 'Los más usados para programar',
  newest: 'Los más nuevos',
  rest: 'Todos',
  own: 'EN ESTE EQUIPO Y OTROS SERVIDORES',
  other: 'Modelo local u otro servidor…',
  back: 'Con una llave',
  whose: '¿De quién es esta llave?',
  noModels: 'Ningún modelo con ese nombre.',
  more: (count) => `${count} más. Escribe para buscarlos.`,
  testing: (name) => (name ? `Es de ${name}. Probándola…` : 'Reconociendo la llave…'),
  connected: (name) => `✓ ${name} conectado`,
  inMenu: (label) => `${label}, en tu menú de modelos`,
  removeAsk: (name, count) =>
    count ? `¿Quitar la llave de ${name} y sus ${count === 1 ? 'modelo' : `${count} modelos`}?` : `¿Quitar la llave de ${name}?`,
  inUseRemove: (label) => `${label} está en uso. Elige otro modelo antes de quitarlo.`,
  busy: 'Hay una tarea en curso. Cambia de modelo cuando termine.',
};

/** What each service gives and how it is paid, in a line (their own pages, read 2026-12-24). */
const ABOUT = {
  openrouter: 'Una sola llave y un solo saldo para modelos de muchas empresas.',
  anthropic: 'La API se paga aparte: tu plan Pro o Max de Claude no sirve en otras apps.',
  openai: 'La API se paga aparte de tu plan de ChatGPT.',
  xai: 'Los modelos Grok, con saldo prepagado.',
  deepseek: 'Modelos de bajo costo, con saldo prepagado.',
  groq: 'Modelos abiertos que responden muy rápido.',
  tavily: 'Para buscar en internet. 1,000 búsquedas gratis al mes.',
  tripo: 'Modelos 3D de un texto o una imagen. Unos US$0.40 cada uno.',
  meshy: 'Modelos 3D con textura. Sus llaves piden un plan Pro.',
  elevenlabs: 'Música y efectos de sonido, por minuto. La llave necesita el permiso de leer el usuario.',
};

/** The steps to a key, for a person who has never made one. */
function steps(service) {
  return [
    'Abre su página e inicia sesión o crea tu cuenta.',
    `Crea una llave y cópiala: suele verse una sola vez.${service.looks ? ` Empieza con ${service.looks}` : ''}`,
    'Pégala aquí arriba.',
  ];
}

const PROBLEMS = {
  not_a_key: { title: 'Eso no parece una llave', desc: 'Copia la llave completa, sin espacios.' },
  subscription: {
    title: 'Ese es el acceso de tu plan de Claude',
    desc: 'Anthropic solo lo permite en sus propias apps. Para Cogito hace falta una llave de la API.',
  },
  admin: { title: 'Esa llave es de administrador', desc: 'Sirve para manejar la cuenta, no para usar modelos. Crea una normal.' },
  google: { title: 'Gemini se usa a través de OpenRouter', desc: 'Pega una llave de OpenRouter y busca «gemini» entre sus modelos.' },
};

/** The card for a key that was not kept: `{title, desc, log, link}`. */
function problemView(answer, services) {
  const service = (services || []).find((s) => s.id === answer.service) || null;
  const link = service && service.key_page ? `key:${service.id}` : null;
  if (answer.problem && PROBLEMS[answer.problem]) return { ...PROBLEMS[answer.problem], log: [], link };
  const failure = answer.failure || { kind: 'failed', log: answer.error ? [String(answer.error)] : [] };
  const view = failureView(failure, { service: service ? { id: service.id, name: service.name, keyPage: service.key_page } : null });
  return { title: view.title, desc: view.desc, log: view.log, link };
}

function short(value) {
  if (value >= 1_000_000) return `${Number((value / 1_000_000).toFixed(value % 1_000_000 ? 2 : 0))}M`;
  return `${Math.round(value / 1000)}k`;
}

function money(value) {
  return `$${Number(value.toFixed(value < 1 ? 3 : 2))}`;
}

/** A model's second line: its window and what a million tokens cost, in and out. */
function modelFacts(model) {
  const facts = [];
  if (Number.isFinite(model.ctx) && model.ctx > 0) facts.push(`${short(model.ctx)} de contexto`);
  const price = model.price;
  if (price && Number.isFinite(price.input_per_mtok) && Number.isFinite(price.output_per_mtok)) {
    facts.push(
      price.input_per_mtok === 0 && price.output_per_mtok === 0
        ? 'gratis'
        : `${money(price.input_per_mtok)} entrada, ${money(price.output_per_mtok)} salida por millón`,
    );
  }
  return facts.join(' · ');
}

/** Case, accents and separators do not matter: «sonnet 5 6» finds «claude-sonnet-5-6». */
function plain(text) {
  return String(text || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
}

const SHOWN = 40;

/** The model list's groups for a search: `{groups: [{title, models}], more}`. */
function modelGroups(models, query) {
  const words = plain(query).split(' ').filter(Boolean);
  const found = (models || []).filter((m) => {
    const text = plain(`${m.id} ${m.label}`);
    return words.every((word) => text.includes(word));
  });
  const shown = found.slice(0, SHOWN);
  const first = shown.filter((m) => m.popular || m.newest || m.entry);
  const rest = shown.filter((m) => !first.includes(m));
  const title = first.some((m) => m.popular) ? KEYS.popular : KEYS.newest;
  const groups = [];
  if (first.length) groups.push({ title: rest.length ? title : '', models: first });
  if (rest.length) groups.push({ title: first.length ? KEYS.rest : '', models: rest });
  return { groups, more: found.length - shown.length };
}

/** A service's state in its row. */
function serviceState(service) {
  if (!service.connected) return '';
  const count = (service.models || []).length;
  const parts = [service.hint || ''];
  if (service.kind === 'models') parts.push(count === 1 ? '1 modelo' : `${count} modelos`);
  else parts.push('búsqueda en internet');
  return parts.filter(Boolean).join(' · ');
}

export { ABOUT, KEYS, modelFacts, modelGroups, problemView, serviceState, steps };
