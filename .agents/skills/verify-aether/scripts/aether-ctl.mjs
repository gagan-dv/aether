#!/usr/bin/env node
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..', '..', '..', '..');
const BACKEND_DIR = path.join(REPO_ROOT, 'backend');
const DESKTOP_DIR = path.join(REPO_ROOT, 'desktop');
const WORKER_DIR = path.join(REPO_ROOT, 'worker');
const PG_HELPER = path.join(__dirname, '_pg.py');
const BACKEND_PYTHON = path.join(BACKEND_DIR, '.venv', 'bin', 'python');
const BACKEND_UVICORN = path.join(BACKEND_DIR, '.venv', 'bin', 'uvicorn');
const WORKER_PYTHON = path.join(WORKER_DIR, '.venv', 'bin', 'python');
const WORKER_AGENT = path.join(WORKER_DIR, 'agent.py');

const desktopRequire = createRequire(path.join(DESKTOP_DIR, 'package.json'));

function parseArgs(argv) {
  const positionals = [];
  const flags = {};
  for (let i = 0; i < argv.length; i++) {
    const token = argv[i];
    if (!token.startsWith('--')) {
      positionals.push(token);
      continue;
    }
    const key = token.slice(2);
    const next = argv[i + 1];
    if (next !== undefined && !next.startsWith('--')) {
      flags[key] = next;
      i += 1;
    } else {
      flags[key] = true;
    }
  }
  return { positionals, flags };
}

function getRunPaths(runId) {
  const safeId = String(runId || process.env.AETHER_VERIFY_RUN || 'default').replace(
    /[^a-zA-Z0-9_-]/g,
    '-',
  );
  const baseDir = path.join(os.tmpdir(), `aether-verify-${safeId}`);
  const runtimeDir = path.join(baseDir, 'runtime');
  const evidenceDir = path.join(baseDir, 'evidence');
  const logsDir = path.join(runtimeDir, 'logs');
  const profileDir = path.join(runtimeDir, 'profile');
  const statePath = path.join(runtimeDir, 'state.json');
  const dbName = `aether_verify_${safeId.replace(/-/g, '_').toLowerCase()}`;
  return { safeId, baseDir, runtimeDir, evidenceDir, logsDir, profileDir, statePath, dbName };
}

function readState(runId) {
  const paths = getRunPaths(runId);
  if (!fs.existsSync(paths.statePath)) {
    throw new Error(`No active run state at ${paths.statePath}. Run "launch" first.`);
  }
  return { paths, state: JSON.parse(fs.readFileSync(paths.statePath, 'utf8')) };
}

async function getFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address();
      srv.close(() => resolve(addr.port));
    });
  });
}

function runPgHelper(args, extraEnv = {}) {
  const res = spawnSync(BACKEND_PYTHON, [PG_HELPER, ...args], {
    cwd: BACKEND_DIR,
    env: { ...process.env, ...extraEnv },
    encoding: 'utf8',
  });
  if (res.status !== 0) {
    throw new Error(res.stderr?.trim() || res.stdout?.trim() || `pg helper failed (${args[0]})`);
  }
  return res.stdout.trim();
}

function isPidAlive(pid, expectedFragment) {
  if (!pid || typeof pid !== 'number') return false;
  try {
    process.kill(pid, 0);
  } catch {
    return false;
  }
  if (!expectedFragment) return true;
  try {
    const cmdline = fs.readFileSync(`/proc/${pid}/cmdline`, 'utf8').replace(/\0/g, ' ');
    return cmdline.includes(expectedFragment);
  } catch {
    return true;
  }
}

async function waitUntil(fn, timeoutMs = 15000, intervalMs = 150, label = 'condition') {
  const deadline = Date.now() + timeoutMs;
  let lastError = null;
  while (Date.now() < deadline) {
    try {
      const val = await fn();
      if (val) return val;
    } catch (err) {
      lastError = err;
    }
    await new Promise((r) => setTimeout(r, intervalMs));
  }
  const extra = lastError ? ` (${lastError.message})` : '';
  throw new Error(`Timed out waiting for ${label}${extra}`);
}

class CdpClient {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.ws = null;
    this.nextId = 1;
    this.pending = new Map();
  }

  async connect() {
    this.ws = new WebSocket(this.wsUrl);
    await new Promise((resolve, reject) => {
      const onOpen = () => {
        cleanup();
        resolve();
      };
      const onError = (err) => {
        cleanup();
        reject(new Error(`CDP WebSocket error: ${err?.message ?? 'failed to connect'}`));
      };
      const cleanup = () => {
        this.ws.removeEventListener('open', onOpen);
        this.ws.removeEventListener('error', onError);
      };
      this.ws.addEventListener('open', onOpen);
      this.ws.addEventListener('error', onError);
    });

    this.ws.addEventListener('message', (event) => {
      const msg = JSON.parse(String(event.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) {
          reject(new Error(`CDP ${msg.error.code}: ${msg.error.message}`));
        } else {
          resolve(msg.result);
        }
      }
    });

    await this.send('Page.enable');
    await this.send('DOM.enable');
    await this.send('Runtime.enable');
    await this.send('Accessibility.enable');
  }

  send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = this.nextId++;
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async evalExpr(expression) {
    const res = await this.send('Runtime.evaluate', {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (res.exceptionDetails) {
      throw new Error(res.exceptionDetails.text || 'Runtime evaluation error');
    }
    return res.result?.value;
  }

  close() {
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
  }
}

async function openPageCdp(state) {
  const listRes = await fetch(`${state.urls.cdp}/json/list`);
  if (!listRes.ok) {
    throw new Error(`CDP unreachable at ${state.urls.cdp}`);
  }
  const targets = await listRes.json();
  const pageTarget = targets.find(
    (t) => t.type === 'page' && t.url.startsWith(state.urls.vite),
  );
  if (!pageTarget?.webSocketDebuggerUrl) {
    throw new Error(`No Electron page target found for ${state.urls.vite}`);
  }
  const client = new CdpClient(pageTarget.webSocketDebuggerUrl);
  await client.connect();
  return client;
}

function buildAxTreeLines(nodes) {
  const byId = new Map(nodes.map((n) => [n.nodeId, n]));
  const root = nodes.find((n) => n.role?.value === 'RootWebArea') ?? nodes[0];
  if (!root) return [];

  function collectText(nodeId) {
    const n = byId.get(nodeId);
    if (!n) return '';
    if (n.role?.value === 'StaticText' && n.name?.value) {
      return n.name.value;
    }
    return (n.childIds || [])
      .map(collectText)
      .filter(Boolean)
      .join(' ')
      .replace(/\s+/g, ' ')
      .trim();
  }

  const lines = [];
  function visit(nodeId, depth) {
    const node = byId.get(nodeId);
    if (!node) return;
    const role = node.role?.value ?? '';
    let name = node.name?.value ?? '';
    if (!name && (role === 'alert' || role === 'status' || role === 'paragraph')) {
      name = collectText(nodeId);
    }
    const value = node.value?.value;
    const props = Object.fromEntries(
      (node.properties || []).map((p) => [p.name, p.value?.value]),
    );
    const keep =
      !node.ignored &&
      role !== 'none' &&
      role !== 'generic' &&
      role !== 'StaticText' &&
      role !== 'InlineTextBox' &&
      (name ||
        role === 'main' ||
        role === 'navigation' ||
        role === 'region' ||
        role === 'table' ||
        role === 'row');

    if (keep) {
      const attrs = [];
      if (props.disabled) attrs.push('[disabled]');
      if (props.pressed !== undefined) attrs.push(`[pressed=${props.pressed}]`);
      if (props.expanded !== undefined) attrs.push(`[expanded=${props.expanded}]`);
      if (props.invalid && props.invalid !== 'false') attrs.push('[invalid]');
      if (value !== undefined && value !== '') attrs.push(`value=${JSON.stringify(value)}`);
      const label = name ? ` ${JSON.stringify(name)}` : '';
      const suffix = attrs.length ? ` ${attrs.join(' ')}` : '';
      lines.push(`${'  '.repeat(depth)}- ${role}${label}${suffix}`);
    }

    const nextDepth = keep ? depth + 1 : depth;
    for (const childId of node.childIds || []) {
      visit(childId, nextDepth);
    }
  }

  visit(root.nodeId, 0);
  return lines;
}

function matchAccessibleName(actual, target, exact) {
  const norm = String(actual || '').replace(/\s+/g, ' ').trim();
  const want = String(target || '').replace(/\s+/g, ' ').trim();
  return exact ? norm === want : norm.toLowerCase().includes(want.toLowerCase());
}

async function resolveAccessibleNode(cdp, role, name, exact, allowDisabled = false) {
  const { nodes } = await cdp.send('Accessibility.getFullAXTree');
  const candidates = nodes.filter((n) => {
    if (n.ignored || !n.backendDOMNodeId) return false;
    const nRole = n.role?.value ?? '';
    if (role && nRole !== role) return false;
    return matchAccessibleName(n.name?.value, name, exact);
  });

  if (candidates.length === 0) {
    throw new Error(`No accessible element found matching role=${role || '*'} name="${name}"`);
  }

  // Prefer exact case/text match if multiple non-exact candidates exist.
  const chosen =
    candidates.find((n) => matchAccessibleName(n.name?.value, name, true)) ?? candidates[0];

  const props = Object.fromEntries(
    (chosen.properties || []).map((p) => [p.name, p.value?.value]),
  );
  if (!allowDisabled && props.disabled) {
    throw new Error(`Matched element "${chosen.name?.value}" is disabled`);
  }

  const resolved = await cdp.send('DOM.resolveNode', {
    backendNodeId: chosen.backendDOMNodeId,
  });
  if (!resolved.object?.objectId) {
    throw new Error(`Unable to resolve DOM node for "${name}"`);
  }
  return { node: chosen, objectId: resolved.object.objectId };
}

async function focusAndGetCenter(cdp, objectId) {
  const res = await cdp.send('Runtime.callFunctionOn', {
    objectId,
    returnByValue: true,
    functionDeclaration: `function () {
      this.scrollIntoView({ block: 'center', inline: 'center' });
      const r = this.getBoundingClientRect();
      return {
        x: r.left + r.width / 2,
        y: r.top + r.height / 2,
        width: r.width,
        height: r.height,
        disabled: Boolean(this.disabled),
        tag: this.tagName,
      };
    }`,
  });
  const rect = res.result?.value;
  if (!rect || rect.width <= 0 || rect.height <= 0) {
    throw new Error('Target element is not visible (zero bounding box)');
  }
  if (rect.disabled) {
    throw new Error('Target element is disabled');
  }
  return rect;
}

async function clickCenter(cdp, rect) {
  await cdp.send('Input.dispatchMouseEvent', {
    type: 'mouseMoved',
    x: rect.x,
    y: rect.y,
  });
  await cdp.send('Input.dispatchMouseEvent', {
    type: 'mousePressed',
    x: rect.x,
    y: rect.y,
    button: 'left',
    clickCount: 1,
  });
  await cdp.send('Input.dispatchMouseEvent', {
    type: 'mouseReleased',
    x: rect.x,
    y: rect.y,
    button: 'left',
    clickCount: 1,
  });
}

function killPidSafely(pid, expectedFragment) {
  if (!isPidAlive(pid, expectedFragment)) return false;
  try {
    process.kill(pid, 'SIGTERM');
  } catch {
    return false;
  }
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    if (!isPidAlive(pid, expectedFragment)) return true;
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50);
  }
  try {
    process.kill(pid, 'SIGKILL');
  } catch {
    // Already dead.
  }
  return true;
}

function cleanupStateProcessesAndDb(paths, state) {
  if (state?.pids) {
    if (Array.isArray(state.pids.workers)) {
      for (const worker of state.pids.workers) {
        killPidSafely(worker.pid, 'agent.py');
      }
    }
    killPidSafely(state.pids.electron, 'electron');
    killPidSafely(state.pids.vite, 'vite');
    killPidSafely(state.pids.backend, 'uvicorn');
  }
  if (state?.db?.dbName) {
    try {
      runPgHelper(['drop', state.db.dbName]);
    } catch (err) {
      console.error(`Warning dropping ${state.db.dbName}:`, err.message);
    }
  }
  fs.rmSync(paths.runtimeDir, { recursive: true, force: true });
}

async function cmdLaunch(flags) {
  const paths = getRunPaths(flags.run);
  if (fs.existsSync(paths.statePath)) {
    throw new Error(
      `Run "${paths.safeId}" already has active state at ${paths.statePath}. Clean it up or choose another --run ID.`,
    );
  }

  const downloadDir = path.join(paths.runtimeDir, 'downloads');
  fs.mkdirSync(paths.logsDir, { recursive: true });
  fs.mkdirSync(paths.profileDir, { recursive: true });
  fs.mkdirSync(paths.evidenceDir, { recursive: true });
  fs.mkdirSync(downloadDir, { recursive: true });

  const state = {
    runId: paths.safeId,
    startedAt: new Date().toISOString(),
    pids: {},
    ports: {},
    urls: {},
    db: { dbName: paths.dbName },
    evidenceDir: paths.evidenceDir,
    runtimeDir: paths.runtimeDir,
    downloadDir,
    profileDir: paths.profileDir,
  };

  try {
    // 1. Build Electron main/preload bundle cleanly.
    const tscElectron = spawnSync(
      path.join(DESKTOP_DIR, 'node_modules', '.bin', 'tsc'),
      ['-p', 'tsconfig.electron.json'],
      { cwd: DESKTOP_DIR, encoding: 'utf8' },
    );
    if (tscElectron.status !== 0) {
      throw new Error(`Electron tsc build failed:\n${tscElectron.stderr || tscElectron.stdout}`);
    }

    // 2. Provision disposable PostgreSQL DB and migrate schema to head.
    const pgInfo = JSON.parse(runPgHelper(['create', paths.dbName]));
    state.db.verifyUrl = pgInfo.verify_url;

    const apiPort = await getFreePort();
    const vitePort = await getFreePort();
    const cdpPort = await getFreePort();
    state.ports = { api: apiPort, vite: vitePort, cdp: cdpPort };
    state.urls = {
      api: `http://127.0.0.1:${apiPort}`,
      vite: `http://127.0.0.1:${vitePort}`,
      cdp: `http://127.0.0.1:${cdpPort}`,
    };

    // 3. Start isolated FastAPI control-plane backend.
    const backendOut = fs.openSync(path.join(paths.logsDir, 'backend.log'), 'a');
    const backendChild = spawn(
      BACKEND_UVICORN,
      ['app.main:app', '--host', '127.0.0.1', '--port', String(apiPort)],
      {
        cwd: BACKEND_DIR,
        env: {
          ...process.env,
          DATABASE_URL: pgInfo.verify_url,
          PYTHONUNBUFFERED: '1',
        },
        detached: true,
        stdio: ['ignore', backendOut, backendOut],
      },
    );
    backendChild.unref();
    fs.closeSync(backendOut);
    state.pids.backend = backendChild.pid;

    await waitUntil(async () => {
      const r = await fetch(`${state.urls.api}/health`);
      if (!r.ok) return false;
      const body = await r.json();
      return body.status === 'ok';
    }, 15000, 200, 'FastAPI /health');

    // 4. Start isolated Vite dev server wired to isolated FastAPI backend.
    const viteOut = fs.openSync(path.join(paths.logsDir, 'vite.log'), 'a');
    const viteBin = path.join(DESKTOP_DIR, 'node_modules', '.bin', 'vite');
    const viteChild = spawn(
      viteBin,
      ['--host', '127.0.0.1', '--port', String(vitePort), '--strictPort'],
      {
        cwd: DESKTOP_DIR,
        env: {
          ...process.env,
          VITE_API_BASE_URL: state.urls.api,
        },
        detached: true,
        stdio: ['ignore', viteOut, viteOut],
      },
    );
    viteChild.unref();
    fs.closeSync(viteOut);
    state.pids.vite = viteChild.pid;

    await waitUntil(async () => {
      const r = await fetch(`${state.urls.vite}/`);
      return r.ok;
    }, 15000, 200, 'Vite dev server');

    // 5. Start real Electron desktop window attached to isolated Vite & CDP port.
    const electronBin = String(desktopRequire('electron'));
    const electronOut = fs.openSync(path.join(paths.logsDir, 'electron.log'), 'a');
    const electronEnv = {
      ...process.env,
      VITE_DEV_SERVER_URL: `${state.urls.vite}/`,
      VITE_API_BASE_URL: state.urls.api,
      AETHER_DOWNLOAD_DIR: downloadDir,
    };
    delete electronEnv.ELECTRON_RUN_AS_NODE;

    const electronChild = spawn(
      electronBin,
      [
        '.',
        '--no-sandbox',
        `--remote-debugging-port=${cdpPort}`,
        `--user-data-dir=${paths.profileDir}`,
        '--disable-gpu',
      ],
      {
        cwd: DESKTOP_DIR,
        env: electronEnv,
        detached: true,
        stdio: ['ignore', electronOut, electronOut],
      },
    );
    electronChild.unref();
    fs.closeSync(electronOut);
    state.pids.electron = electronChild.pid;

    await waitUntil(async () => {
      const r = await fetch(`${state.urls.cdp}/json/list`);
      if (!r.ok) return false;
      const targets = await r.json();
      return targets.some((t) => t.type === 'page' && t.url.startsWith(state.urls.vite));
    }, 15000, 250, 'Electron CDP page target');

    const cdp = await openPageCdp(state);
    try {
      await waitUntil(async () => {
        const headingCount = await cdp.evalExpr(
          "document.querySelectorAll('#root h1').length",
        );
        return Number(headingCount) > 0;
      }, 15000, 200, 'rendered React UI inside Electron');
    } finally {
      cdp.close();
    }

    fs.writeFileSync(paths.statePath, JSON.stringify(state, null, 2));
    console.log(
      JSON.stringify(
        {
          runId: state.runId,
          status: 'ready',
          urls: state.urls,
          dbName: state.db.dbName,
          pids: state.pids,
          evidenceDir: state.evidenceDir,
        },
        null,
        2,
      ),
    );
  } catch (err) {
    cleanupStateProcessesAndDb(paths, state);
    throw err;
  }
}

async function cmdDoctor(flags) {
  const { state } = readState(flags.run);
  const pidChecks = {
    backend: isPidAlive(state.pids.backend, 'uvicorn'),
    vite: isPidAlive(state.pids.vite, 'vite'),
    electron: isPidAlive(state.pids.electron, 'electron'),
  };
  if (!pidChecks.backend || !pidChecks.vite || !pidChecks.electron) {
    throw new Error(`Process check failed: ${JSON.stringify(pidChecks)}`);
  }

  const healthRes = await fetch(`${state.urls.api}/health`);
  const health = await healthRes.json();
  if (!healthRes.ok || health.status !== 'ok') {
    throw new Error(`Backend /health check failed: ${JSON.stringify(health)}`);
  }

  const corsRes = await fetch(`${state.urls.api}/api/v1/auth/me`, {
    method: 'OPTIONS',
    headers: {
      Origin: state.urls.vite,
      'Access-Control-Request-Method': 'GET',
    },
  });
  const corsOrigin = corsRes.headers.get('access-control-allow-origin');
  if (corsOrigin !== state.urls.vite) {
    throw new Error(`CORS mismatch: expected ${state.urls.vite}, got ${corsOrigin}`);
  }

  const dbReport = JSON.parse(runPgHelper(['doctor', state.db.dbName]));

  const cdp = await openPageCdp(state);
  let electronInfo;
  try {
    electronInfo = await cdp.evalExpr(`(() => ({
      title: document.title,
      url: window.location.href,
      hasHeading: Boolean(document.querySelector('#root h1')),
      rootTextLength: (document.getElementById('root')?.innerText || '').trim().length,
      zoomPixelRatio: window.devicePixelRatio,
    }))()`);
  } finally {
    cdp.close();
  }

  if (!electronInfo?.hasHeading || electronInfo.title !== 'Aether') {
    throw new Error(`Electron UI check failed: ${JSON.stringify(electronInfo)}`);
  }

  console.log(
    JSON.stringify(
      {
        healthy: true,
        runId: state.runId,
        pids: pidChecks,
        backend: health,
        corsOrigin,
        db: dbReport,
        electron: electronInfo,
        evidenceDir: state.evidenceDir,
      },
      null,
      2,
    ),
  );
}

async function cmdSnapshot(flags) {
  const { state } = readState(flags.run);
  const cdp = await openPageCdp(state);
  try {
    const { nodes } = await cdp.send('Accessibility.getFullAXTree');
    const url = await cdp.evalExpr('window.location.href');
    const lines = [`# Aether AX Snapshot (${url})`, ...buildAxTreeLines(nodes)];
    const output = `${lines.join('\n')}\n`;
    if (flags.path) {
      fs.mkdirSync(path.dirname(flags.path), { recursive: true });
      fs.writeFileSync(flags.path, output, 'utf8');
    }
    console.log(output);
  } finally {
    cdp.close();
  }
}

async function cmdScreenshot(flags) {
  if (!flags.path) {
    throw new Error('Missing --path <output.png>');
  }
  const { state } = readState(flags.run);
  const cdp = await openPageCdp(state);
  try {
    const { data } = await cdp.send('Page.captureScreenshot', { format: 'png' });
    fs.mkdirSync(path.dirname(flags.path), { recursive: true });
    fs.writeFileSync(flags.path, Buffer.from(data, 'base64'));
    console.log(JSON.stringify({ screenshot: flags.path, bytes: Buffer.byteLength(data, 'base64') }));
  } finally {
    cdp.close();
  }
}

async function cmdClick(flags) {
  if (!flags.name) {
    throw new Error('Missing --name "<accessible name>"');
  }
  const { state } = readState(flags.run);
  const cdp = await openPageCdp(state);
  try {
    const { node, objectId } = await resolveAccessibleNode(
      cdp,
      typeof flags.role === 'string' ? flags.role : '',
      String(flags.name),
      Boolean(flags.exact),
    );
    const rect = await focusAndGetCenter(cdp, objectId);
    await clickCenter(cdp, rect);
    console.log(
      JSON.stringify({
        clicked: true,
        role: node.role?.value,
        name: node.name?.value,
      }),
    );
  } finally {
    cdp.close();
  }
}

async function cmdFill(flags) {
  if (!flags.name || flags.value === undefined) {
    throw new Error('Missing --name "<accessible name>" and --value "<text>"');
  }
  const { state } = readState(flags.run);
  const cdp = await openPageCdp(state);
  try {
    const { node, objectId } = await resolveAccessibleNode(
      cdp,
      typeof flags.role === 'string' ? flags.role : 'textbox',
      String(flags.name),
      Boolean(flags.exact),
    );
    const rect = await focusAndGetCenter(cdp, objectId);
    await clickCenter(cdp, rect);

    await cdp.send('Runtime.callFunctionOn', {
      objectId,
      functionDeclaration: `function () {
        this.focus();
        if (typeof this.select === 'function') this.select();
      }`,
    });
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Backspace', code: 'Backspace' });
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Backspace', code: 'Backspace' });

    const valueStr = String(flags.value);
    if (valueStr.length > 0) {
      await cdp.send('Input.insertText', { text: valueStr });
    }
    if (flags.blur) {
      await cdp.send('Runtime.callFunctionOn', {
        objectId,
        functionDeclaration: 'function () { this.blur(); }',
      });
    }

    console.log(
      JSON.stringify({
        filled: true,
        role: node.role?.value,
        name: node.name?.value,
      }),
    );
  } finally {
    cdp.close();
  }
}

async function cmdUploadFile(flags) {
  if (!flags.path) {
    throw new Error('Missing --path "<file path>"');
  }
  const absPath = path.resolve(String(flags.path));
  if (!fs.existsSync(absPath)) {
    throw new Error(`File not found: ${absPath}`);
  }
  const selector = String(flags.selector || 'input[type="file"]');
  const { state } = readState(flags.run);
  const cdp = await openPageCdp(state);
  try {
    await cdp.send('DOM.enable', {});
    const { root } = await cdp.send('DOM.getDocument', { depth: -1 });
    const { nodeId } = await cdp.send('DOM.querySelector', {
      nodeId: root.nodeId,
      selector,
    });
    if (!nodeId) {
      throw new Error(`File input not found for selector "${selector}"`);
    }
    await cdp.send('DOM.setFileInputFiles', {
      nodeId,
      files: [absPath],
    });
    console.log(JSON.stringify({ uploaded: true, selector, path: absPath }));
  } finally {
    cdp.close();
  }
}

async function cmdSelectOption(flags) {
  if (!flags.name || flags.value === undefined) {
    throw new Error('Missing --name "<accessible name>" and --value "<option value or label>"');
  }
  const { state } = readState(flags.run);
  const cdp = await openPageCdp(state);
  try {
    const { node, objectId } = await resolveAccessibleNode(
      cdp,
      typeof flags.role === 'string' ? flags.role : 'combobox',
      String(flags.name),
      Boolean(flags.exact),
    );
    const wanted = String(flags.value);
    const res = await cdp.send('Runtime.callFunctionOn', {
      objectId,
      returnByValue: true,
      functionDeclaration: `function (targetValue) {
        const opts = Array.from(this.options || []);
        const match = opts.find((o) => o.value === targetValue)
          || opts.find((o) => o.text.includes(targetValue));
        if (!match) {
          return { ok: false, options: opts.map((o) => ({ value: o.value, text: o.text })) };
        }
        const proto = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
        if (proto && proto.set) {
          proto.set.call(this, match.value);
        } else {
          this.value = match.value;
        }
        this.dispatchEvent(new Event('input', { bubbles: true }));
        this.dispatchEvent(new Event('change', { bubbles: true }));
        return { ok: true, value: match.value, text: match.text };
      }`,
      arguments: [{ value: wanted }],
    });
    const out = res?.result?.value;
    if (!out?.ok) {
      throw new Error(`Option "${wanted}" not found in select "${flags.name}": ${JSON.stringify(out?.options || [])}`);
    }
    console.log(
      JSON.stringify({
        selected: true,
        role: node.role?.value,
        name: node.name?.value,
        value: out.value,
        text: out.text,
      }),
    );
  } finally {
    cdp.close();
  }
}

async function cmdReload(flags) {
  const { state } = readState(flags.run);
  const cdp = await openPageCdp(state);
  try {
    await cdp.send('Page.reload', { ignoreCache: false });
    await waitUntil(async () => {
      const len = await cdp.evalExpr(
        "(document.getElementById('root')?.innerText || '').trim().length",
      );
      return Number(len) > 0;
    }, 10000, 150, 'app hydration after reload');
    console.log(JSON.stringify({ reloaded: true }));
  } finally {
    cdp.close();
  }
}

async function cmdWaitFor(flags) {
  const { state } = readState(flags.run);
  const timeoutMs = Number(flags['timeout-ms'] || 10000);
  const cdp = await openPageCdp(state);
  try {
    if (flags.text) {
      const needle = String(flags.text);
      await waitUntil(async () => {
        const text = await cdp.evalExpr("document.body.innerText || ''");
        return String(text).includes(needle);
      }, timeoutMs, 120, `text "${needle}"`);
      console.log(JSON.stringify({ matchedText: needle }));
      return;
    }
    if (flags.name) {
      const role = typeof flags.role === 'string' ? flags.role : '';
      const name = String(flags.name);
      await waitUntil(async () => {
        try {
          await resolveAccessibleNode(cdp, role, name, Boolean(flags.exact), true);
          return true;
        } catch {
          return false;
        }
      }, timeoutMs, 120, `accessible node "${name}"`);
      console.log(JSON.stringify({ matchedRole: role || '*', matchedName: name }));
      return;
    }
    throw new Error('Pass --text "<substr>" or --name "<accessible name>"');
  } finally {
    cdp.close();
  }
}

async function cmdDbQuery(flags) {
  if (!flags.sql) {
    throw new Error('Missing --sql "SELECT ..."');
  }
  const { state } = readState(flags.run);
  const output = runPgHelper(['query', state.db.dbName, String(flags.sql)]);
  console.log(output);
}

async function cmdApi(flags) {
  if (!flags.path) {
    throw new Error('Missing --path "/api/v1/..."');
  }
  const { state } = readState(flags.run);
  const method = String(flags.method || 'GET').toUpperCase();
  const headers = {};
  if (flags.token) headers.Authorization = `Bearer ${flags.token}`;
  let body;
  if (flags.json) {
    headers['Content-Type'] = 'application/json';
    body = String(flags.json);
  }
  const res = await fetch(`${state.urls.api}${flags.path}`, { method, headers, body });
  const text = await res.text();
  let parsed = text;
  try {
    parsed = JSON.parse(text);
  } catch {
    // Return raw text if non-JSON.
  }
  console.log(JSON.stringify({ status: res.status, body: parsed }, null, 2));
  if (!res.ok) {
    process.exitCode = 1;
  }
}

function cmdCleanup(flags) {
  const paths = getRunPaths(flags.run);
  if (!fs.existsSync(paths.statePath)) {
    fs.rmSync(paths.runtimeDir, { recursive: true, force: true });
    console.log(JSON.stringify({ cleaned: paths.safeId, note: 'no active state file; runtime cleared, evidence preserved' }));
    return;
  }
  const state = JSON.parse(fs.readFileSync(paths.statePath, 'utf8'));
  cleanupStateProcessesAndDb(paths, state);
  console.log(
    JSON.stringify({
      cleaned: state.runId,
      droppedDb: state.db?.dbName,
      evidencePreservedAt: paths.evidenceDir,
    }),
  );
}

async function cmdWorkerStart(flags) {
  const { paths, state } = readState(flags.run);
  if (!fs.existsSync(WORKER_PYTHON)) {
    throw new Error(`Worker Python not found at ${WORKER_PYTHON}. Run "uv sync" in worker/.`);
  }
  const hasToken = Boolean(flags.token);
  const hasCreds = Boolean(flags.email && flags.password);
  if (!hasToken && !hasCreds) {
    throw new Error('worker-start requires --token <JWT> or --email <email> --password <pw>');
  }

  const workerName = String(flags['worker-name'] || `verify-worker-${Date.now()}`);
  const interval = String(flags.interval || '2');
  const args = [
    WORKER_AGENT,
    '--api-url',
    state.urls.api,
    '--worker-name',
    workerName,
    '--interval',
    interval,
  ];
  if (hasToken) {
    args.push('--token', String(flags.token));
  } else {
    args.push('--email', String(flags.email), '--password', String(flags.password));
  }
  if (flags.hostname) {
    args.push('--hostname', String(flags.hostname));
  }
  if (flags.once) {
    args.push('--once');
  }

  const logName = `worker-${workerName.replace(/[^a-zA-Z0-9_-]/g, '-')}.log`;
  const logPath = path.join(paths.logsDir, logName);
  const outFd = fs.openSync(logPath, 'w');

  let childExited = null;
  const workerChild = spawn(WORKER_PYTHON, args, {
    cwd: WORKER_DIR,
    env: { ...process.env, PYTHONUNBUFFERED: '1' },
    detached: true,
    stdio: ['ignore', outFd, outFd],
  });
  workerChild.on('exit', (code, sig) => {
    childExited = { code, sig };
  });
  workerChild.unref();
  fs.closeSync(outFd);

  if (!flags.once) {
    if (!Array.isArray(state.pids.workers)) {
      state.pids.workers = [];
    }
    state.pids.workers.push({ pid: workerChild.pid, workerName, logPath });
    fs.writeFileSync(paths.statePath, JSON.stringify(state, null, 2));
  }

  try {
    const marker = flags.once ? 'Sent single heartbeat' : 'Registered worker=';
    await waitUntil(async () => {
      const log = fs.existsSync(logPath) ? fs.readFileSync(logPath, 'utf8') : '';
      if (log.includes(marker)) {
        return true;
      }
      if (childExited || (!flags.once && !isPidAlive(workerChild.pid, 'agent.py'))) {
        throw new Error(`Worker exited early: ${log.trim() || JSON.stringify(childExited)}`);
      }
      return false;
    }, Number(flags['timeout-ms'] || 10000), 150, `worker registration (${workerName})`);
  } catch (err) {
    if (!flags.once) {
      killPidSafely(workerChild.pid, 'agent.py');
    }
    throw err;
  }

  const logText = fs.readFileSync(logPath, 'utf8');
  console.log(
    JSON.stringify(
      {
        started: true,
        pid: workerChild.pid,
        workerName,
        once: Boolean(flags.once),
        logPath,
        lastLogLine: logText.trim().split('\n').slice(-1)[0] || '',
      },
      null,
      2,
    ),
  );
}

function cmdWorkerStop(flags) {
  const { paths, state } = readState(flags.run);
  const tracked = Array.isArray(state.pids?.workers) ? state.pids.workers : [];
  const targetName = flags['worker-name'] ? String(flags['worker-name']) : null;
  const remaining = [];
  const stopped = [];

  for (const worker of tracked) {
    if (targetName && worker.workerName !== targetName) {
      remaining.push(worker);
      continue;
    }
    if (isPidAlive(worker.pid, 'agent.py')) {
      try {
        process.kill(worker.pid, 'SIGINT');
      } catch {
        // Ignore if exited concurrently.
      }
      const deadline = Date.now() + 3000;
      while (Date.now() < deadline && isPidAlive(worker.pid, 'agent.py')) {
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50);
      }
      killPidSafely(worker.pid, 'agent.py');
    }
    stopped.push(worker);
  }

  state.pids.workers = remaining;
  fs.writeFileSync(paths.statePath, JSON.stringify(state, null, 2));
  console.log(JSON.stringify({ stopped, remainingCount: remaining.length }, null, 2));
}

async function main() {
  const { positionals, flags } = parseArgs(process.argv.slice(2));
  const cmd = positionals[0];

  if (!cmd || cmd === '--help' || cmd === 'help') {
    console.log(
      'Usage: aether-ctl.mjs <launch|doctor|snapshot|screenshot|click|fill|upload-file|select-option|reload|wait-for|db-query|api|worker-start|worker-stop|cleanup> [flags]',
    );
    return;
  }

  if (cmd === 'launch') return cmdLaunch(flags);
  if (cmd === 'doctor') return cmdDoctor(flags);
  if (cmd === 'snapshot') return cmdSnapshot(flags);
  if (cmd === 'screenshot') return cmdScreenshot(flags);
  if (cmd === 'click') return cmdClick(flags);
  if (cmd === 'fill') return cmdFill(flags);
  if (cmd === 'upload-file') return cmdUploadFile(flags);
  if (cmd === 'select-option') return cmdSelectOption(flags);
  if (cmd === 'reload') return cmdReload(flags);
  if (cmd === 'wait-for') return cmdWaitFor(flags);
  if (cmd === 'db-query') return cmdDbQuery(flags);
  if (cmd === 'api') return cmdApi(flags);
  if (cmd === 'worker-start') return cmdWorkerStart(flags);
  if (cmd === 'worker-stop') return cmdWorkerStop(flags);
  if (cmd === 'cleanup') return cmdCleanup(flags);

  throw new Error(`Unknown subcommand: ${cmd}`);
}

main().catch((err) => {
  console.error(err.message || String(err));
  process.exit(1);
});
