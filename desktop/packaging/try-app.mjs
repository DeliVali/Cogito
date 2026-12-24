// Temporary: the installed app on a real Windows or Mac, with a scripted model: a turn, the
// store installed from the bar, and that turn rewound. node try-app.mjs APP CORE_PYTHON
import { spawn, execFileSync } from 'node:child_process'; import fs from 'node:fs'; import os from 'node:os'; import path from 'node:path';
const [app, py] = process.argv.slice(2); const sleep = (ms) => new Promise((r) => setTimeout(r, ms)); const HERE = path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Z]:)/, '$1'));
const shots = path.resolve('try-shots'); fs.mkdirSync(shots, { recursive: true });
const home = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'cog-')), 'Señor Pérez'); fs.mkdirSync(home); const port = 19100, cdp = 21100, kids = [];
const env = { ...process.env, HOME: home, USERPROFILE: home, LOCALAPPDATA: path.join(home, 'AppData', 'Local'), APPDATA: path.join(home, 'AppData', 'Roaming') };
for (const k of ['PYTHONPATH', 'JAVA_HOME', 'ELECTRON_RUN_AS_NODE', 'CI']) delete env[k];
fs.mkdirSync(env.LOCALAPPDATA, { recursive: true }); fs.mkdirSync(env.APPDATA, { recursive: true });
const out = {}; const t0 = Date.now(); const since = (t) => +((Date.now() - t) / 1000).toFixed(1);
const run = (c, a, o = {}) => { const p = spawn(c, a, { env, stdio: 'ignore', cwd: home, ...o }); p.on('error', (e) => { out.spawn = String(e); }); kids.push(p); return p; };
let bad = 0; const ok = (what, x, extra = '') => { bad += !x; console.log((x ? 'ok   ' : 'BAD  ') + what, extra); };
let shot = async () => {};
try {
  const where = JSON.parse(execFileSync(py, ['-I', '-B', '-c', 'import json; from cogito.config import paths as p; print(json.dumps([str(p.config_dir()), str(p.data_dir())]))'], { env, encoding: 'utf8' })); console.log(where);
  const proj = path.join(home, 'proj'); fs.mkdirSync(proj); fs.writeFileSync(path.join(proj, 'README.md'), '# demo\n'); fs.mkdirSync(where[0], { recursive: true });
  fs.writeFileSync(path.join(where[0], 'models.toml'), `[[model]]\nid="fake"\nlabel="Fake"\napi="openai"\nbase_url="http://127.0.0.1:${port}/v1"\nmodel="fake"\nargs={ctx=1000000}\n`);
  fs.writeFileSync(path.join(where[0], 'welcome.toml'), 'name="VM"\ndone=true\n');
  run(process.platform === 'win32' ? 'python' : 'python3', [path.join(HERE, 'try-model.py'), String(port), path.join(home, 'm.jsonl'), '200', '3', '1', '60'], { env: { ...env, ROLES: '1', SCRIPT: JSON.stringify([['close_plan', { problem: 'falta hola', constraints: ['nada más'], design: 'escribir hola.txt', checks: ['cat hola.txt'] }], ['shell', { command: 'true' }], ['write', { path: 'hola.txt', content: 'hola\n' }]]) } });
  await sleep(1500);
  const core = spawn(py, ['-I', '-B', '-m', 'cogito.cli', 'serve', '--port', '0'], { env: { ...env, COGITO_PARENT_PID: String(process.pid) }, stdio: ['ignore', 'pipe', 'inherit'], cwd: home });
  const ready0 = await new Promise((r) => { let b = ''; core.on('exit', () => r(null)); core.stdout.on('data', (d) => { b += d; const l = b.split('\n').find((x) => x.startsWith('{')); if (l) try { r(JSON.parse(l)); } catch {} }); });
  ok('the core starts', !!ready0, since(t0) + ' s');
  await fetch(`http://127.0.0.1:${ready0.port}/sessions`, { method: 'POST', headers: { authorization: 'Bearer ' + ready0.token, 'content-type': 'application/json' }, body: JSON.stringify({ project_root: proj }) });
  const gone = new Promise((r) => core.on('exit', r)); core.kill(); await gone; const t1 = Date.now();
  const log = fs.openSync(path.join(shots, 'app.log'), 'w'); const p = run(app, [`--remote-debugging-port=${cdp}`], { stdio: ['ignore', log, log] }); let code; p.on('exit', (c, s) => { code = c ?? s; });
  let ws; for (let i = 0; i < 240 && !ws && code === undefined; i++) { await sleep(250); try { const t = await (await fetch(`http://127.0.0.1:${cdp}/json`)).json(); const q = t.find((x) => x.type === 'page' && x.url.includes('index.html')); if (q) ws = new WebSocket(q.webSocketDebuggerUrl); } catch {} }
  ok('the window opens', !!ws, ws ? since(t1) + ' s' : 'exit ' + code); if (!ws) throw new Error('no window');
  await new Promise((r) => { ws.onopen = r; }); let n = 0; const wait = new Map(); ws.onmessage = (m) => { const d = JSON.parse(m.data); if (wait.has(d.id)) { wait.get(d.id)(d.result ?? d); wait.delete(d.id); } };
  const send = (method, params = {}) => new Promise((r) => { const i = ++n; wait.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
  const js = async (e) => { const r = await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true }); return r.exceptionDetails ? 'ERR ' + JSON.stringify(r.exceptionDetails).slice(0, 300) : r.result.value; };
  shot = async (k) => { const s = await Promise.race([send('Page.captureScreenshot', { format: 'png' }), sleep(8000)]); if (s && s.data) fs.writeFileSync(path.join(shots, k + '.png'), Buffer.from(s.data, 'base64')); };
  const until = async (f, ms) => { const t = Date.now(); while (Date.now() - t < ms) { if (await f()) return since(t) + ' s'; await sleep(200); } return ''; };
  const text = (sel) => js(`(()=>{const e=document.querySelector(${JSON.stringify(sel)});return e&&!e.hidden?e.textContent:''})()`);
  const click = (sel, label = '') => js(`(()=>{const b=[...document.querySelectorAll(${JSON.stringify(sel)})].filter(e=>!e.disabled&&e.offsetParent&&(!${JSON.stringify(label)}||e.textContent.trim()===${JSON.stringify(label)})).pop();if(!b)return false;b.click();return true})()`);
  let s = await until(() => js(`(()=>{const t=document.querySelector('textarea');return !!t&&!t.disabled&&t.offsetParent!==null})()`), 60000); ok('the composer is ready', !!s, s);
  await js(`document.querySelector('textarea').focus()`); await send('Input.insertText', { text: 'hola' }); await sleep(200);
  for (const type of ['keyDown', 'keyUp']) await send('Input.dispatchKeyEvent', { type, key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, ...(type === 'keyDown' ? { text: '\r' } : {}) });
  const ends = () => { try { return fs.readFileSync(path.join(home, 'm.jsonl'), 'utf8').split('\n').filter((l) => l.includes('"end"')).length; } catch { return 0; } };
  s = await until(() => ends() >= 4, 90000); await sleep(2000); const file = path.join(proj, 'hola.txt'); ok('a turn finishes', !!s && fs.existsSync(file), `${s} ${ends()} calls`); await shot('turn');
  s = await until(async () => /Instalar/.test(await text('.graph-chip')), 40000); ok('the bar offers the store', !!s, await text('.graph-chip'));
  await click('.graph-chip'); await sleep(1500); await shot('card'); ok('its card', await click('.cc-button', 'Instalar')); await sleep(800); await shot('installing');
  s = await until(async () => /Instaló|No se pudo/.test(await js(`document.querySelector('.column').textContent`)), 120000); ok('installs', /Instaló/.test(await js(`document.querySelector('.column').textContent`)), s); await shot('installed');
  s = await until(async () => (await text('.graph-chip')) === '', 110000); ok('the store is up', !!s, s || await text('.graph-chip')); await sleep(300);
  await click('.rewind-link'); s = await until(() => js(`!!document.querySelector('.rewind-dialog')`), 15000); ok('rewind asks', !!s, await text('.rewind-dialog')); await shot('rewind');
  await click('.rewind-dialog button', 'Volver aquí'); s = await until(() => !fs.existsSync(file), 15000); ok('the file is gone', !!s, s); await sleep(800); await shot('done');
} catch (e) { bad++; console.log('BAD  ', String(e.stack || e).slice(0, 500)); await shot('error').catch(() => {}); }
try { console.log(fs.readFileSync(path.join(shots, 'app.log'), 'utf8').split('\n').filter((l) => /error|fatal|traceback|graph/i.test(l)).slice(0, 15).map((l) => l.slice(0, 240)).join('\n')); } catch {}
for (const k of kids.reverse()) { try { k.kill(); } catch {} } await sleep(1500); process.exit(bad ? 1 : 0);
