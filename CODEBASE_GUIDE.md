# Aether Codebase Guide

A concise, plain-English map of the Aether codebase as implemented through Phase 3B (Auth, Friends & Exact Aether ID Discovery, Live NVML GPU Telemetry, Sharing Kill-Switch, Hardened Docker GPU Sandbox, RustFS S3 Object Storage with direct browser CORS, Single-GPU Job Orchestration, Live Worker Execution, and the Electron Jobs Workbench).

---

## 1. System Map

Aether is split into four top-level directories: an **Electron + React UI** (`desktop/`) that talks over HTTP and WebSockets with Bearer JWTs to a **FastAPI control plane** (`backend/`) and transfers job archives/checkpoints directly via **RustFS** (`infra/`) presigned S3 URLs. **backend/** persists state in **PostgreSQL** (`infra/`) and signs S3v4 presigned URLs (configuring bucket CORS inside `ensure_bucket_exists`). A standalone **Python worker daemon & runner** (`worker/`) reads live GPU telemetry via `pynvml`, streams heartbeats to `backend/`, claims approved single-GPU jobs, downloads and validates input bundles, executes training inside locked-down **Docker** containers (`aether-trainer:latest`), streams logs over HTTP to `/events` (pushed live to Electron over `WS /api/v1/jobs/{id}/ws`), and uploads checkpoint artifacts back to RustFS.

```text
+--------------------------+     HTTP + WS + Bearer JWT       +-----------------------------+
|  desktop/ (Electron UI)  |  <---------------------------->  |   backend/ (FastAPI API)    |
|  React + TypeScript      |    /api/v1/auth, friends,        |   port 8000 (uvicorn)       |
|  Vite + Jobs Workbench   |    workers, gpus, jobs & /ws     |   jobs API + WS + S3v4 CORS |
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

Only human-written source files inside `desktop/src/`, `backend/app/`, `worker/`, and `infra/` are listed below (every Python `__init__.py` package marker and binary font file is omitted):

```text
desktop/src/
├── main.tsx                             # Mounts React <App /> and imports the CSS font, token, and layout stylesheets.
├── App.tsx                              # Top-level screen router restoring JWT sessions, syncing pending-approval counts, and switching between Login, Register, Home, Peers, and Jobs.
├── vite-env.d.ts                        # Declares Vite env variables (VITE_API_BASE_URL) and window.aetherDesktop typings.
├── types/aether.ts                      # Shared TypeScript interfaces for users, friends, local worker telemetry, peer GPUs, jobs, events, timings, and artifacts.
├── services/api.ts                      # Single HTTP + WebSocket + S3 transfer client talking to FastAPI endpoints and presigned RustFS URLs.
├── utils/format.ts                      # Pure formatters for VRAM MB/GB, byte sizes, SHA-256 truncation/hashing, 24-segment meter counts, status metadata, and relative timestamps.
├── components/
│   ├── BrandMark.tsx                    # Renders the inline SVG Aether logo icon used in auth plates and the sidebar.
│   ├── CopyIdControl.tsx                # Copy-to-clipboard button/pill for AETH-XXXX-XXXX IDs with timed "Copied" confirmation.
│   ├── LoginView.tsx                    # Email/password login form with field validation and API error mapping.
│   ├── RegisterView.tsx                 # Node registration form and post-signup "Aether ID Issued" confirmation card.
│   ├── Sidebar.tsx                      # Persistent left navigation rail, copyable user Aether ID pill, Jobs approval-count badge, Coming-Soon Settings stub, and Logout button.
│   ├── HomeView.tsx                     # Home workspace polling /workers/me, /gpus/available, and /jobs every 5s and coordinating sharing toggles.
│   ├── ProviderInterlockCard.tsx        # Displays local NVIDIA GPU telemetry, 24-segment Used/Free VRAM bar, and the sharing kill-switch.
│   ├── PeerGpusPanel.tsx                # Table showing accepted friends' online sharing-enabled GPUs with one-click Submit Job dispatch.
│   ├── RecentJobsPanel.tsx              # Live recent training jobs ledger with direct click-through to job detail and enabled + New Training Job action.
│   ├── JobsView.tsx                     # Jobs workbench hosting the Needs Approval provider inbox, filterable job ledger, and live job detail coordination.
│   ├── JobDetailPanel.tsx               # Right-hand inspector showing job status, diagnostic banners, phase timings, auto-scrolling WebSocket console, and downloadable artifacts.
│   └── SubmitJobModal.tsx               # Three-step submission modal computing client-side SHA-256, uploading project bundles to RustFS, and verifying upload completion.
└── styles/
    ├── fonts.css                        # Loads local Inter and JetBrains Mono .woff2 fonts from src/assets/fonts/.
    ├── tokens.css                       # Defines CSS design variables for dark-mode surfaces, signals (amber/sage/crimson), typography, and radii.
    └── global.css                       # Component and responsive layout styles across auth screens, sidebar, interlock card, and tables.

backend/app/
├── main.py                              # Creates the FastAPI app, configures CORS and AppServiceError JSON responses, and mounts routers.
├── core/
│   ├── config.py                        # Loads runtime settings (DB URL, JWT keys/expiry, 30s heartbeat timeout, S3/RustFS credentials, CORS) from backend/.env.
│   ├── database.py                      # Lazily builds the async SQLAlchemy engine/session factory and exposes the get_db dependency.
│   ├── exceptions.py                    # Defines AppServiceError for mapping service errors to structured JSON HTTP status codes.
│   └── security.py                      # Hashes/verifies passwords with Argon2 and signs/validates HS256 JWT access tokens.
├── models/
│   ├── user.py                          # ORM table `users` storing accounts, Argon2 password hashes, and unique AETH-XXXX-XXXX IDs.
│   ├── revoked_token.py                 # ORM table `revoked_tokens` tracking invalidated JWT `jti` IDs after logout.
│   ├── friendship.py                    # ORM table `friendships` storing requester/receiver directed edges with pending/accepted/rejected state.
│   ├── worker.py                        # ORM table `workers` storing registered host machines, sharing_enabled flag, online status, and last_seen.
│   ├── gpu_device.py                    # ORM table `gpu_devices` storing per-GPU VRAM, utilization, temperature, and status telemetry.
│   ├── job.py                           # ORM table `jobs` storing submitted training jobs, entrypoints, configs, runtime_metadata, and statuses.
│   ├── job_approval.py                  # ORM table `job_approvals` tracking provider approval decisions per (job_id, worker_id).
│   ├── job_worker.py                    # ORM table `job_workers` tracking per-worker rank assignment, start/finish timestamps, and execution status.
│   ├── job_event.py                     # ORM table `job_events` storing strictly ordered (`seq`) audit events and streamed training log lines.
│   └── artifact.py                      # ORM table `artifacts` storing RustFS storage keys, SHA-256 hashes, and byte sizes for input/output files.
├── schemas/
│   ├── auth.py                          # Pydantic request/response models for registration, login, user profile, JWTs, and /health.
│   ├── friends.py                       # Pydantic contracts for Aether ID search, friend requests, accept/reject decisions, and rosters.
│   ├── jobs.py                          # Pydantic contracts for job submission, approval, claiming, batched events, completion, and cursor feeds.
│   └── workers.py                       # Pydantic contracts for worker registration, heartbeats, sharing toggles, and available peer GPUs.
├── routers/
│   ├── auth.py                          # /api/v1/auth routes (/register, /login, /logout, /me) and the require_auth Bearer JWT guard.
│   ├── friends.py                       # /api/v1/friends routes (/search, /requests, /{id}/respond, DELETE /{id}) behind require_auth.
│   ├── jobs.py                          # /api/v1/jobs routes (submit, upload-complete, list/detail, respond, stop, events, presign, complete, and WS).
│   └── workers.py                       # /api/v1/workers and /api/v1/gpus routes (/register, /heartbeat, /sharing, /me, /{id}/jobs/claim, /gpus/available).
└── services/
    ├── auth_service.py                  # Implements registration with unique Aether ID allocation, login verification, token validation, and logout.
    ├── friend_service.py                # Enforces exact Aether ID search, duplicate/self guards, atomic accept/reject, and transactional unfriend.
    ├── job_service.py                   # Orchestrates friend-scoped job submission, SHA-256 verification, approval, SKIP LOCKED claim, events, and completion.
    ├── storage_service.py               # Manages RustFS S3 buckets, path-style presigned PUT/GET URLs, object metadata/delete, and SHA-256 verification.
    └── worker_service.py                # Upserts workers/GPUs, tracks heartbeat liveness, toggles sharing (aborting active jobs), and lists friend GPUs.

worker/
├── Dockerfile.trainer                   # Defines the non-root (UID 10001) CUDA 13.2 PyTorch trainer image (`aether-trainer:latest`).
├── gpu_probe.py                         # Uses nvidia-ml-py (pynvml) to read GPU name, total/free VRAM, utilization %, temperature, and CUDA version.
├── agent.py                             # CLI daemon registering GPUs, sending heartbeats, claiming jobs, running Docker sandboxes, streaming logs, and uploading outputs.
├── safety.py                            # Static AST and requirements.txt pre-flight UX filter flagging blocked imports, calls, and non-PyPI URLs.
├── runner.py                            # Hardened Docker GPU runner (`ContainerJobRunner`) enforcing offline network, read-only rootfs, cgroup limits, cancel(), and SHA-256 outputs.
├── pyproject.toml                       # Declares worker dependencies (`nvidia-ml-py`, `httpx`, `pydantic-settings`, `docker`) cleanly without host PyTorch.
└── .env.example                         # Documents optional AETHER_* environment variables for configuring worker/agent.py.

infra/
├── docker-compose.yml                   # Defines the local Postgres 18 (:5432) and RustFS (:9000/:9001) development containers.
└── .env                                 # Holds container database credentials, ports, and RustFS access keys for docker compose.
```

*(Outside those four source trees, `desktop/electron/main.ts` and `desktop/electron/preload.cts` create the sandboxed Chromium window.)*

---

## 3. Exact Reading Order (Start Here -> 1 to 12)

Read these **12 files in order** to understand the application backbone and trace all three working end-to-end flows:

- **Flow 1 (Auth & Token):** `1 -> 2 -> 3 -> 4 -> 5`
- **Flow 2 (Search Aether ID & Friendship):** `2 -> 3 -> 6 -> 7`
- **Flow 3 (NVML Probe -> Heartbeat -> Home & Kill-Switch):** `8 -> 9 -> 10 -> 2 -> 11 -> 12`

1. [`desktop/src/App.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/App.tsx) — **Start here.** On boot it calls `api.getSession()`, restores an authenticated user straight into the shell, syncs the sidebar pending-approval badge, and switches cleanly between `HomeView`, `PeersView`, and `JobsView`.
2. [`desktop/src/services/api.ts`](file:///home/gagan/Documents/Projects/Aether/desktop/src/services/api.ts) — Every backend HTTP call lives here: stores the Bearer JWT in `localStorage`, attaches `Authorization: Bearer <token>`, normalizes errors into `ApiError`, and maps FastAPI payloads into UI types.
3. [`backend/app/main.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/main.py) — Entry point for `uvicorn`: wires CORS for Electron/Vite, translates `AppServiceError` into structured `{ detail, code, field }` JSON, and mounts the auth, friends, workers, and GPUs routers.
4. [`backend/app/routers/auth.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/routers/auth.py) — **Flow 1 HTTP layer.** Exposes `/api/v1/auth/register`, `/login`, `/logout`, and `/me`, and defines `require_auth` (`HTTPBearer`) which every protected endpoint uses to extract `(user, claims)`.
5. [`backend/app/services/auth_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/auth_service.py) — **Flow 1 business logic.** Normalizes email, hashes/verifies passwords (`core/security.py`), mints collision-free `AETH-XXXX-XXXX` IDs, rejects tokens whose `jti` exists in `revoked_tokens`, and writes revocations on logout.
6. [`desktop/src/components/PeersView.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/PeersView.tsx) — **Flow 2 UI.** Validates `AETH-XXXX-XXXX` format, calls `api.lookupPeerByAetherId`, renders incoming/outgoing/trusted lists, and drives accept, reject, cancel, and two-step inline unfriend confirmation.
7. [`backend/app/services/friend_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/friend_service.py) — **Flow 2 business logic.** Enforces self-search hiding (404), duplicate/self request guards (400/409), receiver-only atomic `pending -> accepted/rejected` updates, and transactional job-approval cleanup when unfriending (mounted by `routers/friends.py`).
8. [`worker/gpu_probe.py`](file:///home/gagan/Documents/Projects/Aether/worker/gpu_probe.py) — **Flow 3 hardware telemetry.** Calls `pynvml` inside `probe_gpus()` to read live CUDA driver version, NVIDIA GPU model name, total/free VRAM MB, utilization %, and core temperature, then shuts down NVML safely.
9. [`worker/agent.py`](file:///home/gagan/Documents/Projects/Aether/worker/agent.py) — **Flow 3 worker daemon.** Resolves a JWT (`--token` or `/api/v1/auth/login`), registers the local host via `POST /api/v1/workers/register`, loops 5-second `POST /api/v1/workers/{worker_id}/heartbeat` telemetry reports, logs server-side `sharing_enabled` changes, and sends an `offline` heartbeat on `SIGINT`/`SIGTERM`.
10. [`backend/app/services/worker_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/worker_service.py) — **Flow 3 control-plane state.** Idempotently upserts `Worker` + `GpuDevice` rows (defaulting `sharing_enabled=False`), refreshes `last_seen`, flips `sharing_enabled` via `PATCH /sharing`, marks stale heartbeats `offline` after 30s, and filters `/api/v1/gpus/available` strictly to online sharing friends (mounted by `routers/workers.py`).
11. [`desktop/src/components/HomeView.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/HomeView.tsx) — **Flow 3 polling loop.** Fetches `/api/v1/workers/me` and `/api/v1/gpus/available` every 5 seconds (ignoring stale polls during active toggle requests) and passes state down to `ProviderInterlockCard`, `PeerGpusPanel`, and `RecentJobsPanel`.
12. [`desktop/src/components/ProviderInterlockCard.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/ProviderInterlockCard.tsx) — **Flow 3 UI & kill-switch.** Renders live GPU specs, utilization/temp, worker liveness, the 24-segment Used/Free VRAM bar, and the immediate `Enable GPU Sharing` / `Disable GPU Sharing` kill-switch button.

> **Flow 4 — Phase 3A/3B Single-GPU Job Submission, Approval, Live Streaming & Execution Path:** Start in the UI with [`desktop/src/components/JobsView.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/JobsView.tsx) -> [`desktop/src/components/SubmitJobModal.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/SubmitJobModal.tsx) -> [`desktop/src/components/JobDetailPanel.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/JobDetailPanel.tsx) -> [`desktop/src/services/api.ts`](file:///home/gagan/Documents/Projects/Aether/desktop/src/services/api.ts), then follow the backend & worker pipeline through [`backend/app/routers/jobs.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/routers/jobs.py) -> [`backend/app/services/job_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_service.py) -> [`backend/app/services/storage_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/storage_service.py) -> [`worker/agent.py`](file:///home/gagan/Documents/Projects/Aether/worker/agent.py) -> [`worker/safety.py`](file:///home/gagan/Documents/Projects/Aether/worker/safety.py) -> [`worker/runner.py`](file:///home/gagan/Documents/Projects/Aether/worker/runner.py) -> [`worker/Dockerfile.trainer`](file:///home/gagan/Documents/Projects/Aether/worker/Dockerfile.trainer).

---

## 4. Safe to Ignore

You rarely (or never) need to open these generated, dependency, migration, or tooling folders when reading feature logic:

| Path | What it is | Why you can ignore it day-to-day |
| --- | --- | --- |
| `backend/.venv/`, `worker/.venv/` | Python `uv` virtual environments | Auto-managed installed packages (`uv sync`); never edited directly. |
| `desktop/node_modules/` | Installed Node/Electron/React packages | Auto-managed by `npm install`; source imports come from here. |
| `desktop/dist/`, `desktop/dist-electron/` | Vite + Electron compiled JS/CSS/HTML output | Regenerated automatically by `npm run build` / `npm run dev`. |
| `backend/alembic/` | Database migration history (`0001`–`0004`) & runner | Only touched when adding or altering PostgreSQL columns/tables. |
| `.agents/` | Installed coding-agent skills and `verify-aether` automation scripts | Tooling/E2E harness used by AI agents, not shipped inside Aether runtime code. |
| `.impeccable/` | UI design tokens, reference screenshots, and audit/review caches | Design tooling artifacts generated during frontend visual design work. |
| `backend/uv.lock`, `worker/uv.lock`, `desktop/package-lock.json`, `skills-lock.json` | Machine-generated dependency resolution lockfiles | Ensure reproducible package installs; auto-updated by `uv` / `npm` / `npx skills`. |
