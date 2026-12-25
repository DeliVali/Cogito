'use strict';

/**
 * The three roles and the places as data: their names, the model each may take, and what the
 * window says about them. Pure; `roles.js` draws it. The core decides everything else
 * (`core/cogito/loop/crew.py`, `server/roles.py`).
 */

const ROLES = {
  architect: 'Arquitecto',
  researcher: 'Investigador',
  implementer: 'Implementador',
  verifier: 'Verificador',
  image: 'Imágenes',
  video: 'Video',
  model3d: '3D',
  audio: 'Audio',
  voice: 'Voz',
};

const COPY = {
  what: {
    architect: 'Analiza el proyecto y define el plan',
    researcher: 'Busca información para el Arquitecto',
    implementer: 'Escribe y ejecuta el código',
    verifier: 'Ejecuta las pruebas y revisa los cambios',
    image: 'Genera imágenes',
    video: 'Genera video',
    model3d: 'Genera modelos 3D',
    audio: 'Genera música y efectos de sonido',
    voice: 'Convierte texto en voz',
  },
  places: 'Puestos',
  same: 'El mismo del Arquitecto',
  search: 'Buscar modelo',
  models: 'Modelos',
  noMatch: 'Sin resultados',
  busy: 'El modelo se puede cambiar cuando termine el trabajo en curso.',
  loadingModel: 'Cargando…',
  connect: 'Conectar servicio',
  media: 'Multimedia',
  mediaHint: 'Se genera sin confirmación hasta el límite de gasto de la clave.',
  openPlaces: 'El modelo de cada puesto',
  setCeiling: 'Definir límite',
  none: 'Sin elegir',
  // With none chosen, 3D stays with the generator `blender` installs.
  usual: { model3d: 'TRELLIS, en Blender' },
  sees: 'admite imágenes',
  local: 'Local',
  api: 'API',
  oneCard: 'Con dos modelos locales distintos, cada cambio de puesto vuelve a cargar el modelo y tarda más.',
  problems: {
    gone: 'El modelo ya no está disponible. Se usa el del Arquitecto.',
    other: 'Al modelo le falta la clave o la instalación. Se usa el del Arquitecto.',
  },
  mediaProblem: 'Falta la clave de API. Agregar con /connect.',
  mediaNeedsKey: {
    image: 'Requiere una clave de OpenRouter (/connect).',
    video: 'Requiere una clave de OpenRouter (/connect).',
    model3d: 'Requiere una clave de Tripo o Meshy (/connect).',
    audio: 'Requiere una clave de OpenRouter o ElevenLabs (/connect).',
    voice: 'Requiere una clave de OpenRouter (/connect).',
  },
  install: (size) => `Requiere descarga (${size}).`,
  installGo: 'Descargar',
  installing: (part) => (part >= 90 ? 'Preparando…' : part ? `Descargando… ${part} %` : 'Descargando…'),
  installFailed: 'No se pudo descargar.',
  talk: 'Conversación por voz',
  talkWhat: 'Usa esta voz y el micrófono. El dictado se procesa en este equipo.',
  talkCharged: 'Las voces por API tienen costo por uso.',
  listenMissing: (size) => `El dictado requiere descarga (${size}).`,
  voice: 'Voz',
  voiceUsual: 'La primera de la lista',
  speed: 'Velocidad',
  listen: (price) => (/US\$/.test(price || '') ? `Escuchar · ${price}` : 'Escuchar'),
  listening: 'Cargando…',
  languages: (list) => (list.some((tag) => tag.toLowerCase().startsWith('es')) ? 'Habla español' : `Idiomas: ${list.slice(0, 6).join(', ')}`),
  voiceFailed: 'No se pudo reproducir la voz.',
  mediaFailed: 'No se pudo leer la lista de modelos.',
  mediaLoading: 'Leyendo la lista…',
  failed: 'No se pudo cambiar.',
  offline: 'Sin conexión. El trabajo continuará al recuperarla.',
  online: 'Conexión recuperada.',
  loading: (label) => `Cargando ${label}…`,
  modelFailed: (label) => `No se pudo cargar ${label}. Se usa el del Arquitecto.`,
  plan: 'Plan',
  planAgain: 'Sigue el plan anterior',
  constraints: 'Restricciones',
  design: 'Diseño',
  checks: 'Comprobaciones',
  approved: 'Aprobado',
  returned: (round, limit) => (round && limit ? `De vuelta al Implementador · ${round} de ${limit}` : 'De vuelta al Implementador'),
  rejected: 'No aprobado',
  noVerdict: 'Sin veredicto del Verificador',
  failures: (count) => (count === 1 ? '1 fallo' : `${count} fallos`),
  files: (count) => (count === 1 ? '1 archivo' : `${count} archivos`),
  passed: (count) => (count === 1 ? '1 comprobación pasó' : `${count} comprobaciones pasaron`),
  notRun: (count) => (count === 1 ? '1 no se pudo ejecutar' : `${count} no se pudieron ejecutar`),
  fix: 'Corregir',
  fixMessage: 'Corrige lo que encontró el Verificador.',
  reviewing: 'Revisando los cambios sin commit…',
  nothingToAudit: 'No hay cambios sin commit.',
  goalSet: 'El Verificador revisará el trabajo hasta aprobarlo, con un máximo de 12 rondas.',
};

/** A verdict as the card says it: `{tone, title, facts, open}`. */
function auditModel(event) {
  const failures = Array.isArray(event.failures) ? event.failures : [];
  const checks = Array.isArray(event.checks) ? event.checks : [];
  const files = Array.isArray(event.files) ? event.files : [];
  const facts = [];
  if (failures.length) facts.push(COPY.failures(failures.length));
  else {
    if (files.length) facts.push(COPY.files(files.length));
    const passed = checks.filter((check) => check.ok === true).length;
    const notRun = checks.filter((check) => check.ok === null).length;
    if (passed) facts.push(COPY.passed(passed));
    if (notRun) facts.push(COPY.notRun(notRun));
  }
  if (event.approved === true) return { tone: 'ok', title: COPY.approved, facts, failures, open: false };
  if (event.approved === false) {
    return { tone: event.returned ? 'back' : 'bad', title: event.returned ? COPY.returned(event.round, event.limit) : COPY.rejected, facts, failures, open: !event.returned };
  }
  return { tone: 'bad', title: COPY.noVerdict, facts, failures, open: false };
}

/** What a working place may take: `[{value, label, sub, local}]`, from `GET /models`. The
 * Architect's is the main model, which the other places follow until they are given their own. */
function workingChoices(catalog, place) {
  const models = ((catalog && catalog.groups) || []).flatMap((group) =>
    (group.models || [])
      .filter((m) => !m.missing)
      .map((m) => ({ value: m.id, label: m.label || m.id, local: group.origin === 'local', sub: [m.service || (group.origin === 'local' ? COPY.local : COPY.api), m.vision ? COPY.sees : ''].filter(Boolean).join(' · ') })),
  );
  if (place === 'architect') return models;
  const main = models.find((m) => catalog && m.value === catalog.active);
  return [{ value: '', label: COPY.same, sub: main ? main.label : '', local: Boolean(main && main.local) }, ...models];
}

/** Voice ids grouped by the language they carry, Spanish first: `es-MX-Jorge:MAI`, `ef_dora`
 * (Kokoro's `e`), `aura-2-celeste-es`. The rest keep the service's order. */
function voiceChoices(names) {
  const spanish = (name) => /(^|[-_])(es|spanish)([-_]|$)/i.test(name) || /^e[fm]_/.test(name);
  const first = names.filter(spanish);
  if (!first.length || first.length === names.length) return [{ group: '', options: names.map((name) => ({ value: name, label: name })) }];
  const rest = names.filter((name) => !spanish(name));
  return [
    { group: 'En español', options: first.map((name) => ({ value: name, label: name })) },
    { group: 'Las demás', options: rest.map((name) => ({ value: name, label: name })) },
  ];
}

/** Whether the places as chosen make the card load one local model after another. */
function swapsLocal(places, catalog) {
  const local = new Set((((catalog && catalog.groups) || []).find((g) => g.origin === 'local') || { models: [] }).models.map((m) => m.id));
  const used = new Set(places.filter((p) => p.place !== 'researcher' && p.model && local.has(p.model.id)).map((p) => p.model.id));
  return used.size > 1;
}

export { COPY, ROLES, auditModel, swapsLocal, voiceChoices, workingChoices };
