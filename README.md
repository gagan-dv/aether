# Aether

Peer-to-peer GPU sharing and distributed PyTorch (`Single GPU` & `DistributedDataParallel`) orchestration across trusted contacts identified by exact `AETH-XXXX-XXXX` IDs.

## Architecture

- **`desktop/`** — Electron + React + TypeScript desktop client (`Home`, `Peers & GPUs`, `Jobs`, and modal `Settings` with `Same Wi-Fi / LAN` vs `Different Wi-Fi / Remote` connection picker, managed local worker Start/Stop, pre-approval code/AST viewer, live WebSocket logs, and artifact downloads).
- **`backend/`** — FastAPI control plane backed by PostgreSQL 18 (`asyncpg`, Alembic migrations `0001`–`0008`) and RustFS S3 object storage (`boto3` SigV4 presigned URLs, split internal/public endpoints, trusted-proxy forwarded header gating, and modular `app/services/job_lifecycle/` package).
- **`shared/`** — Pure-stdlib security policy (`shared/aether_policy.py`) shared by `backend/` and `worker/` for AST scanning, PEP 508 `requirements.txt` validation, path-traversal guards, and archive symlink/special-entry rejection.
- **`worker/`** — Python GPU daemon and hardened Docker sandbox (`aether-trainer:latest`) with bounded archive extraction, isolated workspace copying, NVML telemetry, kernel-TUN mesh manager, and immediate kill-switch / sibling cancellation.
- **`infra/`** — Local dev Compose (`docker-compose.yml`), production Compose (`docker-compose.prod.yml` with optional `--profile mesh` Headscale), `Caddyfile.example`, `headscale/config.yaml.example`, and `.env.example`. See [`infra/README.md`](infra/README.md).
- **`examples/`** — Reference training bundles (`tiny_mlp_cuda/` and `ddp_mlp/`).

Historical design and onboarding write-ups live in [`docs/archive/`](docs/archive/) (`PRODUCT.md`, `CODEBASE_GUIDE.md`, `DESIGN.md`).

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

3. **Build the trainer image (once) and start a worker:**
   ```bash
   cd worker
   docker build -f Dockerfile.trainer -t aether-trainer:latest .
   uv sync
   uv run python gpu_probe.py
   uv run python agent.py --api-url http://127.0.0.1:8000 --email you@example.com --password 'your-password'
   ```
   Or launch the desktop client and use **Start Worker** after signing in.

4. **Launch the Electron desktop app:**
   ```bash
   cd desktop
   npm install
   npm run dev
   ```

## First-Run Endpoint Selection

Open **Settings** (gear icon in the top-right bar) to pick how the desktop client reaches the control plane:

- **Same Wi-Fi / LAN** — Broadcast-discovers local control planes automatically and keeps manual `http://<lan-ip>:8000` fallback. Allow TCP ports `8000` (API), `9000` (RustFS), and `29500-29699` (DDP), and avoid client-isolated campus/guest Wi-Fi.
- **Different Wi-Fi / Remote** — Connects to a public HTTPS control plane (`https://api.your-domain.com`) or a Tailscale/Headscale IP (`http://100.x.y.z:8000`). TLS certificate verification is always enforced.

On auth screens (`Login` / `Register`), the desktop app silently discovers a LAN control plane only when no custom URL is already saved.

## Networking: STUN (UDP 3478) vs DERP Relay (TCP 443)

When deploying the optional self-hosted Headscale stack (`infra/docker-compose.prod.yml --profile mesh`):

- **Direct NAT traversal** uses **STUN on `3478/udp`**. Open inbound `3478/udp` in your host firewall / cloud Security Group (`0.0.0.0/0`) for direct peer-to-peer WireGuard tunnels and lowest-latency DDP.
- **Automatic fallback**: When `3478/udp` is blocked by a cloud Security Group or strict NAT, peers transparently fall back to **DERP relay over `443/tcp`**. Connectivity still works, but relayed DDP runs have higher latency and lower throughput than direct links.
- Required production ports: `80/tcp`, `443/tcp`, `443/udp` (optional HTTP/3), and `3478/udp` (STUN). PostgreSQL (`5432`) and RustFS (`9000`) stay private on `aether-internal`.

## Security Defaults

- Forwarded headers (`X-Forwarded-Host`, `X-Forwarded-Proto`) are only honored from `TRUSTED_PROXY_CIDRS` (default: loopback and RFC1918 private bridges).
- Presigned S3 URLs use `S3_PUBLIC_ENDPOINT_URL` and reject internal service hostnames (`rustfs`, `minio`, `postgres`, `backend`, `testserver`) in `auto` mode.
- Client and worker runtimes enforce TLS verification with no insecure `verify=False` / `TLS_VERIFY=0` defaults.
- Copy `infra/.env.example` to `infra/.env` for deployments (`CORS_ORIGIN_REGEX` and `TRUSTED_PROXY_CIDRS` are single-quoted for safe shell parsing); never commit real secrets.

## Tests & CI

Run backend and worker suites **sequentially** locally (both share the `aether_test` PostgreSQL DB):

```bash
cd backend && .venv/bin/pytest -v
cd worker && .venv/bin/pytest -v
cd desktop && npm run typecheck && npm test && npm run build
```

GitHub Actions (`.github/workflows/ci.yml`) runs backend, CPU/mocked worker, and desktop checks with `PYTHONPATH` set to the repo root.

## Desktop Packaging

```bash
cd desktop
npm run pack:dir     # Unpacked Linux bundle -> desktop/release/linux-unpacked
npm run dist:linux   # AppImage + .deb -> desktop/release/
```
