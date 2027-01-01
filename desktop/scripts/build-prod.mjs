import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const DEFAULT_API_BASE_URL = 'https://api.65.2.80.12.sslip.io';
const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const apiBaseUrl = (process.env.VITE_API_BASE_URL || DEFAULT_API_BASE_URL).replace(/\/+$/, '');
const env = { ...process.env, VITE_API_BASE_URL: apiBaseUrl };

const tscBin = path.join(desktopDir, 'node_modules', 'typescript', 'bin', 'tsc');
const viteBin = path.join(desktopDir, 'node_modules', 'vite', 'bin', 'vite.js');

const steps = [
  [tscBin, ['--noEmit']],
  [tscBin, ['-p', 'tsconfig.electron.json']],
  [viteBin, ['build']],
];

for (const [bin, args] of steps) {
  const result = spawnSync(process.execPath, [bin, ...args], {
    cwd: desktopDir,
    env,
    stdio: 'inherit',
  });
  if (result.status !== 0) {
    process.exit(result.status ?? 1);
  }
}

const assetsDir = path.join(desktopDir, 'dist', 'assets');
const jsFiles = fs
  .readdirSync(assetsDir)
  .filter((name) => name.startsWith('index-') && name.endsWith('.js'));

const baked = jsFiles.some((name) =>
  fs.readFileSync(path.join(assetsDir, name), 'utf-8').includes(apiBaseUrl),
);

if (!baked) {
  console.error(`ERROR: Expected baked API URL "${apiBaseUrl}" was not found in dist/assets/index-*.js`);
  process.exit(1);
}

console.log(`Verified baked VITE_API_BASE_URL=${apiBaseUrl}`);
