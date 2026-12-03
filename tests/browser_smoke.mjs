// Node 24+ and a Chromium browser supplied by the caller. No extra packages.
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {createInterface} from 'node:readline';
import {mkdtemp, rm, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import assertion from 'node:assert/strict';
import {setTimeout as sleep} from 'node:timers/promises';

const browser = process.env.DROIDLATCH_BROWSER;
if (!browser) throw Error('Set DROIDLATCH_BROWSER to a Chromium executable');
const profile = await mkdtemp(join(tmpdir(), 'droidlatch-browser-'));
const fixture = spawn(process.env.DROIDLATCH_PYTHON || 'python', ['-m', 'tests.preview_fixture'],
  {stdio: ['ignore', 'pipe', 'inherit'], windowsHide: true, env: {...process.env, PYTHONDONTWRITEBYTECODE: '1'}});
const log = createInterface({input: fixture.stdout});
let child, ws;
const race = (p, what) => Promise.race([p, sleep(12000, null, {ref: false}).then(() => {
  throw Error('Timeout: ' + what);
})]);

try {
  const [base] = await race(once(log, 'line'), 'fixture');
  assertion.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);
  child = spawn(browser, ['--headless=new', '--disable-gpu', '--no-first-run',
    '--disable-default-apps', '--remote-debugging-port=0', '--user-data-dir=' + profile, 'about:blank'],
  {stdio: ['ignore', 'ignore', 'pipe'], windowsHide: true});
  const cdp = await race(new Promise((resolve, reject) => {
    child.on('error', reject);
    child.on('exit', code => reject(Error('Browser exited: ' + code)));
    let body = '';
    child.stderr.on('data', x => {
      body += x.toString();
      const p = body.match(/DevTools listening on ws:\/\/127\.0\.0\.1:(\d+)\//);
      if (p) resolve('http://127.0.0.1:' + p[1]);
      body = body.slice(-3000);
    });
  }), 'Chrome DevTools ready');
  const targets = await (await fetch(cdp + '/json/list')).json();
  ws = new WebSocket(targets.find(x => x.type === 'page').webSocketDebuggerUrl);
  await race(once(ws, 'open'), 'Chrome protocol connection');
  let seq = 0;
  const pending = new Map();
  ws.addEventListener('message', event => {
    const x = JSON.parse(event.data);
    if (!pending.has(x.id)) return;
    const [resolve, reject] = pending.get(x.id);
    pending.delete(x.id);
    if (x.error) reject(Error(x.error.message)); else resolve(x.result);
  });
  const send = (method, params = {}) => race(new Promise((res, rej) => {
    const id = ++seq;
    pending.set(id, [res, rej]);
    ws.send(JSON.stringify({id, method, params}));
  }), method);
  const run = async expression => {
    const ex = await send('Runtime.evaluate', {expression, returnByValue: true});
    if (ex.exceptionDetails) throw Error(ex.exceptionDetails.text);
    return ex.result.value;
  };
  const waitFor = async expression => {
    for (let i = 0; i < 90; i++) {
      try { if (await run(expression)) return; } catch {}
      await sleep(120);
    }
    throw Error('Page did not show expected state: ' + expression);
  };
  const navigate = url => send('Page.navigate', {url});
  await send('Emulation.setDeviceMetricsOverride', {width: 1380, height: 1060, deviceScaleFactor: 1, mobile: false});
  await navigate(base + '/');
  await waitFor("Boolean(document.querySelector('input[name=password]'))");
  await run("document.querySelector('input[name=password]').value='fixture-password-not-for-use';document.querySelector('form').requestSubmit()");
  await waitFor("Boolean(document.querySelector('#grants')) && document.body.innerText.includes('晓宁的笔记本')");
  if (process.env.DROIDLATCH_SCREENSHOT) {
    const image = await send('Page.captureScreenshot', {format: 'png'});
    await writeFile(process.env.DROIDLATCH_SCREENSHOT, Buffer.from(image.data, 'base64'));
  }
  await run("Array.from(document.querySelectorAll('form')).find(f=>f.querySelector('input[value=invite]')).requestSubmit()");
  await waitFor("Boolean(document.querySelector('input[data-copy]'))");
  const link = await run("document.querySelector('input[data-copy]').value");
  assertion.ok(link.startsWith(base + '/join#'));
  await navigate(link);
  await waitFor("Boolean(document.querySelector('input[name=invite]')) && document.querySelector('input[name=invite]').value.length>30");
  const bytes = Buffer.concat([Buffer.from([0,0,0,11]), Buffer.from('ssh-ed25519'), Buffer.from([0,0,0,32]), Buffer.alloc(32,43)]);
  const sample = 'ssh-ed25519 ' + bytes.toString('base64');
  await run("document.querySelector('input[name=name]').value='浏览器测试访客';document.querySelector('textarea').value=" +
    JSON.stringify(sample) + ";document.querySelector('form').requestSubmit()");
  await waitFor("document.body.innerText.includes('待审批') && Boolean(document.querySelector('input[data-copy]'))");
  const receipt = await run("document.querySelector('input[data-copy]').value");
  await navigate(base + '/');
  await waitFor("Boolean(document.querySelector('#requests')) && document.querySelector('#requests').innerText.includes('浏览器测试访客')");
  await run("Array.from(document.querySelectorAll('#requests li')).find(row=>row.innerText.includes('浏览器测试访客')).querySelector('form').requestSubmit()");
  await waitFor("Boolean(document.querySelector('#grants')) && document.querySelector('#grants').innerText.includes('浏览器测试访客')");
  await navigate(receipt);
  await waitFor("Boolean(document.querySelector('input[name=receipt]')) && document.querySelector('input[name=receipt]').value.length>30");
  await run("document.querySelector('form').requestSubmit()");
  await waitFor("document.body.innerText.includes('adb connect 127.0.0.1:15555')");
  await send('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  await navigate(base + '/');
  await waitFor("Boolean(document.querySelector('#grants'))");
  assertion.equal(await run('document.documentElement.scrollWidth <= innerWidth'), true, 'mobile horizontal overflow');
  console.log('Browser: login, invite, apply, approve, visitor commands, mobile width passed');
  try { await send('Browser.close'); } catch {}
} finally {
  ws?.close();
  if (child?.exitCode === null) {
    await sleep(250);
    if (child.exitCode === null) child.kill();
  }
  fixture.kill();
  log.close();
  try { await rm(profile, {recursive: true, force: true, maxRetries: 3, retryDelay: 100}); } catch {}
}
