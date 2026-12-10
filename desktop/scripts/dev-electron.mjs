import { spawn, spawnSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import electronPath from 'electron';
import { createServer } from 'vite';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const desktopDir = path.resolve(__dirname, '..');

const tscBin = path.join(
  desktopDir,
  'node_modules',
  '.bin',
  process.platform === 'win32' ? 'tsc.cmd' : 'tsc',
);

const buildResult = spawnSync(tscBin, ['-p', 'tsconfig.electron.json'], {
  cwd: desktopDir,
  stdio: 'inherit',
  shell: process.platform === 'win32',
});

if (buildResult.status !== 0) {
  process.exit(buildResult.status ?? 1);
}

const server = await createServer({
  configFile: path.join(desktopDir, 'vite.config.ts'),
  root: desktopDir,
});

await server.listen();

const devUrl =
  server.resolvedUrls?.local[0] ??
  `http://localhost:${server.config.server.port ?? 5173}/`;

console.log(`Aether Vite dev server listening at ${devUrl}`);

const childEnv = { ...process.env };
delete childEnv.ELECTRON_RUN_AS_NODE;
childEnv.VITE_DEV_SERVER_URL = devUrl;

const electronArgs = ['.', ...process.argv.slice(2)];
const electronBin = String(electronPath);

const child = spawn(electronBin, electronArgs, {
  cwd: desktopDir,
  env: childEnv,
  stdio: 'inherit',
});

let shuttingDown = false;

async function shutdown(code = 0) {
  if (shuttingDown) return;
  shuttingDown = true;
  await server.close();
  process.exit(code);
}

process.on('SIGINT', () => {
  child.kill('SIGINT');
  void shutdown(0);
});

process.on('SIGTERM', () => {
  child.kill('SIGTERM');
  void shutdown(0);
});

child.on('exit', (code, signal) => {
  if (signal === 'SIGTRAP') {
    console.error(
      '\nElectron failed to initialize its Linux sandbox. Either configure chrome-sandbox ownership/mode 4755, run with `-- --no-sandbox` for local dev, or open the Vite dev server directly (`npm run dev:web`).',
    );
  }
  void shutdown(code ?? 0);
});
