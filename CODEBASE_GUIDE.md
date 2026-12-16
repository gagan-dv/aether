# Aether Codebase Guide

A concise, plain-English map of the Aether codebase (Auth, Friends & Exact Aether ID Discovery, Live NVML + Compute Capability + Driver/PyTorch Telemetry, Sharing Kill-Switch, Pre-Approval Archive & Unified AST/PEP 508 Policy Inspection, Pre-Flight DDP Reachability Checks, Hardened Docker GPU Sandbox with Fail-Closed Wheel Caching, RustFS S3 Object Storage with direct browser CORS, Single-GPU & Multi-Worker PyTorch DDP Orchestration, Unified `ClusterSyncContext` Live Store, Edge-to-Edge Dracula Top-Bar Shell, 1-Click `Run Job`, `.txt` Log Export, `electron-builder` Packaging, Production Docker/Caddy Deploy, and GitHub Actions CI).

---

## 1. System Map

Aether is split into five top-level directories: an **Electron + React UI** (`desktop/`) backed by a single **ClusterSyncContext** live store that communicates over HTTP and WebSockets with Bearer JWTs to a **FastAPI control plane** (`backend/`), transfers job archives/checkpoints directly via **RustFS** (`infra/`) presigned S3 URLs, and shares static safety/archive validation rules with the worker via **shared/aether_policy.py**. **backend/** persists state in **PostgreSQL 18** (`infra/`, Alembic `0001`–`0007`) and signs S3v4 presigned URLs (configuring bucket CORS inside `ensure_bucket_exists`). A standalone **Python worker daemon & runner** (`worker/`) probes GPU hardware/runtime metadata via `pynvml` (+ cached lazy `torch` detection), streams heartbeats (including `advertised_host`, `ddp_interface`, `driver_version`, `pytorch_version`, `cuda_runtime_version`, and `compute_capability`) to `backend/`, claims single-GPU or ranked distributed DDP assignments, downloads and validates input bundles using `shared/aether_policy.py`, stages wheels with fail-closed permissions (`deps_prep.py` + `deps_staging.py`), runs training inside **Docker** containers (`aether-trainer:latest`, offline `network_mode="none"` for single-GPU and interface-pinned `network_mode="host"` with `RANK`/`WORLD_SIZE`/`MASTER_ADDR`/`MASTER_PORT` for DDP), streams rank-tagged logs over HTTP to `/events` (pushed live to Electron over `WS /api/v1/jobs/{id}/ws`), and uploads checkpoint artifacts from Rank 0 back to RustFS.

```text
+--------------------------+     HTTP + WS + Bearer JWT       +-----------------------------+
|  desktop/ (Electron UI)  |  <---------------------------->  |   backend/ (FastAPI API)    |
|  Dracula Bento Shell     |    ClusterSyncContext (5s vis.   |   port 8000 (uvicorn)       |
|  TopNavBar + Home, Peers,|    poll + WS coalescing + /gpus/ |   job_state_machine + DDP   |
|  Jobs, Settings          |    {id}/reachability + /ws)      |   quorum + S3v4 CORS        |
+-------------+------------+                                  +--------------+--------------+
              |                                                      ^       |
              | RustFS Presigned PUT / GET (.zip & .pt)              |       | asyncpg / S3v4
              +---------------------------+                          |       v
                                          v                          |  +----+----------------------+
+--------------------------+        HTTP + Bearer JWT                |  |      infra/ (Docker)        |
|  worker/ (Daemon +       | ----------------------------------------+  |  Postgres 18 (:5432)        |
|  pynvml + Docker Runner) | <---- RustFS Presigned S3 -------------->  |  RustFS (:9000 / :9001)     |
|  -> aether-trainer GPU   |                                            +-----------------------------+
+------------+-------------+                   ^
             |                                 |
             +--------> shared/aether_policy.py <--------+
                        (AST, PEP 508, archive path/symlink policy)
```

---

## 2. Only the Files That Matter

Human-written source files inside `desktop/src/`, `backend/app/`, `shared/`, `worker/`, `examples/`, `infra/`, and `.github/` (Python `__init__.py` markers and binary fonts omitted):

```text
shared/
└── aether_policy.py                     # Pure-stdlib single source of truth for AST safety rules, strict PEP 508 requirements validation, POSIX relative-path checks, and zip/tar symlink/special-entry guards.

desktop/src/
├── main.tsx                             # Mounts React <App /> and imports fonts, tokens, and the 9 modular feature stylesheets.
├── App.tsx                              # Top-level router restoring JWT sessions, managing Electron worker IPC status, and wrapping AuthenticatedShell in <ClusterSyncProvider key={user.id}>.
├── vite-env.d.ts                        # Declares Vite env variables (VITE_API_BASE_URL) and window.aetherWorker / window.aetherDiscovery typings.
├── context/
│   └── ClusterSyncContext.tsx           # Single live store owning jobs, peer GPUs, friends, local worker telemetry, visibility-aware 5s polling, WS lifecycle coalescing, sharing toggle, busy guards, and deduplicated native Notifications.
├── types/aether.ts                      # Shared TypeScript interfaces for users, friends, local worker/GPU runtime telemetry, peer reachability, single/DDP jobs, ranked events, timings, and artifacts.
├── services/
│   ├── config.ts                        # Dynamic Control Plane URL helpers (localStorage `aether.api_base_url`), pure LAN candidate selector, silent auto-discovery, and `/health` latency probe.
│   ├── apiClient.ts                     # Shared HTTP/JWT request layer, `ApiError`, token persistence, and 401 unauthorized hook.
│   ├── authAndPeersApi.ts               # Auth session/profile APIs and exact Aether ID search + friendship mutation endpoints.
│   ├── workersApi.ts                    # Worker telemetry mappers (`toLocalGpuTelemetry`, `toLocalWorkerSummary`), `/gpus/available`, `/gpus/{worker_id}/reachability`, and sharing toggle.
│   ├── jobsApi.ts                       # Job CRUD, RustFS upload/download helpers, `JOB_LIFECYCLE_EVENT_TYPES`, and `openJobLogStream`.
│   ├── api.ts                           # Thin facade re-exporting unified `api` methods and shared helpers.
│   └── jobStream.ts                     # Authenticated WebSocket log stream with dynamic `ws://`/`wss://` URL resolution, cursor backfill, and `connected`/`reconnecting`/`stale`/`closed` state.
├── utils/
│   ├── format.ts                        # Pure formatters for VRAM MB/GB, byte sizes, SHA-256 truncation/hashing, job count summaries, local GPU meter derivations, status metadata, and relative timestamps.
│   ├── peerStatus.ts                    # Unified `Ready` / `Busy` / `Offline` peer status resolver shared across Home and Peers & GPUs.
│   └── spotlight.ts                     # Cursor-tracking CSS variable helper (`--mouse-x`, `--mouse-y`) powering bento card spotlight highlights.
├── components/
│   ├── BrandMark.tsx                    # Inline SVG Aether logo icon used in auth plates and the top navigation bar.
│   ├── CopyIdControl.tsx                # Copy-to-clipboard button/pill for Aether IDs, SHA-256 hashes, and CLI commands with interruptible "Copied" state.
│   ├── RunningGpusBackdrop.tsx          # Sleek text-free animated vector GPU silhouettes and AllReduce trace rings framing LoginView / RegisterView.
│   ├── LoginView.tsx                    # Email/password login form with silent background LAN discovery and zero server-config clutter.
│   ├── RegisterView.tsx                 # Node registration form and post-signup "Aether ID Issued" confirmation card.
│   ├── TopNavBar.tsx                    # Centered floating top pill navigation (`Home`, `Peers & GPUs`, `Jobs`, `Settings`), Dracula count pills (incoming friend requests & pending approvals), copyable Aether ID chip, and Logout.
│   ├── LocalNodeStrip.tsx               # Compact horizontal Home node strip displaying GPU name, status, VRAM/load/temp (`tabular-nums`), sharing toggle, managed Start/Stop Worker, and `+ New Job`.
│   ├── LocalVramMeter.tsx               # Home VRAM utilization ring/bar readout inside the Jobs column.
│   ├── ClusterTopologyCard.tsx          # Animated Dracula SVG orbital mesh connecting Local Node with peer GPUs (`prefers-reduced-motion` aware).
│   ├── PeerGpusPanel.tsx                # Panel and `PeerGpusList` showing trusted friends' GPUs with unified status dots and 1-click `Run Job` buttons.
│   ├── RecentJobsPanel.tsx              # Recent jobs feed with monochrome summary counts, plain muted `DDP ×N · time` metadata, and single status pill.
│   ├── PeerStatusBadge.tsx              # Low-noise dot + text status indicator (`Ready`, `Busy`, `Offline`).
│   ├── HomeView.tsx                     # Edge-to-edge 2-column Home bento consuming `ClusterSyncContext` (zero local polling timers).
│   ├── PeersView.tsx                    # Exact `AETH-XXXX-XXXX` search, friend request actions, trusted friends roster with hardware/CUDA/PyTorch pills, pre-flight `Test Reachability` RTT badges (`LAN` / `Tailscale Mesh`), and 1-click `Run Job`.
│   ├── JobsView.tsx                     # Jobs workbench hosting the Needs Approval inbox, filterable job ledger, and live job detail coordination via `ClusterSyncContext`.
│   ├── JobCodePreviewPanel.tsx          # Pre-approval archive inspector displaying `AST Clean` / warning pills, file selector tabs, and static line-numbered monospace source viewer.
│   ├── JobDetailPanel.tsx               # Right-hand inspector showing `Download Logs (.txt)`, pre-approval Code & Files preview, DDP `Ranks` strip, rank log filter pills, stale WS badge, phase timings, console, and `.pt` artifacts.
│   ├── SubmitJobModal.tsx               # Single GPU / Distributed (DDP) submission modal with `initialPeerGpus` ref seeding (no mid-form poll resets), peer checklist, `Dataset Reference`, backend selector, SHA-256 hashing, and RustFS upload.
│   ├── ServerUrlControl.tsx             # Shared Server URL input + LAN auto-discovery + `Test` (latency ms pill) + `Save` + `Reset` control inside `SettingsView`.
│   └── SettingsView.tsx                 # 3-card Settings bento view with `ServerUrlControl`, inline display-name editing, local worker GPU/CUDA/driver/PyTorch pills, managed worker Start/Stop controls, and collapsible `Headless CLI` drawer.
├── __tests__/
│   ├── AuthViews.test.tsx               # Auth form and clean chrome specs for LoginView / RegisterView.
│   ├── ClusterSyncContext.test.tsx      # Visibility-aware pause/resume polling, seeded anti-spam notifications, WS replay dedup, and click navigation specs.
│   ├── HomeAndPeersBadges.test.tsx      # Unified `Ready`/`Busy` status, 1-click `Run Job`, monochrome job counts, hardware pills, and `Test Reachability` specs.
│   ├── JobDetailPanel.test.tsx          # Pre-approval Code & Files preview, AST pills, Inspect Code toggle, and `Download Logs (.txt)` export specs.
│   ├── JobsView.test.tsx                # Lifecycle event trailing debounce coalescing, dead-event rejection, and manual Refresh specs via `ClusterSyncProvider`.
│   ├── SubmitJobModal.test.tsx          # Single GPU vs. DDP `< 2` / `>= 2` peer gating and `dataset_reference` submission specs.
│   ├── TopNavBar.test.tsx               # Floating top pill bar, incoming request + pending approval badge rendering, and zero-count hiding specs.
│   ├── WorkerAndDiscovery.test.tsx      # LAN discovery pills and one-click Start/Stop Worker specs.
│   ├── config.test.ts                   # Server URL normalization, localStorage persistence, pure candidate selection, and `/health` probing specs.
│   └── format.test.ts                   # Status pill formatting and byte/duration formatter specs.
└── styles/
    ├── fonts.css                        # Local Inter and JetBrains Mono `.woff2` font faces.
    ├── tokens.css                       # Official Dracula palette tokens, surfaces, signals, easing curves (`--ease-out`, `--ease-in-out`), durations, and radii.
    ├── base.css                         # Reset, typography, buttons, status pills, spotlight shells, and empty states.
    ├── auth.css                         # Auth screen layout and animated SVG GPU backdrop styles.
    ├── nav.css                          # Floating top pill navbar, `.nav-count-pill` badges (amber approvals / purple requests), ID copy pill, and workspace frame.
    ├── home.css                         # Edge-to-edge Home strip, orbital mesh, VRAM meter, peer spotlight rows, and recent jobs feed.
    ├── peers.css                        # Lookup bar, friends roster, hardware telemetry pills, reachability pills, and request drawers.
    ├── jobs.css                         # Approval inbox, job ledger, detail header (`Download Logs (.txt)`), ranks strip, console well, and artifacts.
    ├── modals.css                       # Asymmetric modal entry/exit motion, DDP checklist, and archive picker.
    ├── settings.css                     # Settings bento grid, control-plane card, identity card, and local worker node card.
    └── interactions.css                 # Fine-pointer gated hover shine, reduced-motion overrides, and responsive breakpoints (`<= 1120px`, `<= 820px`).

backend/app/
├── main.py                              # FastAPI app factory, CORS, AppServiceError JSON mapping, routers, and background staleness sweepers.
├── core/
│   ├── config.py                        # Runtime settings from backend/.env (DB URL, JWT keys/expiry, heartbeat timeout, S3/RustFS credentials, CORS).
│   ├── database.py                      # Async SQLAlchemy engine/session factory and get_db dependency.
│   ├── exceptions.py                    # Structured AppServiceError mapped to JSON HTTP error responses.
│   └── security.py                      # Argon2 password hashing and HS256 JWT token signing/validation.
├── models/
│   ├── user.py                          # `users`: accounts, Argon2 hashes, unique `AETH-XXXX-XXXX` IDs.
│   ├── revoked_token.py                 # `revoked_tokens`: invalidated JWT `jti` IDs on logout.
│   ├── friendship.py                    # `friendships`: directed edges with pending/accepted/rejected state.
│   ├── worker.py                        # `workers`: host nodes, sharing_enabled, advertised_host, ddp_interface, cuda_version, driver_version, pytorch_version, cuda_runtime_version, online status, last_seen.
│   ├── gpu_device.py                    # `gpu_devices`: per-GPU VRAM, utilization, temperature, compute_capability, and status.
│   ├── job.py                           # `jobs`: training_mode, world_size, entrypoints, configs, runtime_metadata, and statuses.
│   ├── job_approval.py                  # `job_approvals`: provider approval decisions per `(job_id, worker_id)`.
│   ├── job_worker.py                    # `job_workers`: per-worker rank assignment, timestamps, and status.
│   ├── job_event.py                     # `job_events`: strictly ordered (`seq`) audit events and rank stdout/stderr logs.
│   └── artifact.py                      # `artifacts`: RustFS keys, SHA-256 digests, and sizes for input/output files.
├── schemas/
│   ├── auth.py                          # Auth, profile, JWT, and `/health` schemas.
│   ├── friends.py                       # Aether ID search, requests, and roster schemas.
│   ├── jobs.py                          # Single/DDP job, preview, approval, ranked worker, event, completion, and WS schemas.
│   └── workers.py                       # Worker register/heartbeat/response, optional GPU/runtime telemetry, `/gpus/available`, and `PeerReachabilityResponse` schemas.
├── routers/
│   ├── auth.py                          # `/api/v1/auth` routes and `require_auth` Bearer JWT dependency.
│   ├── friends.py                       # `/api/v1/friends` routes behind `require_auth`.
│   ├── jobs.py                          # `/api/v1/jobs` routes (submit, upload-complete, list/detail, `/preview`, respond, stop, events, presign, complete, rank-enriched WS).
│   └── workers.py                       # `/api/v1/workers` and `/api/v1/gpus` routes (`/register`, `/heartbeat`, `/sharing`, `/me`, `/{id}/jobs/claim`, `/gpus/available`, `/gpus/{worker_id}/reachability`).
└── services/
    ├── auth_service.py                  # Registration, unique Aether ID allocation, login, JWT validation, and logout revocation.
    ├── friend_service.py                # Exact Aether ID search, request guards, atomic respond, and transactional unfriend cleanup.
    ├── job_validation.py                # Pure DB-free validators (delegating POSIX paths to `shared/aether_policy.py`), status constants, `is_worker_online`, and typed `runtime_metadata` helpers.
    ├── job_hydration.py                 # Read-only batch hydration and participant queries (`list_jobs_for_user`, `get_job_detail`, `list_job_events_feed`).
    ├── job_state_machine.py             # Core atomic seam: `job_transaction(db, storage)` commit + deferred S3 cleanup, row locking, DDP quorum/port allocation, submission, approvals, stops, and sibling cancellation.
    ├── job_worker_ops.py                # Worker-facing lifecycle: `SKIP LOCKED` claiming, ranked event ingestion, Rank-0 artifact presigning, and DDP completion quorum.
    ├── job_sweeper.py                   # Background staleness sweeper expiring unapproved jobs, abandoned uploads, and offline workers using state-machine primitives.
    ├── job_preview.py                   # Fetches uploaded RustFS archives for `GET /api/v1/jobs/{id}/preview`, delegates AST/PEP 508/zip/tar/path guards to `shared/aether_policy.py`.
    ├── lan_discovery.py                 # UDP broadcast responder (`37020`) and optional `zeroconf` mDNS announcer.
    ├── storage_service.py               # RustFS S3 buckets, path-style presigned PUT/GET URLs (`S3_PUBLIC_ENDPOINT_URL=auto` support), metadata/delete, and SHA-256 verification.
    └── worker_service.py                # Worker/GPU upserts (incl. optional hardware/runtime telemetry), liveness, sharing kill-switch, `/gpus/available`, and zero-SSRF `probe_peer_reachability` (`tailscale` / `lan` / `wan`).

worker/
├── Dockerfile.trainer                   # Non-root (UID 10001) CUDA PyTorch trainer image (`aether-trainer:latest`).
├── gpu_probe.py                         # `pynvml` probe returning VRAM/load/temp, CUDA version, `driver_version`, `compute_capability`, and cached safe `torch` runtime detection.
├── api_client.py                        # Typed httpx control-plane client for auth, worker register/heartbeat (incl. hardware/runtime metadata), claiming, batched events, and presigned S3 transfers.
├── job_executor.py                      # Per-job worker execution pipeline: archive download/verification, AST preflight, container run, and output uploads.
├── agent.py                             # CLI/managed daemon (`--api-url`, auto-detected outbound IP) managing heartbeats, polling, and kill-switch/sibling abort loops.
├── safety.py                            # Thin re-export + `scan_directory` wrapper over `shared/aether_policy.py`.
├── archive_utils.py                     # Safe zip/tar.gz extraction delegating POSIX path and zip/tar mode checks to `shared/aether_policy.py`, workspace cleanup, and SHA-256 hashing.
├── deps_prep.py                         # Type-checked Stage-1 pip dependency prep module mounted read-only at `/opt/aether/deps_prep.py` (offline wheel cache hit -> fallback download -> install).
├── deps_staging.py                      # Strict PEP 508 staging (delegating parsing to `shared/aether_policy.py`) + fail-closed POSIX ACL wheel cache (no `0o777` fallback).
├── docker_launcher.py                   # Hardened Docker container builder (`network_mode="none"` vs. `host` + interface-pinned `GLOO_SOCKET_IFNAME` / `NCCL_SOCKET_IFNAME`, GPU passthrough, cgroups).
├── runner.py                            # High-level `ContainerJobRunner` orchestrator coordinating `archive_utils`, `safety`, `deps_staging`, and `docker_launcher`.
├── pyproject.toml                       # Worker deps (`nvidia-ml-py`, `httpx`, `pydantic-settings`, `docker`) and pytest `pythonpath = [".", ".."]`.
└── .env.example                         # Documents optional `AETHER_*` environment variables for `worker/agent.py`.

examples/
├── tiny_mlp_cuda/                       # Single-GPU PyTorch CUDA training sample producing `/workspace/output/model.pt`.
└── ddp_mlp/                             # Multi-worker PyTorch `DistributedDataParallel` training sample supporting `auto`/`nccl`/`gloo` and Rank-0 outputs.

infra/
├── docker-compose.yml                   # Local Postgres 18 (:5432) and RustFS (:9000/:9001) development stack.
├── docker-compose.prod.yml              # Production stack building `backend/Dockerfile` with `context: ..` so `shared/` is included, plus Postgres 18, RustFS, and Caddy.
├── Caddyfile.example                    # Automatic TLS reverse-proxy template routing `/api/*`, `/ws/*`, `/health` to FastAPI and `s3.*` to RustFS.
├── README.md                            # Local Compose setup and Tailscale / VPS Caddy HTTPS deployment instructions.
└── .env                                 # Local container DB credentials, ports, and RustFS access keys.

.github/workflows/
└── ci.yml                               # GitHub Actions CI (`PYTHONPATH: ${{ github.workspace }}` for backend & worker) running Alembic+pytest, CPU/mocked worker tests, and desktop typecheck+vitest+build.
```

*(Outside those source trees, `desktop/electron/main.ts`, `desktop/electron/workerManager.ts`, `desktop/electron/lanDiscovery.ts`, and `desktop/electron/preload.cts` create the sandboxed Chromium window — Dracula `#1E1F29` background — and expose the `aetherWorker` and `aetherDiscovery` IPC bridges.)*

---

## 3. Exact Reading Order (Start Here -> 1 to 12)

Read these **12 files in order** to understand the backbone and trace every end-to-end flow:

- **Flow 1 (Auth, Dynamic Server URL & Live Store):** `1 -> 2 -> 3 -> 4 -> 5`
- **Flow 2 (Search Aether ID, Friendship & Pre-Flight Reachability):** `2 -> 3 -> 6 -> 7`
- **Flow 3 (NVML/Runtime Probe -> Heartbeat -> Home & Kill-Switch):** `8 -> 9 -> 10 -> 2 -> 11 -> 12`

1. [`desktop/src/App.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/App.tsx) — Restores JWT sessions, manages Electron worker IPC status, and wraps `AuthenticatedShell` in `<ClusterSyncProvider key={user.id}>`.
2. [`desktop/src/context/ClusterSyncContext.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/context/ClusterSyncContext.tsx) — Single live store centralizing jobs, peer GPUs, friends, local worker telemetry, visibility-aware polling, coalesced WebSocket updates, sharing toggle, busy guards, and deduplicated native notifications.
3. [`desktop/src/services/api.ts`](file:///home/gagan/Documents/Projects/Aether/desktop/src/services/api.ts) — Unified facade re-exporting `apiClient.ts`, `authAndPeersApi.ts`, `workersApi.ts`, `jobsApi.ts`, and `config.ts`.
4. [`backend/app/main.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/main.py) — FastAPI entry point wiring CORS, `AppServiceError` JSON formatting, background `job_sweeper.py` loops, and routers.
5. [`backend/app/services/auth_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/auth_service.py) — Email normalization, Argon2 password checks, unique `AETH-XXXX-XXXX` minting, JWT validation, and logout token revocation (mounted by `routers/auth.py`).
6. [`desktop/src/components/PeersView.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/PeersView.tsx) — Exact `AETH-XXXX-XXXX` lookup, request inbox, trusted friends roster, hardware/CUDA/PyTorch pills, `Test Reachability` RTT checks, and 1-click `Run Job`.
7. [`backend/app/services/friend_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/friend_service.py) — Self-search hiding, duplicate guards, receiver-only accept/reject, and transactional unfriend cleanup.
8. [`worker/gpu_probe.py`](file:///home/gagan/Documents/Projects/Aether/worker/gpu_probe.py) — `pynvml` hardware telemetry (`compute_capability`, `driver_version`, VRAM/load/temp) plus cached lazy PyTorch/CUDA runtime lookup.
9. [`worker/agent.py`](file:///home/gagan/Documents/Projects/Aether/worker/agent.py) — Worker daemon handling registration, heartbeats, job polling, and kill-switch/sibling abort loops.
10. [`backend/app/services/worker_service.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/worker_service.py) — Worker/GPU upsert with optional runtime telemetry, liveness checks, sharing toggle, `/gpus/available`, and zero-SSRF `probe_peer_reachability`.
11. [`desktop/src/components/HomeView.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/HomeView.tsx) — Edge-to-edge Home bento consuming `ClusterSyncContext` and rendering `LocalNodeStrip`, `ClusterTopologyCard`, `PeerGpusList`, `LocalVramMeter`, and `RecentJobsList`.
12. [`desktop/src/components/LocalNodeStrip.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/LocalNodeStrip.tsx) — Compact horizontal Home control strip with live VRAM/load/temp, sharing kill-switch, managed `Start Worker` / `Stop Worker`, and `+ New Job`.

> **Flow 4 — Security Policy & Single-GPU / DDP Execution Path:** Inspect [`shared/aether_policy.py`](file:///home/gagan/Documents/Projects/Aether/shared/aether_policy.py) first, then trace UI [`JobsView.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/JobsView.tsx) -> [`SubmitJobModal.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/SubmitJobModal.tsx) -> [`JobDetailPanel.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/JobDetailPanel.tsx) (`Download Logs (.txt)`, pre-approval [`JobCodePreviewPanel.tsx`](file:///home/gagan/Documents/Projects/Aether/desktop/src/components/JobCodePreviewPanel.tsx)) -> [`jobStream.ts`](file:///home/gagan/Documents/Projects/Aether/desktop/src/services/jobStream.ts), then backend [`job_preview.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_preview.py) -> [`job_validation.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_validation.py) -> [`job_state_machine.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_state_machine.py) -> [`job_worker_ops.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_worker_ops.py) -> [`job_hydration.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_hydration.py) -> [`job_sweeper.py`](file:///home/gagan/Documents/Projects/Aether/backend/app/services/job_sweeper.py), and worker [`deps_staging.py`](file:///home/gagan/Documents/Projects/Aether/worker/deps_staging.py) + [`deps_prep.py`](file:///home/gagan/Documents/Projects/Aether/worker/deps_prep.py) -> [`archive_utils.py`](file:///home/gagan/Documents/Projects/Aether/worker/archive_utils.py) -> [`docker_launcher.py`](file:///home/gagan/Documents/Projects/Aether/worker/docker_launcher.py) -> [`runner.py`](file:///home/gagan/Documents/Projects/Aether/worker/runner.py).

---

## 4. Safe to Ignore

| Path | What it is | Why you can ignore it day-to-day |
| --- | --- | --- |
| `backend/.venv/`, `worker/.venv/` | Python `uv` virtual environments | Auto-managed installed packages (`uv sync`); never edited directly. |
| `desktop/node_modules/` | Installed Node/Electron/React packages | Auto-managed by `npm install`. |
| `desktop/dist/`, `desktop/dist-electron/`, `desktop/release/` | Vite build, compiled Electron main process, and `electron-builder` packages | Regenerated automatically by `npm run build` / `npm run pack:dir` / `npm run dist:*`. |
| `backend/alembic/` | Database migration history (`0001`–`0007`) & runner | Only touched when adding or altering PostgreSQL columns/tables. |
| `.agents/` | Installed coding-agent skills and `verify-aether` automation scripts | Tooling/E2E harness used by AI agents, not shipped inside Aether runtime code. |
| `.impeccable/` | UI design tokens, reference screenshots, and audit/review caches | Design tooling artifacts generated during frontend visual design work. |
| `backend/uv.lock`, `worker/uv.lock`, `desktop/package-lock.json`, `skills-lock.json` | Machine-generated dependency resolution lockfiles | Ensure reproducible package installs; auto-updated by `uv` / `npm` / `npx skills`. |
