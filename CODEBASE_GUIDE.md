# Aether Codebase Guide

A concise, plain-English map of the Aether codebase (Auth, Friends & Exact Aether ID Discovery, Live NVML GPU Telemetry, Sharing Kill-Switch, Pre-Approval Archive & AST Code Inspection, Hardened Docker GPU Sandbox, RustFS S3 Object Storage with direct browser CORS, Single-GPU & Multi-Worker PyTorch DDP Job Orchestration, Electron `Settings` + Profile Editing + Dynamic Control Plane URL, Per-Rank Log Filtering, `vitest` / `electron-builder` packaging, Production Docker/Caddy deploy, and GitHub Actions CI).

---

## 1. System Map

Aether is split into four top-level directories: an **Electron + React UI** (`desktop/`) that talks dynamically over HTTP and WebSockets with Bearer JWTs to a **FastAPI control plane** (`backend/`, configured per-workstation via `Settings` or `LoginView` Server URL) and transfers job archives/checkpoints directly via **RustFS** (`infra/`) presigned S3 URLs. **backend/** persists state in **PostgreSQL** (`infra/`) and signs S3v4 presigned URLs (configuring bucket CORS inside `ensure_bucket_exists`). A standalone **Python worker daemon & runner** (`worker/`) reads live GPU telemetry via `pynvml`, streams heartbeats (including `advertised_host` and `ddp_interface`) to `backend/`, claims single-GPU or ranked distributed DDP assignments, downloads and validates input bundles, runs training inside **Docker** containers (`aether-trainer:latest`, offline `network_mode="none"` for single-GPU and `network_mode="host"` with `RANK`/`WORLD_SIZE`/`MASTER_ADDR`/`MASTER_PORT` for DDP), streams rank-tagged logs over HTTP to `/events` (pushed live to Electron over `WS /api/v1/jobs/{id}/ws`), and uploads checkpoint artifacts from Rank 0 back to RustFS.

```text
+--------------------------+     HTTP + WS + Bearer JWT       +-----------------------------+
|  desktop/ (Electron UI)  |  <---------------------------->  |   backend/ (FastAPI API)    |
|  React + TypeScript      |    dynamic Server URL (/health,  |   port 8000 (uvicorn)       |
|  Home, Peers, Jobs,      |    auth, friends, workers,       |   DDP quorum + port alloc   |
|  Settings + DDP Console  |    gpus, jobs & rank-tagged /ws  |   jobs API + WS + S3v4 CORS |
+-------------+------------+                                  +--------------+--------------+
              |                                                      ^       |
              | RustFS Presigned PUT / GET (.zip & .pt)              |       | asyncpg / S3v4
              +---------------------------+                          |       v
                                          v                          |  +----+----------------------+
+--------------------------+        HTTP + Bearer JWT                |  |      infra/ (Docker)        |
|  worker/ (Daemon +       | ----------------------------------------+  |  Postgres 18 (:5432)        |
|  pynvml + Docker Runner) | <---- RustFS Presigned S3 -------------->  |  RustFS (:9000 / :9001)     |
|  -> aether-trainer GPU   |                                            +-----------------------------+
+--------------------------+
```

---

## 2. Only the Files That Matter

Only human-written source files inside `desktop/src/`, `backend/app/`, `worker/`, `examples/`, `infra/`, and `.github/` are listed below (every Python `__init__.py` package marker and binary font file is omitted):

```text
desktop/src/
├── main.tsx                             # Mounts React <App /> and imports the CSS font, token, and layout stylesheets.
├── App.tsx                              # Top-level screen router restoring JWT sessions, syncing local worker + pending approvals, and switching between Login, Register, Home, Peers, Jobs, and Settings.
├── vite-env.d.ts                        # Declares Vite env variables (VITE_API_BASE_URL) and window.aetherDesktop typings.
├── types/aether.ts                      # Shared TypeScript interfaces for users, friends, local worker summaries, peer GPUs, single/DDP jobs, ranked events, timings, and artifacts.
├── services/
│   ├── config.ts                        # Dynamic Control Plane URL storage helpers (get/set/reset `aether.api_base_url`) and `/health` latency probe.
│   ├── api.ts                           # Dynamic HTTP + S3 transfer client resolving `getApiBaseUrl()` per call and normalizing backend payloads and errors.
│   └── jobStream.ts                     # Authenticated WebSocket log stream with dynamic `ws://`/`wss://` URL resolution, cursor backfill, and `connected`/`reconnecting`/`stale`/`closed` state.
├── utils/
│   ├── format.ts                        # Pure formatters for VRAM MB/GB, byte sizes, SHA-256 truncation/hashing, 24-segment meter counts, status metadata, and relative timestamps.
│   └── spotlight.ts                     # Cursor-tracking CSS variable helper (`--mouse-x`, `--mouse-y`) powering bento card spotlight highlights.
├── components/
│   ├── BrandMark.tsx                    # Renders the inline SVG Aether logo icon used in auth plates and the sidebar.
│   ├── CopyIdControl.tsx                # Copy-to-clipboard button/pill for Aether IDs, SHA-256 hashes, and CLI commands with timed "Copied" confirmation.
│   ├── LoginView.tsx                    # Email/password login form with collapsible Server URL configuration drawer (`Test`/`Save`/`Reset`).
│   ├── RegisterView.tsx                 # Node registration form and post-signup "Aether ID Issued" confirmation card.
│   ├── Sidebar.tsx                      # Persistent left navigation rail (`Home`, `Peers & GPUs`, `Jobs`, `Settings`), copyable user Aether ID pill, Jobs approval badge, and Logout button.
│   ├── HomeView.tsx                     # Home workspace polling /workers/me, /gpus/available, /friends, and /jobs every 5s, coordinating sharing toggles and one-click Start/Stop Worker controls.
│   ├── ProviderInterlockCard.tsx        # Displays local NVIDIA GPU telemetry, 240° arc gauge, 24-segment Used/Free VRAM bar, sparkline, and GPU sharing kill-switch.
│   ├── ClusterTopologyCard.tsx          # Orbital SVG topology diagram connecting local node hub with trusted friend GPUs.
│   ├── PeerGpusPanel.tsx                # Panel showing accepted friends' online sharing-enabled GPUs with one-click Submit Job dispatch.
│   ├── RecentJobsPanel.tsx              # Live recent training jobs ledger with `Single` / `DDP ×N` mode tags, click-through to job detail, and `+ New Job` action.
│   ├── PeersView.tsx                    # Exact `AETH-XXXX-XXXX` search, incoming/outgoing friend request actions, trusted friends roster, and 2-step inline unfriend.
│   ├── JobsView.tsx                     # Jobs workbench hosting the Needs Approval provider inbox, filterable job ledger (`DDP ×N` tags), and live job detail coordination.
│   ├── JobCodePreviewPanel.tsx          # Pre-approval archive inspector displaying `AST Clean` / warning pills, file selector tabs, and static line-numbered monospace source viewer.
│   ├── JobDetailPanel.tsx               # Right-hand inspector showing pre-approval Code & Files preview (right above Approve/Reject), DDP topology + `Ranks` strip, rank log filter pills, stale WS badge, phase timings, console, and artifacts.
│   ├── SubmitJobModal.tsx               # Single GPU / Distributed (DDP) submission modal with peer checklist (`advertised_host`), optional `Dataset Reference`, backend selector, SHA-256 hashing, and RustFS upload.
│   ├── ServerUrlControl.tsx             # Shared Server URL input + LAN auto-discovery (`Found on LAN: <ip>:8000`) + `Test` (latency ms pill) + `Save` + `Reset` control reused by `LoginView` and `SettingsView`.
│   └── SettingsView.tsx                 # 3-card Settings bento view with `ServerUrlControl`, inline display-name editing (`PATCH /api/v1/auth/me`), and interactive `Local Worker Node` start/stop + collapsible CLI drawer.
├── __tests__/
│   ├── JobDetailPanel.test.tsx          # React Testing Library specs for pre-approval Code & Files preview rendering, AST pills, file switching, and Inspect Code toggle.
│   ├── WorkerAndDiscovery.test.tsx      # React Testing Library specs for LAN discovery pills (`aetherDiscovery.scan`) and one-click Start/Stop Worker controls.
│   ├── config.test.ts                   # Vitest unit specs for server URL normalization, localStorage persistence, and `/health` probing.
│   ├── format.test.ts                   # Vitest unit specs for status pill formatting (`pending` / `pending_approval`) and byte/duration formatters.
│   ├── JobDetailPanel.test.tsx          # React Testing Library specs for automatic pending-approval code preview, AST findings, and file switching.
│   └── SubmitJobModal.test.tsx          # React Testing Library specs for Single GPU vs. DDP `< 2` / `>= 2` peer gating and `dataset_reference` submission.
└── styles/
    ├── fonts.css                        # Loads local Inter and JetBrains Mono .woff2 fonts from src/assets/fonts/.
    ├── tokens.css                       # Defines CSS design variables for obsidian/indigo surfaces, signals (indigo/sage/amber/crimson), typography, and radii.
    └── global.css                       # Component and responsive layout styles across auth screens, sidebar, interlock card, jobs workbench, DDP ranks, and settings.

backend/app/
├── main.py                              # Creates the FastAPI app, configures CORS and AppServiceError JSON responses, mounts routers, and runs background staleness sweepers.
├── core/
│   ├── config.py                        # Loads runtime settings (DB URL, JWT keys/expiry, 30s heartbeat timeout, S3/RustFS credentials, CORS) from backend/.env.
│   ├── database.py                      # Lazily builds the async SQLAlchemy engine/session factory and exposes the get_db dependency.
│   ├── exceptions.py                    # Defines AppServiceError for mapping service errors to structured JSON HTTP status codes.
│   └── security.py                      # Hashes/verifies passwords with Argon2 and signs/validates HS256 JWT access tokens.
├── models/
│   ├── user.py                          # ORM table `users` storing accounts, Argon2 password hashes, and unique AETH-XXXX-XXXX IDs.
│   ├── revoked_token.py                 # ORM table `revoked_tokens` tracking invalidated JWT `jti` IDs after logout.
│   ├── friendship.py                    # ORM table `friendships` storing requester/receiver directed edges with pending/accepted/rejected state.
│   ├── worker.py                          # ORM table `workers` storing registered host machines, sharing_enabled, advertised_host, ddp_interface, online status, and last_seen.
│   ├── gpu_device.py                    # ORM table `gpu_devices` storing per-GPU VRAM, utilization, temperature, and status telemetry.
│   ├── job.py                           # ORM table `jobs` storing submitted training jobs, training_mode, world_size, entrypoints, configs, runtime_metadata, and statuses.
│   ├── job_approval.py                  # ORM table `job_approvals` tracking provider approval decisions per (job_id, worker_id).
│   ├── job_worker.py                    # ORM table `job_workers` tracking per-worker rank assignment, start/finish timestamps, and execution status.
│   ├── job_event.py                     # ORM table `job_events` storing strictly ordered (`seq`) audit events and streamed training log lines.
│   └── artifact.py                      # ORM table `artifacts` storing RustFS storage keys, SHA-256 hashes, and byte sizes for input/output files.
├── schemas/
│   ├── auth.py                          # Pydantic request/response models for registration, login, user profile, JWTs, and /health.
│   ├── friends.py                       # Pydantic contracts for Aether ID search, friend requests, accept/reject decisions, and rosters.
│   ├── jobs.py                          # Pydantic contracts for single/DDP job submission, archive code previews (`JobArchivePreviewResponse`), quorum approvals, ranked workers, claiming, batched events, completion, and WS feeds.
│   └── workers.py                       # Pydantic contracts for worker registration/heartbeats (including advertised_host/ddp_interface), sharing toggles, and available peer GPUs.
├── routers/
│   ├── auth.py                          # /api/v1/auth routes (/register, /login, /logout, /me, PATCH /me) and the require_auth Bearer JWT guard.
│   ├── friends.py                       # /api/v1/friends routes (/search, /requests, /{id}/respond, DELETE /{id}) behind require_auth.
│   ├── jobs.py                          # /api/v1/jobs routes (submit, upload-complete, list/detail, pre-approval /preview, respond, stop, events, presign, complete, and rank-enriched WS).
│   └── workers.py                       # /api/v1/workers and /api/v1/gpus routes (/register, /heartbeat, /sharing, /me, /{id}/jobs/claim, /gpus/available).
└── services/
    ├── auth_service.py                  # Implements registration with unique Aether ID allocation, login verification, token validation, and logout.
    ├── friend_service.py                # Enforces exact Aether ID search, duplicate/self guards, atomic accept/reject, and transactional unfriend.
    ├── job_ddp.py                       # Validates multi-worker DDP targets, locks friendships/workers in canonical order, and allocates DDP rendezvous ports (29500-29699).
    ├── job_hydration.py                 # Batch-hydrates jobs, approvals, ranked JobWorkerSummary lists, and DDP metadata for list/detail responses.
    ├── job_execution.py                 # Implements SKIP LOCKED claiming, ranked event ingestion, Rank-0-only artifact presigning, and DDP completion quorum.
    ├── job_lifecycle.py                 # Cancels sibling DDP ranks, sweeps stale workers/jobs/abandoned uploads, and cleans RustFS prefixes.
    ├── job_preview.py                   # Fetches uploaded RustFS archives for `GET /api/v1/jobs/{id}/preview`, filters binary/oversized files, and runs static AST/requirements safety scans.
    ├── job_queries.py                   # Validates paths/hashes and serves participant job detail and cursor-paginated `worker_rank`-enriched event feeds.
    ├── job_service.py                   # Orchestrates single/DDP job submission, upload verification, all-peer quorum approval, and stop requests.
    ├── lan_discovery.py                 # Lightweight UDP broadcast responder (`37020`) and optional `zeroconf` mDNS announcer for zero-config LAN control-plane discovery.
    ├── storage_service.py               # Manages RustFS S3 buckets, path-style presigned PUT/GET URLs (with `S3_PUBLIC_ENDPOINT_URL=auto` per-request derivation), object metadata/delete, and SHA-256 verification.
    └── worker_service.py                # Upserts workers/GPUs with advertised_host/ddp_interface, tracks liveness, toggles sharing, and lists friend GPUs.

worker/
├── Dockerfile.trainer                   # Defines the non-root (UID 10001) CUDA 13.2 PyTorch trainer image (`aether-trainer:latest`).
├── gpu_probe.py                         # Uses nvidia-ml-py (pynvml) to read GPU name, total/free VRAM, utilization %, temperature, and CUDA version.
├── api_client.py                        # Typed httpx control-plane client for auth, worker register/heartbeat, claiming, batched events, and presigned S3 transfers.
├── job_executor.py                      # Per-job worker execution pipeline: archive download/verification, AST preflight, container run, and output uploads.
├── agent.py                             # CLI/managed daemon (`--api-url`, auto-detecting outbound LAN IP when `--advertise-host` is omitted) managing heartbeats, polling, and kill-switch/sibling abort loops.
├── safety.py                            # Static AST and requirements.txt pre-flight UX filter flagging blocked imports, calls, and non-PyPI URLs.
├── archive_utils.py                     # Safe zip/tar.gz extraction (Zip/Tar Slip + symlink traversal guards), workspace cleanup, and SHA-256 hashing.
├── deps_staging.py                      # Strict PEP 508 requirements validation and Stage-1 CPU-only wheel staging lifecycle.
├── docker_launcher.py                   # Hardened Docker container spec/executor builder (`network_mode="none"` vs. `host` + NCCL/Gloo env, GPU passthrough, cgroups).
├── runner.py                            # High-level `ContainerJobRunner` orchestrator coordinating `archive_utils`, `safety`, `deps_staging`, and `docker_launcher`.
├── pyproject.toml                       # Declares worker dependencies (`nvidia-ml-py`, `httpx`, `pydantic-settings`, `docker`) cleanly without host PyTorch.
└── .env.example                         # Documents optional AETHER_* environment variables for configuring worker/agent.py.

examples/
├── tiny_mlp_cuda/                       # Single-GPU PyTorch CUDA training sample producing `/workspace/output/model.pt`.
└── ddp_mlp/                             # Multi-worker PyTorch `DistributedDataParallel` training sample supporting `auto`/`nccl`/`gloo` and Rank-0 outputs.

infra/
├── docker-compose.yml                   # Defines the local Postgres 18 (:5432) and RustFS (:9000/:9001) development containers.
├── docker-compose.prod.yml              # Production stack deploying Postgres 18, RustFS, containerized `backend/Dockerfile`, and Caddy reverse proxy.
├── Caddyfile.example                    # Automatic TLS reverse-proxy template routing `/api/*`, `/ws/*`, `/health` to FastAPI and `s3.*` (`Host` preserved) to RustFS.
├── README.md                            # Local Compose setup and Tailscale / VPS Caddy HTTPS deployment instructions.
└── .env                                 # Holds container database credentials, ports, and RustFS access keys for docker compose.

.github/workflows/
└── ci.yml                               # GitHub Actions CI running backend Alembic+pytest (Postgres+RustFS), worker CPU/mocked tests, and desktop typecheck+vitest+build.
```

*(Outside those source trees, `desktop/electron/main.ts`, `desktop/electron/workerManager.ts`, `desktop/electron/lanDiscovery.ts`, and `desktop/electron/preload.cts` create the sandboxed Chromium window and expose the `aetherWorker` and `aetherDiscovery` IPC bridges.)*

---

## 3. Exact Reading Order (Start Here -> 1 to 12)

Read these **12 files in order** to understand the application backbone and trace all four working end-to-end flows:

- **Flow 1 (Auth, Dynamic Server URL & Token):** `1 -> 2 -> 3 -> 4 -> 5`
- **Flow 2 (Search Aether ID & Friendship):** `2 -> 3 -> 6 -> 7`
- **Flow 3 (NVML Probe -> Heartbeat -> Home & Kill-Switch):** `8 -> 9 -> 10 -> 2 -> 11 -> 12`

1. [`desktop/src/App.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/App.tsx) — **Start here.** On boot it calls `api.getSession()`, restores an authenticated user straight into the shell, tracks the active local worker + pending approvals, and switches cleanly between `HomeView`, `PeersView`, `JobsView`, and `SettingsView`.
2. [`desktop/src/services/api.ts`](file:///home/gagan/Documents/Projects/Aether/desktop/src/services/api.ts) — Every backend HTTP call lives here (using [`desktop/src/services/config.ts`](file:///home/gagan/Documents/Projects/Aether/desktop/src/services/config.ts) dynamically per request): stores the Bearer JWT in `localStorage`, attaches `Authorization: Bearer <token>`, normalizes errors into `ApiError`, and maps FastAPI payloads into UI types.
3. [`backend/app/main.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/main.py) — Entry point for `uvicorn`: wires CORS for Electron/Vite, translates `AppServiceError` into structured `{ detail, code, field }` JSON, runs background job/worker sweepers, and mounts the auth, friends, workers, GPUs, and jobs routers.
4. [`backend/app/routers/auth.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/routers/auth.py) — **Flow 1 HTTP layer.** Exposes `/api/v1/auth/register`, `/login`, `/logout`, and `/me`, and defines `require_auth` (`HTTPBearer`) which every protected endpoint uses to extract `(user, claims)`.
5. [`backend/app/services/auth_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/auth_service.py) — **Flow 1 business logic.** Normalizes email, hashes/verifies passwords (`core/security.py`), mints collision-free `AETH-XXXX-XXXX` IDs, rejects tokens whose `jti` exists in `revoked_tokens`, and writes revocations on logout.
6. [`desktop/src/components/PeersView.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/PeersView.tsx) — **Flow 2 UI.** Validates `AETH-XXXX-XXXX` format, calls `api.lookupPeerByAetherId`, renders incoming/outgoing/trusted lists, and drives accept, reject, cancel, and two-step inline unfriend confirmation.
7. [`backend/app/services/friend_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/friend_service.py) — **Flow 2 business logic.** Enforces self-search hiding (404), duplicate/self request guards (400/409), receiver-only atomic `pending -> accepted/rejected` updates, and transactional job-approval cleanup when unfriending (mounted by `routers/friends.py`).
8. [`worker/gpu_probe.py`](file:///home/gagan/Documents/Projects/Aether/worker/gpu_probe.py) — **Flow 3 hardware telemetry.** Calls `pynvml` inside `probe_gpus()` to read live CUDA driver version, NVIDIA GPU model name, total/free VRAM MB, utilization %, and core temperature, then shuts down NVML safely.
9. [`worker/agent.py`](file:///home/gagan/Documents/Projects/Aether/worker/agent.py) — **Flow 3 worker daemon.** Resolves a JWT (`--token` or `/api/v1/auth/login`), registers the local host (`--advertise-host`, `--ddp-interface`) via `POST /api/v1/workers/register`, loops 5-second `POST /api/v1/workers/{worker_id}/heartbeat` telemetry reports, logs server-side `sharing_enabled` changes, and sends an `offline` heartbeat on `SIGINT`/`SIGTERM`.
10. [`backend/app/services/worker_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/worker_service.py) — **Flow 3 control-plane state.** Idempotently upserts `Worker` + `GpuDevice` rows (defaulting `sharing_enabled=False`), tracks `advertised_host`/`ddp_interface`, flips `sharing_enabled` via `PATCH /sharing`, marks stale heartbeats `offline` after 30s, and filters `/api/v1/gpus/available` strictly to online sharing friends (mounted by `routers/workers.py`).
11. [`desktop/src/components/HomeView.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/HomeView.tsx) — **Flow 3 polling loop.** Fetches `/api/v1/workers/me`, `/api/v1/gpus/available`, `/api/v1/friends`, and `/api/v1/jobs` every 5 seconds (ignoring stale polls during active toggle requests) and passes state down to `ProviderInterlockCard`, `ClusterTopologyCard`, `PeerGpusPanel`, and `RecentJobsPanel`.
12. [`desktop/src/components/ProviderInterlockCard.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/ProviderInterlockCard.tsx) — **Flow 3 UI & kill-switch.** Renders live GPU specs, 240° gauge, utilization/temp, worker liveness, the 24-segment Used/Free VRAM bar, and the immediate `Enable GPU Sharing` / `Disable GPU Sharing` kill-switch button.

> **Flow 4 — Phase 3/4 Single-GPU & Distributed DDP Execution Path:** Start in the UI with [`desktop/src/components/JobsView.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/JobsView.tsx) -> [`desktop/src/components/SubmitJobModal.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/SubmitJobModal.tsx) -> [`desktop/src/components/JobDetailPanel.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/JobDetailPanel.tsx) (pre-approval archive & AST inspection via [`desktop/src/components/JobCodePreviewPanel.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/JobCodePreviewPanel.tsx)) -> [`desktop/src/services/jobStream.ts`](file:///home/gagan/Documents/Projects/Aether/desktop/src/services/jobStream.ts), then follow the backend & worker pipeline through [`backend/app/routers/jobs.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/routers/jobs.py) (`GET /api/v1/jobs/{job_id}/preview` via [`backend/app/services/job_preview.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_preview.py)) -> [`backend/app/services/job_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_service.py) -> [`backend/app/services/job_ddp.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_ddp.py) -> [`backend/app/services/job_execution.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_execution.py) -> [`worker/agent.py`](file:///home/gagan/Documents/Projects/Aether/worker/agent.py) -> [`worker/runner.py`](file:///home/gagan/Documents/Projects/Aether/worker/runner.py).

---

## 4. Safe to Ignore

You rarely (or never) need to open these generated, dependency, migration, or tooling folders when reading feature logic:

| Path | What it is | Why you can ignore it day-to-day |
| --- | --- | --- |
| `backend/.venv/`, `worker/.venv/` | Python `uv` virtual environments | Auto-managed installed packages (`uv sync`); never edited directly. |
| `desktop/node_modules/` | Installed Node/Electron/React packages | Auto-managed by `npm install`; source imports come from here. |
| `desktop/dist/`, `desktop/dist-electron/`, `desktop/release/` | Vite build, compiled Electron main process, and `electron-builder` packages | Regenerated automatically by `npm run build` / `npm run pack:dir` / `npm run dist:*`. |
| `backend/alembic/` | Database migration history (`0001`–`0006`) & runner | Only touched when adding or altering PostgreSQL columns/tables. |
| `.agents/` | Installed coding-agent skills and `verify-aether` automation scripts | Tooling/E2E harness used by AI agents, not shipped inside Aether runtime code. |
| `.impeccable/` | UI design tokens, reference screenshots, and audit/review caches | Design tooling artifacts generated during frontend visual design work. |
| `backend/uv.lock`, `worker/uv.lock`, `desktop/package-lock.json`, `skills-lock.json` | Machine-generated dependency resolution lockfiles | Ensure reproducible package installs; auto-updated by `uv` / `npm` / `npx skills`. |
