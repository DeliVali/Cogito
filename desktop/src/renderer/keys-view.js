'use strict';

/**
 * The keys panel as data: its texts, the steps to get each service's key, and what an
 * answer from the core shows. Pure; `keys.js` draws it.
 */

import { failureView } from './welcome-view.js';

const KEYS = {
  heading: 'Seleccionar modelo',
  fieldLabel: 'Clave de API',
  placeholder: 'De OpenRouter, Claude, OpenAI…',
  connect: 'Conectar',
  note: 'El servicio se detecta automáticamente. La clave se guarda solo en este equipo.',
  servicesLabel: 'Servicios',
  localLabel: 'Encontrado en este equipo',
  localNote: 'Sin costo y sin conexión a internet.',
  which: 'OpenRouter da acceso a modelos de varios proveedores con una sola clave.',
  get: 'Obtener clave',
  hide: 'Ocultar',
  others: 'Ver más servicios',
  open: 'Abrir página ↗',
  models: 'Modelos',
  modelsOf: (service) => `Modelos de ${service}`,
  remove: 'Quitar',
  cancel: 'Cancelar',
  use: 'Usar',
  inUse: 'En uso',
  loading: 'Cargando…',
  search: 'Buscar un modelo',
  popular: 'Los más usados para programar',
  newest: 'Los más nuevos',
  rest: 'Todos',
  own: 'En este equipo y otros servidores',
  other: 'Modelo local u otro servidor…',
  back: 'Con una clave',
  whose: '¿De qué servicio es esta clave?',
  noModels: 'No se encontraron modelos.',
  more: (count) => `${count} más. Usar el buscador para verlos.`,
  testing: (name) => (name ? `Verificando la clave de ${name}…` : 'Verificando la clave…'),
  connected: (name) => `✓ ${name} conectado`,
  inMenu: (label) => `${label}, en el menú de modelos`,
  removeAsk: (name, count) =>
    count ? `¿Quitar la clave de ${name} y sus ${count === 1 ? 'modelo' : `${count} modelos`}?` : `¿Quitar la clave de ${name}?`,
  inUseRemove: (label) => `${label} está en uso. Para quitarlo, seleccionar otro modelo.`,
  busy: 'Hay una tarea en curso. El modelo se puede cambiar cuando termine.',
};

/** What each service gives and how it is paid, in a line (their own pages, read 2026-12-24). */
const ABOUT = {
  openrouter: 'Modelos de varios proveedores con una sola clave y un solo saldo.',
  anthropic: 'La API se cobra por separado de los planes Pro y Max.',
  openai: 'La API se cobra por separado del plan de ChatGPT.',
  xai: 'Modelos Grok. Saldo prepagado.',
  deepseek: 'Modelos de bajo costo. Saldo prepagado.',
  groq: 'Modelos abiertos de respuesta rápida.',
  tavily: 'Búsqueda en internet. 1,000 búsquedas gratis al mes.',
  tripo: 'Modelos 3D a partir de texto o imagen. Cerca de US$0.40 cada uno.',
  meshy: 'Modelos 3D con textura. Requiere un plan Pro.',
  elevenlabs: 'Música y efectos de sonido. Se cobra por minuto. La clave necesita permiso de lectura de usuario.',
};

/** The steps to a key, for a person who has never made one. */
function steps(service) {
  return [
    'Abrir la página del servicio e iniciar sesión.',
    `Crear una clave y copiarla. Solo se muestra una vez.${service.looks ? ` Empieza con ${service.looks}` : ''}`,
    'Pegar la clave en el campo de arriba.',
  ];
}

const PROBLEMS = {
  not_a_key: { title: 'La clave no es válida', desc: 'Copiar la clave completa, sin espacios.' },
  subscription: {
    title: 'El plan de Claude no se puede usar aquí',
    desc: 'Anthropic solo lo permite en sus propias aplicaciones. Se necesita una clave de API.',
  },
  admin: { title: 'Es una clave de administrador', desc: 'No da acceso a los modelos. Se necesita una clave de API estándar.' },
  google: { title: 'Gemini se usa a través de OpenRouter', desc: 'Con una clave de OpenRouter, buscar «gemini» entre sus modelos.' },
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
