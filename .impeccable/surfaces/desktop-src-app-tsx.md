---
version: 1
slug: "desktop-src-app-tsx"
primary_target: "desktop/src/App.tsx"
related_targets: ["desktop/index.html", "desktop/src/components/PeersView.tsx"]
---

# Surface Brief — Aether Desktop (`desktop/`)

- **Scope & Mode:** `Operate` — Electron + Vite + React + TypeScript desktop UI (`Register` + `Aether ID Issued`, `Login`, and authenticated `.app-shell` hosting persistent `Sidebar` navigation across `Home` and `Peers & GPUs`), backed by live FastAPI + PostgreSQL (`backend/` + `infra/`) for auth and bidirectional friend-trust workflows.
- **Audience & Job:** ML researchers, students, and indie developers pooling trusted friends' desktop/workstation GPUs; authorizing trusted friends via exact `aether_id` lookup and request management on `Peers & GPUs`, toggling local GPU sharing as a Provider on `Home`, and inspecting peer GPUs and training jobs as a Requester.
- **Primary Tasks & States:** Register and copy issued `aether_id` (`AETH-XXXX-XXXX`) via live `POST /api/v1/auth/register`, log in via `POST /api/v1/auth/login` with inline validation/error feedback, switch between `Home` and `Peers & GPUs` in the persistent `Sidebar`, look up peers by exact `aether_id` and manage bidirectional friendships via `/api/v1/friends` (`Send Request`, `Accept Incoming`, `Accept`/`Reject`, `Cancel`, inline 2-step `Unfriend` -> `Confirm`/`Cancel`, collapsible `Outgoing Pending`, error retry panel), and (mocked in `HomeView` until Phase 2) flip the local GPU Sharing Kill-Switch via `api.toggleGpuSharing()`, inspect local VRAM/utilization telemetry, inspect peer GPUs (toggleable empty state), and inspect recent training jobs (`New Training Job` stub).
- **Constraints:** All requests flow strictly through `desktop/src/services/api.ts` and `desktop/src/types/aether.ts` (live Bearer JWT `/api/v1/auth/*` and `/api/v1/friends/*` against `backend/` + PostgreSQL in `infra/`; `HomeView` telemetry/jobs remain mocked until Phase 2); zero layout shift when toggling states, confirming unfriends, or switching views; `Jobs` and `Settings` remain `Soon` stubs; `worker/` runtime and live job execution remain deferred to Phase 2+.
- **Chosen Direction & Memorable Moment:** Beamline Dispatch Ledger (`.impeccable/mocks/decision/model-pick.html`) — featuring the 24-segment VRAM Hardware Interlock Strip (`SHARING ENABLED` in phosphor sage, muted-red `Disable GPU Sharing` kill-switch) and zero-jump fixed-action peer-trust ledger.
- **Unresolved / Deferred:** Phase 2+ worker runtime (`worker/`), live local GPU telemetry & kill-switch persistence, `HomeView` live peer GPUs and training jobs wiring, and `Jobs` + `Settings` sub-pages.

## Direction contract

THESIS: An accelerator dispatch console where trusted GPU capacity, instant hardware sharing state, and job readiness read like a beamline interlock board rather than a SaaS dashboard.

OWN-WORLD: Deep slate-charcoal ground (`#0C0E11`), cool ash plates (`#111419`), 1px structural hairlines (`#222730`), bone-chalk ink (`#ECEFF4`), safety amber (`#E5A033`) for primary actions, focus states, and active VRAM load, phosphor sage (`#38B27B`) for `SHARING ENABLED`, ready/available/accepted states, and free VRAM headroom, and crisp crimson / crimson ink (`#EF6461` / `#F6908D`) for errors, failed jobs, and muted-red destructive controls (`Disable GPU Sharing`, `Unfriend`, `Reject`); Inter UI sans paired with tabular JetBrains Mono strictly for IDs, VRAM MB/GB, utilization, and timestamps.

STORY: A user authenticates via live FastAPI + PostgreSQL or receives their shareable `aether_id`, navigates between `Home` and `Peers & GPUs` in the persistent sidebar, authorizes trusted friends via exact `aether_id` lookup and bidirectional request controls, and on `Home` verifies local GPU headroom, toggles sharing on or off in one click without modals, and scans friends' GPUs and recent single/DDP jobs.

FIRST VIEWPORT: Slim 236px persistent left rail (`Home` and `Peers & GPUs` active, `Jobs` and `Settings` marked `Soon`, user name, copyable `aether_id` pill, `Logout`) beside a fluid main workspace (`Home` anchored by the Hardware Interlock Strip + `1.04fr 1fr` Available Peer GPUs / Recent Training Jobs panels; `Peers & GPUs` anchored by the exact `aether_id` lookup card + `1.18fr 1fr` Trusted Friends / Incoming & Outgoing Requests panels; `1280x800` baseline, responsive down to `960px`).

FORM: Beamline Dispatch Ledger (candidate 1 of 7, selected via Impeccable Pick from `.impeccable/mocks/decision/model-pick.html`; `seed:f5d7d8f00a0e1409`).

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
