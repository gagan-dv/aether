# Product

<!-- impeccable:product-schema 1 -->

## Platform

desktop (Electron)

## Stack

- **Desktop (`desktop/`):** Electron 35 + React 19 + TypeScript + Vite 6 + Vitest 5 + `electron-builder` 26, styled in an edge-to-edge **Dracula** bento system across modular feature CSS files (`>= 12px` minimum font floor, `tabular-nums` telemetry).
- **Control Plane (`backend/`):** FastAPI + SQLAlchemy 2 (async) + `asyncpg` + PostgreSQL 18 + Alembic (`0001`–`0007`) + RustFS S3 (`boto3` SigV4 presigned URLs).
- **Shared Policy (`shared/`):** Pure-stdlib `shared/aether_policy.py` unifying AST safety checks, strict PEP 508 requirements validation, and archive POSIX path / symlink guards.
- **Worker (`worker/`):** Python NVML probe (`pynvml`) + hardened Docker CUDA sandbox (`aether-trainer:latest`, UID `10001`, fail-closed Stage-1 wheel caching via `deps_prep.py`, `network_mode="none"` for single-GPU and interface-pinned `host` mode for DDP).

## Users

ML researchers, students, and indie developers pooling trusted friends' workstation and desktop GPUs for model training. Each user operates in dual roles: as a **Provider** lending idle local GPU capacity with explicit approval and an instant kill-switch, and as a **Requester** dispatching single-GPU or multi-node DDP training jobs across friends' online GPUs.

## Product Purpose

Aether makes friend-to-friend GPU pooling explicit, low-friction, and safe. Users register to receive a shareable human-readable `aether_id` (e.g., `AETH-7K2P-9M4X`), share their local GPU via an instant kill-switch while monitoring real-time VRAM, load, temperature, CUDA/driver/PyTorch runtime versions, inspect trusted peers' online GPUs and DDP reachability latency, review uploaded code before approving execution, and track or export single-GPU and DDP training runs.

## Positioning

Friend-trusted peer-to-peer GPU pooling via explicit `aether_id` pairing, pre-approval source inspection, and an immediate local kill-switch—without public compute marketplaces, credit billing, or crypto-token mechanics.

## Operating Context

Full-screen desktop utility running on local workstations alongside terminals, CUDA/GPU monitors, and PyTorch training workflows. Users open Aether to check whether friends' GPUs are `Ready` or `Busy`, verify LAN vs. Tailscale Mesh RTT before launching DDP, approve or reject incoming training bundles, monitor live rank logs, export `.txt` logs or `.pt` checkpoints, or flip local GPU sharing off immediately when reclaiming their own machine.

## Current Capabilities

1. **Authentication & Discovery (`LoginView`, `RegisterView`):**
   - Email/password registration and login backed by Argon2 + revocable HS256 JWTs, sleek text-free animated GPU schematic backdrop, and silent background LAN control-plane auto-discovery (`aetherDiscovery.scan`).
   - Post-signup `Aether ID Issued` confirmation card with copyable `AETH-XXXX-XXXX` ID.
2. **Edge-to-Edge Dracula Shell (`TopNavBar`, `ClusterSyncContext`):**
   - Centered floating top pill navigation (`Home`, `Peers & GPUs`, `Jobs`, `Settings`) with Dracula count pills for incoming friend requests and pending job approvals.
   - Unified `ClusterSyncContext` owning visibility-aware `5s` cluster polling, coalesced WebSocket lifecycle sync (`JOB_LIFECYCLE_EVENT_TYPES`), single `/workers/me` telemetry fetch, and deduplicated native `Notification` alerts (seeded on load to prevent replay spam).
3. **Home Workspace (`HomeView`, `LocalNodeStrip`, `ClusterTopologyCard`, `PeerGpusPanel`, `RecentJobsPanel`):**
   - Compact horizontal `Local Node` strip with VRAM/load/temp readouts, sharing toggle kill-switch, managed `Start Worker` / `Stop Worker`, and `+ New Job`.
   - Animated `Peer Network` orbital mesh above ready peer GPU rows with 1-click `Run Job` dispatch; `LocalVramMeter` and monochrome-summarized recent jobs feed on the right.
4. **Peers & GPUs (`PeersView`):**
   - Exact `AETH-XXXX-XXXX` search, incoming/outgoing friend request workflows, 2-step inline unfriend, unified `Ready` / `Busy` / `Offline` status badges, rich GPU/CUDA/driver/PyTorch runtime pills (`tabular-nums`), pre-flight `Test Reachability` TCP RTT checks (`LAN` / `Tailscale Mesh` / `Direct WAN`), and 1-click `Run Job`.
5. **Jobs Workbench (`JobsView`, `JobDetailPanel`, `JobCodePreviewPanel`, `SubmitJobModal`):**
   - `Needs Approval` provider inbox, pre-approval archive & AST inspection backed by `shared/aether_policy.py`, Single GPU & Distributed (DDP) submission with peer pre-selection, `Ranks` strip with per-rank log filtering, stale WS reconnect indicator, 1-click `Download Logs (.txt)`, and verified `.pt` artifact downloads.
6. **Settings & Packaging (`SettingsView`, `desktop/package.json`):**
   - `ServerUrlControl` (`Test` latency / `Save` / `Reset` / LAN discovery), inline display-name editing, local worker GPU/CUDA/driver/PyTorch telemetry pills, managed worker Start/Stop controls, collapsible `Headless CLI` drawer, and `electron-builder` packaging scripts (`dist:linux`, `dist:win`, `dist:mac`, `pack:dir`).

## Brand Commitments

- Name: **Aether**
- Official **Dracula** palette (`#1E1F29` canvas, `#282A36` surfaces, `#343746`/`#44475A` borders, `#F8F8F2` text, `#6272A4` muted labels, `#BD93F9` purple primary, `#50FA7B` green ready/online, `#8BE9FD` cyan mesh accents, `#FFB86C` orange pending/warning, `#FF5555` red stop/error).
- Strict `12px` minimum font floor, `tabular-nums` on telemetry and counts, GPU-composited crisp press/transition physics with `@media (prefers-reduced-motion: reduce)` support, and zero SaaS marketing fluff.

## Product Principles

1. **Instant local reversibility**: Sharing local GPU compute is controlled by an unmistakable kill-switch and clear worker status at a glance.
2. **Defense in depth before and during execution**: Unified static AST/PEP 508/archive policy (`shared/aether_policy.py`) plus provider code inspection before launch, backed by hardened non-root Docker containers and fail-closed Stage-1 wheel caching during execution.
3. **Single live sync locality**: `ClusterSyncContext` owns polling, WebSocket coalescing, optimistic sharing toggles, and notification deduplication so views stay thin and synchronized.
4. **Friend-scoped identity over marketplace noise**: Identity centers on `aether_id` sharing with trusted friends rather than pricing, quotas, or hype.
