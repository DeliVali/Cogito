'use strict';

/**
 * The composer's `/` commands as data: names (in English, as every coding agent has them),
 * what each does, and how a message is read as one. Pure; `commands.js` draws it and
 * `chat.js` says what each does.
 */

/** `arg`: what goes after the name; `needs`: it cannot run without it. */
const COMMANDS = [
  { name: 'connect', text: 'Conectar un servicio con su llave' },
  { name: 'model', text: 'Cambiar de modelo', arg: 'nombre' },
  { name: 'new', text: 'Empezar una sesión nueva' },
  { name: 'plan', text: 'Solo planear, sin tocar archivos', arg: 'qué planear' },
  { name: 'build', text: 'Ir directo al código, sin investigar', arg: 'qué hacer', needs: true },
  { name: 'research', text: 'Investigar primero, y luego decidir', arg: 'qué investigar', needs: true },
  { name: 'goal', text: 'No parar hasta que el Verificador lo apruebe', arg: 'qué lograr', needs: true },
  { name: 'audit', text: 'Que el Verificador revise los cambios sin commit' },
  { name: 'roles', text: 'Elegir el modelo de cada puesto' },
  { name: 'compact', text: 'Resumir la conversación y liberar contexto' },
  { name: 'context', text: 'Ver qué ocupa el contexto' },
  { name: 'btw', text: 'Preguntar algo aparte, sin que entre a la conversación', arg: 'pregunta', needs: true },
  { name: 'diff', text: 'Ver los cambios sin commit' },
  { name: 'init', text: 'Escribir AGENTS.md con lo esencial del proyecto' },
  { name: 'memory', text: 'Abrir las instrucciones del proyecto' },
  { name: 'mcp', text: 'Conexiones MCP' },
  { name: 'permissions', text: 'Herramientas y permisos' },
  { name: 'usage', text: 'Ver lo usado hoy' },
  { name: 'export', text: 'Guardar la conversación en un archivo' },
  { name: 'doctor', text: 'Revisar que todo funcione' },
  { name: 'help', text: 'Ver todos los comandos' },
];

/** Other names people arrive with, from Claude Code, Codex and Hermes. */
const ALIASES = { clear: 'new', reset: 'new', login: 'connect', keys: 'connect', compress: 'compact', cost: 'usage', status: 'doctor', tools: 'permissions', commands: 'help', review: 'audit', models: 'roles' };

const COPY = {
  commands: 'COMANDOS',
  skills: 'HABILIDADES',
  none: (name) => `No hay ningún comando /${name}.`,
  keys: '↑↓ elegir · Tab completar · ↵ usar',
  close: 'Cerrar',
  compacting: 'Resumiendo la conversación…',
  compacted: (from, to) => (from && to ? `Conversación resumida. El contexto pasó de ${from} a unos ${to} tokens.` : 'Conversación resumida.'),
  nothingToCompact: 'Todavía no hay nada que resumir.',
  busy: 'Espera a que termine la tarea, o detenla.',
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
  compactsAt: (percent) => `Se resume sola al llegar a ${percent} %.`,
  aside: 'Aparte',
  asideNote: 'No entra a la conversación.',
  asideEmpty: 'No pudo responder sin usar herramientas. Pregúntalo como mensaje normal.',
  noChanges: 'No hay cambios sin commit.',
  noGit: 'Esta carpeta no es un repositorio de git.',
  noMemory: 'Este proyecto no tiene instrucciones. /init escribe un AGENTS.md.',
  usage: 'Uso de hoy',
  exported: (name) => `Guardada en ${name}.`,
  doctor: 'Revisión',
  help: 'Comandos',
  planOn: 'Modo plan activado.',
  planOff: 'Modo plan desactivado.',
  noModel: (name) => `Ningún modelo se llama «${name}».`,
  keyFound: (name) => `Tu mensaje trae una llave${name ? ` de ${name}` : ''}. No se envió al modelo.`,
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

const WORD = /^\/([a-z][a-z0-9-]*)?$/i;

/** The command being typed: its partial name, or null when the message is not one. */
function typing(text) {
  const found = WORD.exec(String(text || ''));
  return found ? (found[1] || '').toLowerCase() : null;
}

/** A message read as a command: `{name, arg}`, `{unknown}` for a lone word after a slash
 * that names nothing, or null for an ordinary message (a path, say). */
function parse(text, skills = []) {
  const found = /^\/([a-z][a-z0-9-]*)(?:\s+([\s\S]*))?$/i.exec(String(text || '').trim());
  if (!found) return null;
  const word = found[1].toLowerCase();
  const arg = (found[2] || '').trim();
  const name = ALIASES[word] || word;
  if (COMMANDS.some((command) => command.name === name)) return { name, arg };
  const skill = skills.find((s) => s.name.toLowerCase() === word);
  if (skill) return { skill: skill.name, arg };
  return arg ? null : { unknown: word };
}

/** What the palette lists for a partial name: the commands that start with it, then those
 * whose alias or description does, then the skills. */
function matches(partial, skills = []) {
  const word = String(partial || '').toLowerCase();
  const starts = COMMANDS.filter((c) => c.name.startsWith(word));
  const alias = COMMANDS.filter((c) => !starts.includes(c) && word && Object.entries(ALIASES).some(([from, to]) => to === c.name && from.startsWith(word)));
  const found = skills.filter((s) => s.name.toLowerCase().includes(word));
  return [
    ...[...starts, ...alias].map((c) => ({ kind: 'command', ...c })),
    ...found.map((s) => ({ kind: 'skill', name: s.name, text: s.description || '' })),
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

export { COMMANDS, COPY, INIT_PROMPT, findKey, matches, parse, toMarkdown, typing };
