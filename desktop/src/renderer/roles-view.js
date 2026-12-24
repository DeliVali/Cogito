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
    architect: 'Lee, decide y cierra el plan',
    researcher: 'Busca varias cosas a la vez y le informa al Arquitecto',
    implementer: 'Escribe el código y lo hace correr',
    verifier: 'Corre las pruebas y revisa los cambios contra el plan',
    image: 'Genera imágenes',
    video: 'Genera video',
    model3d: 'Genera modelos 3D, de un texto o de una imagen',
    audio: 'Genera música, canciones y efectos de sonido',
    voice: 'Lee un texto en voz alta y lo guarda, con una o varias voces',
  },
  places: 'Puestos',
  hint: 'Cada puesto puede usar un modelo distinto. Sin elegir, usan el del menú.',
  served: (label) => (label ? `El del menú (${label})` : 'El del menú'),
  media: 'Multimedia',
  mediaHint: 'Cogito genera sin preguntar hasta el tope de tu llave, con el precio a la vista.',
  openPlaces: 'El modelo de cada puesto',
  setCeiling: 'Ponerle un tope',
  makingNow: 'Generando',
  kinds: { image: 'Imágenes', video: 'Video', model3d: '3D', audio: 'Audio', voice: 'Voz' },
  none: 'Sin elegir',
  // With none chosen, 3D stays with the generator `blender` installs.
  usual: { model3d: 'TRELLIS, en Blender' },
  sees: 've imágenes',
  local: 'LOCAL',
  api: 'API',
  oneCard: 'Dos modelos locales distintos no caben a la vez: Cogito descarga uno y carga el otro al cambiar de puesto, y eso tarda.',
  problems: {
    gone: 'Ese modelo ya no está en el menú. Usa el del menú.',
    other: 'A ese modelo le falta su llave o su instalación. Usa el del menú.',
  },
  mediaProblem: 'A ese modelo le falta su llave. Conéctala con /connect.',
  mediaNeedsKey: {
    image: 'Conecta OpenRouter con /connect para elegir uno.',
    video: 'Conecta OpenRouter con /connect para elegir uno.',
    model3d: 'Conecta Tripo o Meshy con /connect para elegir otro.',
    audio: 'Conecta OpenRouter o ElevenLabs con /connect para elegir uno.',
    voice: 'Conecta OpenRouter con /connect para elegir uno.',
  },
  install: (size) => `Falta descargarla: ${size}.`,
  installGo: 'Descargar',
  installing: (part) => (part >= 90 ? 'Preparándola…' : part ? `Descargando… ${part} %` : 'Descargando…'),
  installFailed: 'No se pudo descargar.',
  talk: 'Que Cogito te hable y te escuche',
  talkWhat: 'Usa esta voz y tu micrófono cuando le pidas hablar. Lo que dices se escribe en tu equipo.',
  talkCharged: 'Con una voz de API, cada frase que diga se cobra.',
  listenMissing: (size) => `Para escucharte falta descargar ${size}.`,
  voice: 'Voz',
  voiceUsual: 'La primera de la lista',
  speed: 'Velocidad',
  listen: (price) => (/US\$/.test(price || '') ? `Escuchar · ${price}` : 'Escuchar'),
  listening: 'Un momento…',
  languages: (list) => (list.some((tag) => tag.toLowerCase().startsWith('es')) ? 'Habla español' : `Idiomas: ${list.slice(0, 6).join(', ')}`),
  voiceFailed: 'No se pudo oír esta voz.',
  mediaFailed: 'No se pudo leer la lista de modelos.',
  mediaLoading: 'Leyendo la lista…',
  failed: 'No se pudo cambiar.',
  offline: 'Sin internet. Cogito espera y sigue solo cuando vuelva.',
  online: 'Volvió la conexión.',
  loading: (label) => `Cargando ${label}…`,
  modelFailed: (label) => `No se pudo cargar ${label}. Sigue el modelo del menú.`,
  mode: { research: 'Investigación', build: 'Desarrollo' },
  plan: 'Plan',
  planAgain: 'Sigue el plan anterior',
  constraints: 'Restricciones',
  design: 'Diseño',
  checks: 'Comprobaciones',
  approved: 'Aprobado para commit',
  approvedPlain: 'Aprobado',
  returned: (round, limit) => (round && limit ? `De vuelta al Implementador · ${round} de ${limit}` : 'De vuelta al Implementador'),
  rejected: 'No aprobado',
  noVerdict: 'El Verificador no dio un veredicto',
  failures: (count) => (count === 1 ? '1 fallo' : `${count} fallos`),
  files: (count) => (count === 1 ? '1 archivo' : `${count} archivos`),
  passed: (count) => (count === 1 ? '1 comprobación pasó' : `${count} comprobaciones pasaron`),
  notRun: (count) => (count === 1 ? '1 no se pudo correr aquí' : `${count} no se pudieron correr aquí`),
  commit: 'Hacer commit',
  committing: 'Haciendo commit…',
  committed: (text) => `Commit ${text}`,
  commitMessage: 'Mensaje del commit',
  commitProblems: {
    changed: 'Un archivo cambió después de la revisión. Usa /audit otra vez.',
    not_approved: 'Ya no hay nada aprobado que guardar.',
    git: 'Git no hizo el commit.',
  },
  fix: 'Que lo corrija',
  fixMessage: 'Corrige lo que encontró el Verificador.',
  reviewing: 'Revisando los cambios sin commit…',
  nothingToAudit: 'No hay cambios sin commit que revisar.',
  goalSet: 'El Verificador podrá devolver el trabajo hasta que pase, 12 veces como máximo.',
};

/** What the Verifier looks at now, from a subagent's `tool_start`. */
function looking(event) {
  const target = event.target || {};
  return (Array.isArray(target.paths) && target.paths[0]) || target.pattern || target.query || target.url || '';
}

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
  if (event.approved === true) return { tone: 'ok', title: files.length ? COPY.approved : COPY.approvedPlain, facts, failures, open: false };
  if (event.approved === false) {
    return { tone: event.returned ? 'back' : 'bad', title: event.returned ? COPY.returned(event.round, event.limit) : COPY.rejected, facts, failures, open: !event.returned };
  }
  return { tone: 'bad', title: COPY.noVerdict, facts, failures, open: false };
}

/** The choices of a working place: `[{group, options: [{value, label}]}]`, from `GET /models`. */
function workingChoices(catalog, servedLabel) {
  const groups = ((catalog && catalog.groups) || [])
    .map((group) => ({
      group: group.origin === 'local' ? COPY.local : COPY.api,
      options: (group.models || []).filter((m) => !m.missing).map((m) => ({ value: m.id, label: m.vision ? `${m.label} · ${COPY.sees}` : m.label })),
    }))
    .filter((group) => group.options.length);
  return [{ group: '', options: [{ value: '', label: COPY.served(servedLabel) }] }, ...groups];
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

export { COPY, ROLES, auditModel, looking, swapsLocal, voiceChoices, workingChoices };
