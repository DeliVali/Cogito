'use strict';

/**
 * The composer's `/` commands as data: names (in English, as every coding agent has them),
 * what each does, and how a message is read as one. Pure; `commands.js` draws it and
 * `chat.js` says what each does.
 */

/** `arg`: what goes after the name; `needs`: it cannot run without it; `group`: its heading.
 * The list and its names were chosen by the person (2026-12-24). One with no group still runs
 * and is left out of the list, because another command or the window already leads there. */
const COMMANDS = [
  { name: 'new', group: 'session', text: 'Iniciar una sesión' },
  { name: 'rewind', group: 'session', text: 'Volver a un punto anterior' },
  { name: 'compact', group: 'session', text: 'Compactar el contexto' },
  { name: 'context', group: 'session', text: 'Ver el uso del contexto' },
  { name: 'usage', group: 'session', text: 'Ver tokens y gasto' },
  { name: 'btw', group: 'session', text: 'Hacer una pregunta aparte', arg: 'pregunta', needs: true },
  { name: 'build', group: 'project', text: 'Desarrollar una tarea', arg: 'tarea', needs: true },
  { name: 'research', group: 'project', text: 'Investigar un tema', arg: 'tema', needs: true },
  { name: 'plan', group: 'project', text: 'Planificar sin hacer cambios', arg: 'tarea' },
  { name: 'goal', group: 'project', text: 'Definir un objetivo', arg: 'objetivo', needs: true },
  { name: 'diff', group: 'project', text: 'Ver los cambios' },
  { name: 'audit', group: 'project', text: 'Revisar los cambios con el Verificador' },
  { name: 'init', group: 'project', text: 'Crear las instrucciones del proyecto' },
  { name: 'memory', group: 'project', text: 'Editar las instrucciones del proyecto' },
  { name: 'image', group: 'media', text: 'Generar imágenes', arg: 'descripción', needs: true },
  { name: 'video', group: 'media', text: 'Generar un video', arg: 'descripción', needs: true },
  { name: '3d', group: 'media', text: 'Generar un modelo 3D', arg: 'descripción', needs: true },
  { name: 'audio', group: 'media', text: 'Generar música o efectos', arg: 'descripción', needs: true },
  { name: 'voice', group: 'media', text: 'Convertir texto en voz', arg: 'texto' },
  { name: 'model', group: 'settings', text: 'Cambiar de modelo', arg: 'nombre' },
  { name: 'connect', group: 'settings', text: 'Conectar un servicio' },
  { name: 'mcp', group: 'settings', text: 'Administrar servidores MCP' },
  { name: 'doctor', group: 'settings', text: 'Comprobar la instalación' },
  { name: 'roles', text: 'Elegir el modelo de cada puesto' },
  { name: 'permissions', text: 'Abrir la configuración' },
  { name: 'export', text: 'Guardar la conversación en un archivo' },
  { name: 'help', text: 'Ver todos los comandos' },
];
const LISTED = COMMANDS.filter((command) => command.group);

/** Other names people arrive with, from Claude Code, Codex and Hermes. */
const ALIASES = { clear: 'new', reset: 'new', undo: 'rewind', login: 'connect', keys: 'connect', compress: 'compact', cost: 'usage', status: 'doctor', tools: 'permissions', commands: 'help', review: 'audit', models: 'roles', img: 'image', music: 'audio', say: 'voice' };

/** What each media command asks for, as the message that is sent. */
const MAKES = {
  image: ['image', (what) => `Genera una imagen: ${what}`],
  video: ['video', (what) => `Genera un video: ${what}`],
  '3d': ['model3d', (what) => `Genera un modelo 3D: ${what}`],
  audio: ['audio', (what) => `Genera este audio: ${what}`],
  voice: ['voice', (what) => `Genera un archivo de voz que diga: ${what}`],
};

const COPY = {
  groups: { session: 'Sesión', project: 'Proyecto', media: 'Multimedia', settings: 'Configuración' },
  skills: 'Habilidades',
  none: (name) => `El comando /${name} no existe.`,
  keys: '↑↓ elegir · Tab completar · ↵ usar',
  close: 'Cerrar',
  compacting: 'Resumiendo la conversación…',
  compacted: (from, to) => (from && to ? `Conversación resumida. El contexto pasó de ${from} a unos ${to} tokens.` : 'Conversación resumida.'),
  nothingToCompact: 'No hay nada que resumir.',
  busy: 'Hay una tarea en curso. Disponible cuando termine o se detenga.',
  failed: 'No se pudo hacer.',
  context: 'Contexto',
  parts: {
    system: 'Instrucciones de Cogito',
    project: 'Instrucciones del proyecto',
    tools: 'Herramientas',
    results: 'Resultados de herramientas',
    conversation: 'Conversación',
  },
  free: 'Libre',
  compactsAt: (percent) => `La conversación se compacta al ${percent} %.`,
  aside: 'Aparte',
  asideNote: 'No se guarda en la conversación.',
  asideEmpty: 'No se pudo responder sin herramientas. Enviar como mensaje.',
  noChanges: 'No hay cambios sin commit.',
  noGit: 'Esta carpeta no es un repositorio de git.',
  noMemory: 'Este proyecto no tiene instrucciones. /init crea AGENTS.md.',
  usage: 'Uso de hoy',
  exported: (name) => `Guardada en ${name}.`,
  doctor: 'Revisión',
  help: 'Comandos',
  planOn: 'Modo plan activado.',
  planOff: 'Modo plan desactivado.',
  rewind: 'Volver a un mensaje anterior',
  noPoints: 'Esta conversación no tiene mensajes a los que volver.',
  noMaker: 'Elegir un modelo para usar este comando.',
  noModel: (name) => `No se encontró el modelo «${name}».`,
  keyFound: (name) => `El mensaje contiene una clave${name ? ` de ${name}` : ''}. No se envió.`,
  keySave: 'Guardarla y quitarla del mensaje',
  keyDrop: 'Solo quitarla',
};

/** What `/init` asks the model. In English like every other instruction the harness writes;
 * the reply follows the conversation's language. */
const INIT_PROMPT = [
  'Write AGENTS.md at the project root: what a coding agent new to this repository must know and cannot see at a glance.',
  'First read what is there: the README, the build and package files, the CI configuration, and enough code to know the structure. If AGENTS.md or CLAUDE.md exists, improve it instead of starting over.',
  'Include the exact commands to build, run, lint and test (and to run a single test), checked against the files; the architecture in a few lines; and conventions the code follows that a newcomer would get wrong.',
  'Leave out what any developer knows, file listings and generic advice. Keep it under 80 lines. Write it in the language the README uses.',
].join('\n');

const WORD = /^\/([a-z0-9][a-z0-9-]*)?$/i;

/** The command being typed: its partial name, or null when the message is not one. */
function typing(text) {
  const found = WORD.exec(String(text || ''));
  return found ? (found[1] || '').toLowerCase() : null;
}

/** A message read as a command: `{name, arg}`, `{unknown}` for a lone word after a slash
 * that names nothing, or null for an ordinary message (a path, say). */
function parse(text, skills = []) {
  const found = /^\/([a-z0-9][a-z0-9-]*)(?:\s+([\s\S]*))?$/i.exec(String(text || '').trim());
  if (!found) return null;
  const word = found[1].toLowerCase();
  const arg = (found[2] || '').trim();
  const name = ALIASES[word] || word;
  if (COMMANDS.some((command) => command.name === name)) return { name, arg };
  const skill = skills.find((s) => s.name.toLowerCase() === word);
  if (skill) return { skill: skill.name, arg };
  return arg ? null : { unknown: word };
}

/** Without accents or capitals, as people type when they search. */
const plain = (text) => String(text || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');

/** What the palette lists for a partial name: the commands that start with it, by their name
 * or another one, and from two letters on those with a word of their description that does
 * («/imagen» finds `/image`), each in its group; then the skills. */
function matches(partial, skills = []) {
  const word = plain(partial);
  const fits = (c) =>
    c.name.startsWith(word) ||
    (word && Object.entries(ALIASES).some(([from, to]) => to === c.name && from.startsWith(word))) ||
    (word.length > 1 && plain(c.text).split(' ').some((said) => said.startsWith(word)));
  return [
    ...LISTED.filter(fits).map((c) => ({ kind: 'command', ...c })),
    ...skills.filter((s) => plain(s.name).includes(word)).map((s) => ({ kind: 'skill', name: s.name, text: s.description || '' })),
  ];
}

/** The shapes of the keys people paste by mistake (`config/services.py` has the whole
 * table); long enough that ordinary text never matches. */
const KEY_SHAPES = [
  [/\bsk-ant-(?:api|admin|oat)\d*-[A-Za-z0-9_-]{40,}/, 'Claude'],
  [/\bsk-or-v1-[A-Za-z0-9]{40,}/, 'OpenRouter'],
  [/\bsk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{40,}/, 'OpenAI'],
  [/\bxai-[A-Za-z0-9]{40,}/, 'xAI'],
  [/\bgsk_[A-Za-z0-9]{40,}/, 'Groq'],
  [/\btvly-(?:dev-|prod-)?[A-Za-z0-9-]{24,}/, 'Tavily'],
  [/\bsk-[A-Za-z0-9]{32,}\b/, ''],
];

/** `{key, name, rest}` for the first key in `text`, or null. */
function findKey(text) {
  for (const [shape, name] of KEY_SHAPES) {
    const found = shape.exec(String(text || ''));
    if (found) return { key: found[0], name, rest: text.replace(found[0], '').trim() };
  }
  return null;
}

/** The conversation as Markdown, from history's items (oldest first). */
function toMarkdown(title, items) {
  const out = [`# ${title}`, ''];
  let tools = [];
  const flush = () => {
    if (tools.length) out.push(...tools.map((t) => `- \`${t}\``), '');
    tools = [];
  };
  for (const item of items) {
    if (item.type === 'user' || item.type === 'steer') {
      flush();
      out.push('## Tú', '', item.text || '', '');
    } else if (item.type === 'assistant' && item.text) {
      flush();
      out.push('## Cogito', '', item.text, '');
    } else if (item.type === 'tool') {
      tools.push([item.tool || item.name, item.target].filter(Boolean).join(' '));
    }
  }
  flush();
  return `${out.join('\n').trim()}\n`;
}

export { COMMANDS, LISTED, MAKES, COPY, INIT_PROMPT, findKey, matches, parse, toMarkdown, typing };
