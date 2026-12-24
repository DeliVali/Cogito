// What the whole app may take from the machine the model runs on: window, drawing, main
// process and core. Starts the real app on a throwaway home with a scripted model, measures it
// at rest and while a reply is written at 60 tokens a second, and fails past the budget.
//
//   node packaging/check-budget.mjs            the checkout
//   node packaging/check-budget.mjs PATH       a packaged app's program
//
// Linux only: it reads /proc. It needs a display, or Xvfb, which it then starts. CPU is the
// percent of one core, memory is PSS. Without a graphics card the window is drawn by the CPU,
// and both CPU limits hold for that worse case.

import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';

const BUDGET = {
  ready: 4, //          seconds until a message can be written   (1.9 measured, 2026-12-24)
  restCpu: 8, //        % of a core with nothing happening        (3 to 7)
  writingCpu: 45, //    % of a core while a reply is written      (30)
  restMemory: 450, //   MB with a session open                    (396)
  writingMemory: 550, // MB while a reply is written              (475)
  videoMemory: 200, //  MB of the graphics card, where it can be read
};

if (process.platform !== 'linux') {
  console.log('Budget: measured on Linux only.');
  process.exit(0);
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const desktop = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..');
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'cogito-budget-'));
const children = [];
process.on('exit', () => {
  for (const child of children) {
    try {
      child.kill('SIGKILL');
    } catch {}
  }
  fs.rmSync(home, { recursive: true, force: true, maxRetries: 5 });
});

// -- a model that writes at a set speed --------------------------------------------------------

const model = http.createServer((request, response) => {
  if (request.method === 'GET') return response.end('{"data":[{"id":"budget"}]}');
  request.resume();
  response.setHeader('content-type', 'text/event-stream');
  const send = (delta, finish = null) =>
    response.write(`data: ${JSON.stringify({ id: 'b', object: 'chat.completion.chunk', choices: [{ index: 0, delta, finish_reason: finish }] })}\n\n`);
  let words = 0;
  const timer = setInterval(() => {
    words += 1;
    send({ content: words % 60 === 0 ? '\n\n```js\nconst x${words} = 1;\n```\n\n' : `palabra${words}${words % 12 === 0 ? '.\n\n' : ' '}` });
    if (words < 1500) return;
    clearInterval(timer);
    send({}, 'stop');
    response.end('data: [DONE]\n\n');
  }, 1000 / 60);
  response.on('close', () => clearInterval(timer));
  return undefined;
});
await new Promise((resolve) => model.listen(0, '127.0.0.1', resolve));

// -- the app -----------------------------------------------------------------------------------

const config = path.join(home, 'config', 'cogito');
const project = path.join(home, 'project');
fs.mkdirSync(config, { recursive: true });
fs.mkdirSync(project);
fs.writeFileSync(path.join(project, 'README.md'), '# demo\n');
// The document memory would download its model the first time, which is not what is measured.
fs.writeFileSync(path.join(config, 'config.toml'), '[estella]\ncommand = "/bin/false"\n');
fs.writeFileSync(path.join(config, 'welcome.toml'), 'name = "Budget"\ndone = true\n');
fs.writeFileSync(
  path.join(config, 'models.toml'),
  `[[model]]\nid = "budget"\nlabel = "Budget"\napi = "openai"\nbase_url = "http://127.0.0.1:${model.address().port}/v1"\nmodel = "budget"\nargs = { ctx = 200000 }\n`,
);
const env = {
  ...process.env,
  HOME: home,
  XDG_CONFIG_HOME: path.join(home, 'config'),
  XDG_DATA_HOME: path.join(home, 'data'),
  XDG_CACHE_HOME: path.join(home, 'cache'),
  XDG_RUNTIME_DIR: home,
  COGITO_NO_AUTO_GRAPH: '1',
  NO_PROXY: '127.0.0.1,localhost',
  no_proxy: '127.0.0.1,localhost',
};
delete env.DBUS_SESSION_BUS_ADDRESS;
if (!env.DISPLAY) {
  env.DISPLAY = `:${300 + (process.pid % 600)}`;
  children.push(spawn('Xvfb', [env.DISPLAY, '-screen', '0', '1280x860x24', '-nolisten', 'tcp'], { stdio: 'ignore' }));
  await sleep(800);
}
// The project the app opens on is the last one a core opened.
const packaged = process.argv[2] ? path.resolve(process.argv[2]) : null;
const root = path.resolve(desktop, '..');
const python = packaged
  ? path.join(path.dirname(packaged), 'resources', 'core', 'python', 'bin', 'python3.12')
  : path.join(root, '.venv', 'bin', 'python');
const before = spawn(python, ['-m', 'cogito.cli', 'serve', '--port', '0'], {
  env: { ...env, COGITO_PARENT_PID: String(process.pid), ...(packaged ? {} : { PYTHONPATH: path.join(root, 'core') }) },
  stdio: ['ignore', 'pipe', 'ignore'],
});
children.push(before);
const hello = await new Promise((resolve) => {
  let text = '';
  before.stdout.on('data', (chunk) => {
    text += chunk;
    const line = text.split('\n').find((one) => one.startsWith('{') && one.endsWith('}'));
    if (line) resolve(JSON.parse(line));
  });
});
await fetch(`http://127.0.0.1:${hello.port}/sessions`, {
  method: 'POST',
  headers: { authorization: `Bearer ${hello.token}`, 'content-type': 'application/json' },
  body: JSON.stringify({ project_root: project }),
});
before.kill('SIGTERM');
await new Promise((resolve) => before.on('exit', resolve));

/** Whether there is a card to draw with: a screen alone (`card0`, as a virtual machine has)
 * would start Chromium's own drawing program, 90 MB that no real computer spends. */
function drawsOnCard() {
  try {
    return fs.readdirSync('/dev/dri').some((name) => name.startsWith('renderD'));
  } catch {
    return false;
  }
}

const debug = 23000 + (process.pid % 900);
const program = packaged || path.join(desktop, 'node_modules', 'electron', 'dist', 'electron');
const began = Date.now();
const app = spawn(program, [...(packaged ? [] : [desktop]), '--no-sandbox', `--remote-debugging-port=${debug}`, ...(drawsOnCard() ? [] : ['--disable-gpu'])], {
  env,
  cwd: desktop,
  stdio: 'ignore',
});
children.push(app);

let socket = null;
while (!socket) {
  if (Date.now() - began > 60000) throw new Error('the app did not open');
  await sleep(100);
  const pages = await fetch(`http://127.0.0.1:${debug}/json`).then((r) => r.json(), () => []);
  const page = pages.find((one) => one.type === 'page' && one.url.includes('index.html'));
  if (page) socket = new WebSocket(page.webSocketDebuggerUrl);
}
await new Promise((resolve) => (socket.onopen = resolve));
let sent = 0;
const waiting = new Map();
socket.onmessage = (message) => {
  const data = JSON.parse(message.data);
  waiting.get(data.id)?.(data.result);
  waiting.delete(data.id);
};
const command = (method, params = {}) =>
  new Promise((resolve) => {
    sent += 1;
    waiting.set(sent, resolve);
    socket.send(JSON.stringify({ id: sent, method, params }));
  });
const run = async (expression) => (await command('Runtime.evaluate', { expression, returnByValue: true }))?.result?.value;
const FIELD = `document.querySelector('.composer textarea')`;
while (!(await run(`!!${FIELD} && !${FIELD}.disabled && ${FIELD}.offsetParent !== null && !document.querySelector('.skills-button').hidden`))) {
  if (Date.now() - began > 60000) throw new Error('the message field never opened');
  await sleep(50);
}
const ready = (Date.now() - began) / 1000;

// -- measuring ---------------------------------------------------------------------------------

function processes() {
  const all = execFileSync('ps', ['-eo', 'pid,ppid', '--no-headers'], { encoding: 'utf8' })
    .trim()
    .split('\n')
    .map((line) => line.trim().split(/\s+/).map(Number));
  const mine = new Set([app.pid]);
  for (let grew = true; grew; ) {
    grew = false;
    for (const [pid, parent] of all) if (mine.has(parent) && !mine.has(pid)) grew = Boolean(mine.add(pid));
  }
  return [...mine];
}
const read = (file) => {
  try {
    return fs.readFileSync(file, 'utf8');
  } catch {
    return '';
  }
};
const ticks = () =>
  processes().reduce((sum, pid) => {
    const fields = read(`/proc/${pid}/stat`).split(') ')[1]?.split(' ');
    return fields ? sum + Number(fields[11]) + Number(fields[12]) : sum;
  }, 0);
const memory = () =>
  processes().reduce((sum, pid) => sum + Number(read(`/proc/${pid}/smaps_rollup`).match(/Pss:\s+(\d+)/)?.[1] || 0) / 1024, 0);
async function cpu(seconds) {
  const from = ticks();
  const at = Date.now();
  await sleep(seconds * 1000);
  return (ticks() - from) / ((Date.now() - at) / 1000);
}
/** MB each of the app's processes holds in an NVIDIA card, or null where nothing tells. */
function video() {
  try {
    const mine = new Set(processes());
    const xml = execFileSync('nvidia-smi', ['-q', '-x'], { encoding: 'utf8' });
    const held = [...xml.matchAll(/<pid>(\d+)<\/pid>[\s\S]*?<used_memory>(\d+) MiB/g)].filter(([, pid]) => mine.has(Number(pid)));
    return held.length ? held.reduce((sum, [, , mb]) => sum + Number(mb), 0) : null;
  } catch {
    return null;
  }
}

/** Who holds the memory, for the log of a failure. */
const holders = () =>
  processes()
    .map((pid) => [Number(read(`/proc/${pid}/smaps_rollup`).match(/Pss:\s+(\d+)/)?.[1] || 0) / 1024, read(`/proc/${pid}/cmdline`).split('\0')])
    .sort((a, b) => b[0] - a[0])
    .map(([mb, words]) => `${mb.toFixed(0)} MB ${words.find((word) => word.startsWith('--type=')) || path.basename(words[0])}`)
    .join(', ');

await sleep(8000);
const got = { ready, restCpu: await cpu(8), restMemory: memory() };
await run(`${FIELD}.focus()`);
await command('Input.insertText', { text: 'escribe' });
await sleep(100);
for (const type of ['keyDown', 'keyUp']) {
  await command('Input.dispatchKeyEvent', { type, key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, ...(type === 'keyDown' ? { text: '\r' } : {}) });
}
await sleep(4000);
if (!(await run(`document.querySelector('.column').innerText.includes('palabra')`))) throw new Error(`no reply was written: ${await run(`document.querySelector('.column').innerText.slice(0,500)`)}`);
Object.assign(got, { writingCpu: await cpu(10), writingMemory: memory(), videoMemory: video() });

let over = 0;
for (const [name, limit] of Object.entries(BUDGET)) {
  const value = got[name];
  const bad = value !== null && value > limit;
  over += bad ? 1 : 0;
  console.log(`${bad ? 'OVER' : 'ok  '} ${name.padEnd(14)} ${value === null ? 'not readable here' : value.toFixed(1)} (limit ${limit})`);
}
if (over) console.log(`Memory: ${holders()}`);
app.kill('SIGTERM');
await sleep(500);
console.log(over ? `Over budget in ${over}.` : 'Budget OK.');
process.exit(over ? 1 : 0);
