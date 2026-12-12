---
name: verify-aether
description: "Verify Aether end-to-end across its Electron desktop UI, FastAPI control plane, and PostgreSQL database using real Electron CDP input and disposable per-run isolation. Use when proving auth, Aether ID registration, Home GPU kill-switch, Peers & GPUs lookup/friendships, or session persistence after UI/backend changes."
---

# Verify Aether

Drive the real **Aether** desktop application (Electron 35 + Vite/React UI in `desktop/` talking to the FastAPI control plane in `backend/` and PostgreSQL in `infra/`). Every verification run provisions its own ephemeral ports, Electron `--user-data-dir`, and disposable PostgreSQL database (`aether_verify_<run>`), while storing proof artifacts outside runtime scratch state so cleanup never deletes evidence.

Before driving any user journey, read [features/README.md](./features/README.md) and open the matching feature recipe.

## Prerequisites & Isolation

- PostgreSQL 18 must be reachable at `DATABASE_URL` from `backend/.env` (or environment override, defaulting to `postgresql+asyncpg://aether:aether_dev_password@127.0.0.1:5432/aether`). If nothing is listening on `:5432`, start local infra first with `docker compose -f infra/docker-compose.yml up -d`.
- Two verification instances can run concurrently as long as each passes a distinct `--run <id>` (for example `--run smoke-1` and `--run smoke-2`). Never drive the shared developer `:8000`/`:5173` servers or the shared `aether` database.
- `desktop/scripts/dev-electron.mjs` documents `--no-sandbox` for Linux sandboxes without root SUID on `chrome-sandbox`; the helper launches Electron with `--no-sandbox` and an isolated `--user-data-dir`.

## Launch

Start an isolated verification instance (builds `desktop` Electron TypeScript bundle, creates `aether_verify_<run>` DB, runs `alembic upgrade head`, boots `uvicorn` + `vite` + `electron` on free ephemeral `127.0.0.1` ports, and waits until `/health` returns `ok`, Vite responds, and Electron renders `#root h1`):

```bash
node .agents/skills/verify-aether/scripts/aether-ctl.mjs launch --run <id>
```

Successful output prints JSON containing `runId`, `urls` (`api`, `vite`, `cdp`), `dbName`, `pids`, and `evidenceDir` (`/tmp/aether-verify-<id>/evidence`). If startup fails midway, `launch` cleans up any child processes, profile directory, and temporary database it created before exiting nonzero.

## Doctor

Run this read-only check before driving or whenever state looks wrong:

```bash
node .agents/skills/verify-aether/scripts/aether-ctl.mjs doctor --run <id>
```

`doctor` refuses to pass unless:
- Saved `backend` (`uvicorn`), `vite`, and `electron` PIDs are all live and match expected command lines.
- `GET /health` returns `{"status":"ok","service":"aether-control-plane"}` and CORS preflight allows the run's isolated Vite origin.
- The active DB name begins with `aether_verify_` and `alembic_version` is populated.
- Electron's CDP `page` target is on the run's Vite URL with `document.title === "Aether"` and rendered UI (`#root h1` present).

## Drive

Drive the live Electron window strictly through `aether-ctl.mjs` using accessible roles and names (WAI-ARIA tree via CDP `Accessibility.getFullAXTree` + real mouse/keyboard input events), never direct React state mutation:

```bash
# Inspect live ARIA roles, names, states ([disabled], [pressed=...], [invalid]), and alerts
node .agents/skills/verify-aether/scripts/aether-ctl.mjs snapshot --run <id>

# Type into any input by accessible name (uses real click + focus + select + Backspace + Input.insertText)
node .agents/skills/verify-aether/scripts/aether-ctl.mjs fill --run <id> --role textbox --name "Email" --value "aarav@example.com" --exact

# Click any button/control by accessible role and name
node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Sign in" --exact

# Wait for async UI state without fixed sleeps
node .agents/skills/verify-aether/scripts/aether-ctl.mjs wait-for --run <id> --text "Local Hardware & Peer Mesh"

# Reload Electron page to test JWT session persistence across restarts
node .agents/skills/verify-aether/scripts/aether-ctl.mjs reload --run <id>
```

When a multi-user scenario needs a remote peer (for example an incoming friend request from Peer B), drive the primary actor through Electron and issue Peer B's remote control-plane requests against the isolated API via `api`:

```bash
node .agents/skills/verify-aether/scripts/aether-ctl.mjs api --run <id> --method POST --path /api/v1/auth/register --json '{"name":"Rohan","email":"rohan@example.com","password":"password123"}'
```

## Evidence

Capture both UI actions/results and database side effects inside `/tmp/aether-verify-<id>/evidence/` (which survives cleanup):

```bash
# Accessible tree snapshot + PNG screenshot
node .agents/skills/verify-aether/scripts/aether-ctl.mjs snapshot --run <id> --path /tmp/aether-verify-<id>/evidence/<feature>/state.aria.txt
node .agents/skills/verify-aether/scripts/aether-ctl.mjs screenshot --run <id> --path /tmp/aether-verify-<id>/evidence/<feature>/state.png

# Verify PostgreSQL side effects alongside visible UI state
node .agents/skills/verify-aether/scripts/aether-ctl.mjs db-query --run <id> --sql "SELECT name, email, aether_id FROM users ORDER BY created_at"
```

Proof standards:
- Exercise the real Electron user flow; never fabricate UI state via internal setters.
- Capture before/action/after state (`snapshot` + `screenshot`), not only a terminal screenshot.
- Verify persisted PostgreSQL side effects (`users`, `revoked_tokens`, `friendships`, `workers`, `gpu_devices`, `jobs`, `job_events`, `artifacts`) via `db-query` (or a reload round-trip) for every mutating flow.
- Current mock boundary: Auth (`/api/v1/auth/*`), Friends (`/api/v1/friends/*`), local worker NVML telemetry + GPU sharing kill-switch (`/api/v1/workers/*`), friend GPU availability (`/api/v1/gpus/available`), and Single-GPU Jobs + RustFS S3 transfers + WebSocket log streaming (`/api/v1/jobs/*`) all hit real FastAPI + PostgreSQL + RustFS + Docker + `worker/agent.py`. Only `Settings` remains a `Soon` navigation stub; multi-GPU DDP training arrives in Phase 5.

## Cleanup

Tear down only the instance started for `<id>` and keep all proof artifacts intact:

```bash
node .agents/skills/verify-aether/scripts/aether-ctl.mjs cleanup --run <id>
```

`cleanup` stops only the exact recorded `worker`, `electron`, `vite`, and `uvicorn` PIDs from `state.json` (never broad `pkill`), drops the disposable `aether_verify_<id>` PostgreSQL database, and deletes `/tmp/aether-verify-<id>/runtime/`. It never removes `/tmp/aether-verify-<id>/evidence/`. Run `cleanup` after failed attempts as well.

## Helpers

- [scripts/aether-ctl.mjs](./scripts/aether-ctl.mjs) — executable Node CLI (CDP browser automation, process isolation, API helper, and cleanup):
  - `launch --run <id>`
  - `doctor --run <id>`
  - `snapshot --run <id> [--path <file>]`
  - `screenshot --run <id> --path <file>`
  - `click --run <id> [--role <role>] --name "<name>" [--exact]`
  - `fill --run <id> [--role textbox] --name "<name>" --value "<text>" [--exact] [--blur]`
  - `upload-file --run <id> [--selector "<css>"] --path "<file>"`
  - `select-option --run <id> [--role combobox] --name "<name>" --value "<val>" [--exact]`
  - `wait-for --run <id> (--text "<substr>" | [--role <role>] --name "<name>") [--timeout-ms 10000]`
  - `reload --run <id>`
  - `db-query --run <id> --sql "SELECT ..."`
  - `api --run <id> --method <METHOD> --path <PATH> [--token <JWT>] [--json '<JSON>']`
  - `worker-start --run <id> (--token <JWT> | --email <email> --password <pw>) [--worker-name <name>] [--interval <sec>] [--once]`
  - `worker-stop --run <id> [--worker-name <name>]`
  - `cleanup --run <id>`
- [scripts/_pg.py](./scripts/_pg.py) — Python `asyncpg` + Alembic helper invoked internally by `aether-ctl.mjs` via `backend/.venv/bin/python`.
