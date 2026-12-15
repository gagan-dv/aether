# Aether

Peer-to-peer GPU sharing and distributed PyTorch (`Single GPU` & `DistributedDataParallel`) orchestration across trusted contacts identified by exact `AETH-XXXX-XXXX` IDs.

## Architecture

- **`desktop/`** — Electron + React + TypeScript desktop workbench with `Home`, `Peers & GPUs`, `Jobs` (provider approval inbox, sandbox source preview, rank-filtered WebSocket console, `.pt` artifact downloads), and `Settings` (Control Plane URL testing, profile editing, local worker summary).
- **`backend/`** — FastAPI control plane backed by PostgreSQL 18 (`asyncpg` + Alembic) and RustFS S3 object storage (`boto3` SigV4 presigned URLs, split `S3_ENDPOINT_URL` / `S3_PUBLIC_ENDPOINT_URL`, bucket CORS, auth/revocation, friend discovery, worker liveness, DDP quorum + rendezvous port allocation, and auto-expiry sweepers). Includes `backend/Dockerfile` for production container builds.
- **`worker/`** — Modular Python daemon and hardened Docker GPU sandbox (`gpu_probe.py`, `api_client.py`, `job_executor.py`, `agent.py`, `safety.py`, `archive_utils.py`, `deps_staging.py`, `docker_launcher.py`, `runner.py`) running non-root `aether-trainer:latest` CUDA containers with immediate sharing-kill-switch & sibling abort support.
- **`infra/`** — Local development Compose (`infra/docker-compose.yml`) plus production Compose (`infra/docker-compose.prod.yml`) and Caddy HTTPS reverse proxy config (`infra/Caddyfile.example`). See [`infra/README.md`](infra/README.md).
- **`examples/`** — Reference training bundles (`tiny_mlp_cuda/` and `ddp_mlp/`).

For a detailed module-by-module reading path, see [`CODEBASE_GUIDE.md`](CODEBASE_GUIDE.md).

## Quick Start (Local Development)

1. **Start PostgreSQL 18 and RustFS:**
   ```bash
   cd infra
   docker compose up -d
   ```

2. **Migrate and run the FastAPI control plane:**
   ```bash
   cd backend
   uv sync
   uv run alembic upgrade head
   uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
   ```

3. **Build the trainer image (once) and start a worker node:**
   ```bash
   cd worker
   docker build -f Dockerfile.trainer -t aether-trainer:latest .
   uv sync
   uv run python gpu_probe.py
   uv run python agent.py --api-url http://127.0.0.1:8000 --email you@example.com --password 'your-password'
   ```

4. **Launch the Electron desktop app:**
   ```bash
   cd desktop
   npm install
   npm run dev
   ```

## Tests & CI

GitHub Actions CI (`.github/workflows/ci.yml`) runs on pushes and pull requests to `master`:

- **Backend:** PostgreSQL 18 + RustFS services, `uv run alembic upgrade head`, `uv run pytest -v`
- **Worker (CPU/Mocked CI):** `uv run pytest -v tests/test_runner.py -k "test_safety_scanner or test_safe_extract or test_daemon_wait or test_requirements_validator or test_distributed_container_env"` (full CUDA/Docker E2E tests run locally on NVIDIA hosts via `cd worker && uv run pytest -v`)
- **Desktop:** `cd desktop && npm ci && npm run typecheck && npm test && npm run build`

## Desktop Packaging (`electron-builder`)

```bash
cd desktop
npm run pack:dir     # Unpacked Linux bundle -> desktop/release/linux-unpacked
npm run dist:linux   # Linux AppImage + deb -> desktop/release/
npm run dist:win     # Windows NSIS installer -> desktop/release/
npm run dist:mac     # macOS DMG -> desktop/release/
```

## Production Deployment

Production deployment using `backend/Dockerfile`, `infra/docker-compose.prod.yml`, and `infra/Caddyfile.example` is documented in [`infra/README.md`](infra/README.md).
