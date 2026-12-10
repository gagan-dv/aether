# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Electron + Vite + React + TypeScript inside `desktop/` (with `src/types/aether.ts` and `src/services/api.ts`).

## Users

ML researchers, students, and indie developers pooling trusted friends' workstation and desktop GPUs for model training. Each user operates in dual roles: as a **Provider** lending idle local GPU capacity, and as a **Requester** dispatching training jobs across friends' online GPUs.

## Product Purpose

Aether makes friend-to-friend GPU pooling explicit, low-friction, and safe. Users register to receive a shareable human-readable `aether_id` (e.g., `AETH-7K2P-9M4X`), share their local GPU via an instant kill-switch while monitoring real-time VRAM and utilization, inspect trusted peers' online GPUs, and track single-GPU or DDP training runs.

## Positioning

Friend-trusted peer-to-peer GPU pooling via explicit `aether_id` pairing and an immediate local kill-switch—without public compute marketplaces, credit billing, or crypto-token mechanics.

## Operating Context

Desktop utility running on local workstations alongside terminals, CUDA/GPU monitors, and PyTorch training workflows. Users open Aether to check whether friends' GPUs have enough free VRAM for a run, confirm recent job status, or flip local GPU sharing off immediately when reclaiming their own machine.

## Capabilities and Constraints

- Scoped strictly to 3 screens inside `desktop/`:
  1. **Register** (with `name`, `email`, `password`, `confirmPassword`, inline validation, loading state, and an **Aether ID Issued** confirmation state with one-click copy and "Continue to Home").
  2. **Login** (with `email`, `password`, inline validation, loading state, and clear error feedback).
  3. **Home** (authenticated desktop shell with a slim persistent sidebar: `Home` active; `Peers & GPUs`, `Jobs`, and `Settings` non-breaking coming-soon stubs; copyable `aether_id` pill; `Logout`).
- Home view supports dual Provider + Requester roles:
  - Provider Status Strip/Card with GPU Sharing Toggle (Kill-Switch) wired to `api.toggleGpuSharing()` and local GPU telemetry (GPU name, available/total VRAM, utilization %, worker status badge).
  - Available Peer GPUs panel (`worker_name`, `gpu_name`, free VRAM, utilization, availability badge) with a realistic toggleable empty state ("No peer GPUs online").
  - Recent Training Jobs panel (`job_name`, `training_mode` single/DDP, status badge, timestamp) with a clean empty state and a disabled/stubbed "New Training Job" button.
- All state and mock responses flow strictly through `src/services/api.ts` and `src/types/aether.ts`; no hardcoded mock data in presentational components.
- `npm run typecheck` and `npm run build` must pass inside `desktop/`.
- Out of scope for this phase: `Peers & GPUs`, `Jobs`, and `Settings` sub-pages, FastAPI routes (`backend/`), database implementation (`database/`), worker runtime (`worker/`), and Docker/infra (`infra/`) integration.

## Brand Commitments

- Name: **Aether**
- User-pinned UI constraints: sharp, focused, dark-mode desktop developer-tool aesthetic (craft bar: Raycast / Linear / local GPU telemetry utility); dense, calm, high-contrast typography; tabular numerals for VRAM and utilization stats; no marketing SaaS fluff; no generic gradient cards; zero layout shift when toggling states or switching views.

## Evidence on Hand

- `desktop/` holds the 3-screen Electron + React + TypeScript client; `backend/`, `database/`, `worker/`, and `infra/` directories are not created yet.
- Auth sessions, local GPU telemetry, peer GPUs, and training jobs in this build are synthetic demonstration data returned through `src/services/api.ts`.

## Product Principles

1. **Instant local reversibility**: Sharing local GPU compute is controlled by an unmistakable kill-switch and clear worker status at a glance.
2. **Telemetry precision without layout shift**: Numerical GPU metrics use tabular figures and fixed structural geometry so state toggles never jump the UI.
3. **Friend-scoped identity over marketplace noise**: Identity centers on `aether_id` sharing with trusted friends rather than pricing, quotas, or hype.
4. **Clean service boundaries**: Presentational components stay decoupled behind `src/types/aether.ts` and `src/services/api.ts` for seamless backend/IPC replacement.
