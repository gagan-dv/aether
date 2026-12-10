---
version: 1
slug: "desktop-src-app-tsx"
primary_target: "desktop/src/App.tsx"
related_targets: ["desktop/index.html"]
---

# Surface Brief — Aether Desktop (`desktop/`)

- **Scope & Mode:** `Operate` — 3-screen Electron + Vite + React + TypeScript desktop UI (`Register` + `Aether ID Issued`, `Login`, and authenticated `Home` shell).
- **Audience & Job:** ML researchers, students, and indie developers pooling trusted friends' desktop/workstation GPUs; toggling local GPU sharing as a Provider and inspecting peer GPUs and training jobs as a Requester.
- **Primary Tasks & States:** Register and copy issued `aether_id` (`AETH-7K2P-9M4X`), log in with inline validation/error feedback, flip the instant local GPU Sharing Kill-Switch via `api.toggleGpuSharing()`, inspect local VRAM/utilization telemetry, inspect trusted peer GPUs (including panel-header toggleable empty state), and inspect recent training jobs (clean empty state + stubbed "New Training Job").
- **Constraints:** All state flows strictly through `desktop/src/services/api.ts` and `desktop/src/types/aether.ts`; zero layout shift when toggling states or switching views; no sub-pages (`Peers & GPUs`, `Jobs`, `Settings`), `backend/`, `worker/`, `infra/`, or Docker yet.
- **Chosen Direction & Memorable Moment:** Beamline Dispatch Ledger (`.impeccable/mocks/decision/model-pick.html`) — featuring the 24-segment VRAM Hardware Interlock Strip and single-click kill-switch.
- **Unresolved / Deferred:** Sub-pages (`Peers & GPUs`, `Jobs`, `Settings`), backend FastAPI endpoints, database persistence, and live Docker worker runtime.

## Direction contract

THESIS: An accelerator dispatch console where trusted GPU capacity, instant hardware sharing state, and job readiness read like a beamline interlock board rather than a SaaS dashboard.

OWN-WORLD: Deep slate-charcoal ground (`#0C0E11`), cool ash plates (`#111419`), 1px structural hairlines (`#222730`), bone-chalk ink (`#ECEFF4`), safety amber (`#E5A033`) for active sharing interlocks and primary actions, phosphor sage (`#38B27B`) for ready nodes and free VRAM headroom, and crisp crimson (`#EF6461`) for errors and halted states; Inter UI sans paired with tabular JetBrains Mono strictly for IDs, VRAM MB/GB, utilization, and timestamps.

STORY: A user authenticates or receives their shareable `aether_id`, immediately verifies local GPU headroom, toggles sharing on or off in one click without modals, and scans friends' GPUs and recent single/DDP jobs.

FIRST VIEWPORT: Slim 236px left rail (`Home` active, stubbed nav items marked `Soon`, user name, copyable `aether_id` pill, `Logout`) beside a main column anchored at the top by the Hardware Interlock Strip (GPU name, kill-switch button, 24-segment VRAM bar, tabular telemetry grid), followed by side-by-side Available Peer GPUs and Recent Training Jobs panels (`1280x800` baseline, responsive down to `960px`).

FORM: Beamline Dispatch Ledger (candidate 1 of 7, selected via Impeccable Pick from `.impeccable/mocks/decision/model-pick.html`; `seed:f5d7d8f00a0e1409`).

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
