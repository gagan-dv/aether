# Aether

Peer-to-peer GPU sharing and distributed PyTorch (`Single GPU` & `DistributedDataParallel`) orchestration across trusted contacts identified by exact `AETH-XXXX-XXXX` IDs.

## Architecture

- **`desktop/`** — Electron + React + TypeScript desktop client using an edge-to-edge **Dracula** bento shell (`ClusterSyncContext` live store with visibility-aware polling, coalesced WebSocket updates, and deduplicated native notifications):
  - Centered floating top pill navigation (`Home`, `Peers & GPUs`, `Jobs`, `Settings`) with live count pills for incoming friend requests and pending job approvals.
  - **`Home`**: Compact horizontal `Local Node` strip (`Start Worker` / `Stop Worker`, sharing kill-switch, `+ New Job`), animated `Peer Network` orbital mesh, ready peer GPU rows with 1-click `Run Job`, `LocalVramMeter`, and recent jobs feed.
  - **`Peers & GPUs`**: Exact `AETH-XXXX-XXXX` search, friend request inbox, trusted friends roster with unified `Ready` / `Busy` / `Offline` status, rich GPU/CUDA/PyTorch runtime pills (`tabular-nums`), pre-flight `Test Reachability` (`LAN` / `Tailscale Mesh` / `Direct WAN` RTT badge), and 1-click `Run Job`.
  - **`Jobs`**: `Needs Approval` provider inbox, pre-approval archive & AST inspection, DDP `Ranks` strip with per-rank log filtering, live WebSocket console, 1-click `Download Logs (.txt)`, and verified `.pt` artifact downloads.
  - **`Settings`**: `ServerUrlControl` with LAN auto-discovery and `/health` latency test, inline profile editing, local worker GPU/CUDA/driver/PyTorch pills, managed worker Start/Stop controls, and collapsible `Headless CLI` drawer.
- **`backend/`** — FastAPI control plane backed by PostgreSQL 18 (`asyncpg` + Alembic migrations `0001`–`0007`) and RustFS S3 object storage (`boto3` SigV4 presigned URLs, split `S3_ENDPOINT_URL` / `S3_PUBLIC_ENDPOINT_URL`, bucket CORS, auth/revocation, friend discovery, worker liveness, extended GPU/runtime telemetry, pre-flight peer TCP reachability probes `GET /api/v1/gpus/{worker_id}/reachability`, DDP quorum + rendezvous port allocation, and auto-expiry sweepers). Services are decomposed into focused modules (`job_validation.py`, `job_hydration.py`, `job_state_machine.py`, `job_worker_ops.py`, `job_sweeper.py`, `job_preview.py`). Includes `backend/Dockerfile` (built from repository root so `shared/` is packaged cleanly).
- **`shared/`** — Pure-stdlib unified security policy (`shared/aether_policy.py`) imported by both `backend/` and `worker/` for AST safety scanning, strict PEP 508 `requirements.txt` validation, POSIX relative-path traversal guards, and zip/tar symlink & special-entry rejection.
- **`worker/`** — Modular Python daemon and hardened Docker GPU sandbox (`gpu_probe.py` with compute capability, driver version, and cached PyTorch/CUDA runtime fallbacks; `api_client.py`; `job_executor.py`; `agent.py`; `safety.py`; `archive_utils.py`; `deps_prep.py` + `deps_staging.py` with fail-closed non-`0777` persistent wheel caching; `docker_launcher.py` with DDP interface pinning; `runner.py`) running non-root `aether-trainer:latest` CUDA containers with immediate sharing-kill-switch & sibling abort support.
- **`infra/`** — Local development Compose (`infra/docker-compose.yml`) plus production Compose (`infra/docker-compose.prod.yml`, building `backend/Dockerfile` from repo root) and Caddy HTTPS reverse proxy config (`infra/Caddyfile.example`). See [`infra/README.md`](infra/README.md).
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

GitHub Actions CI (`.github/workflows/ci.yml`) runs on pushes and pull requests to `master` with `PYTHONPATH: ${{ github.workspace }}` so both Python jobs import `shared/aether_policy.py`:

- **Backend:** PostgreSQL 18 + RustFS services, `uv run alembic upgrade head`, `uv run pytest -v`
- **Worker (CPU/Mocked CI):** `uv run pytest -v tests/test_runner.py -k "test_safety_scanner or test_safe_extract or test_daemon_wait or test_requirements_validator or test_distributed_container_env"` (full CUDA/Docker E2E tests run locally on NVIDIA hosts via `cd worker && uv run pytest -v`)
- **Desktop:** `cd desktop && npm ci && npm run typecheck && npm test && npm run build`

## Desktop Packaging (`electron-builder`)

Configured in `desktop/package.json` outputting to `desktop/release/` (ignored in `.gitignore`):

```bash
cd desktop
npm run pack:dir     # Unpacked Linux bundle -> desktop/release/linux-unpacked
npm run dist:linux   # Linux AppImage + deb -> desktop/release/
npm run dist:win     # Windows NSIS installer -> desktop/release/
npm run dist:mac     # macOS DMG -> desktop/release/
```

## Production Deployment

Production deployment using `backend/Dockerfile` (build context `.`), `infra/docker-compose.prod.yml`, and `infra/Caddyfile.example` is documented in [`infra/README.md`](infra/README.md).
