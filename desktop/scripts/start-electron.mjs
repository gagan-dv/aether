import { spawn } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import electronPath from 'electron';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const desktopDir = path.resolve(__dirname, '..');

const childEnv = { ...process.env };
delete childEnv.ELECTRON_RUN_AS_NODE;

const child = spawn(String(electronPath), ['.', ...process.argv.slice(2)], {
  cwd: desktopDir,
  env: childEnv,
  stdio: 'inherit',
});

child.on('exit', (code, signal) => {
  if (signal === 'SIGTRAP') {
    console.error(
      '\nElectron failed to initialize its Linux sandbox. Either configure chrome-sandbox ownership/mode 4755 or run `npm start -- --no-sandbox` for local dev.',
    );
  }
  process.exit(code ?? 0);
});
