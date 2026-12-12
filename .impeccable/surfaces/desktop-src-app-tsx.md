---
version: 1
slug: "desktop-src-app-tsx"
primary_target: "desktop/src/App.tsx"
related_targets: ["desktop/index.html","desktop/src/components/PeersView.tsx","desktop/src/components/JobsView.tsx"]
---

# Surface Brief — Aether Desktop (`desktop/`)

- **Scope & Mode:** `Operate` — Electron + Vite + React + TypeScript desktop UI (`Login`, `Register` + `Aether ID Issued`, and authenticated `.app-shell` hosting persistent `Sidebar` navigation across `Home`, `Peers & GPUs`, and `Jobs`), backed 100% by live FastAPI, PostgreSQL, NVML worker telemetry, RustFS artifact storage, and WebSocket log streaming (`backend/`, `worker/`, `infra/`).
- **Audience & Job:** ML researchers, students, and indie developers pooling trusted friends' workstation GPUs: monitoring local NVML VRAM/utilization/temperature telemetry and flipping the GPU sharing kill-switch as a Provider; discovering peers via exact `aether_id` and reviewing accepted cluster topology on `Peers & GPUs` / `Home`; submitting, approving, monitoring, and downloading training jobs/checkpoints on `Jobs`.
- **Primary Tasks & States:** Register (`POST /api/v1/auth/register`) and copy generated `aether_id`, sign in (`POST /api/v1/auth/login`), monitor live NVML GPU utilization/VRAM gauge + 5s rolling sparkline + 24-segment VRAM bar and arm/pause local GPU sharing (`PATCH /api/v1/workers/{worker_id}/sharing`), inspect real accepted-friend cluster topology and online peer GPUs (`GET /api/v1/gpus/available`, `GET /api/v1/friends`), launch single-GPU jobs (`SubmitJobModal`), approve/reject incoming jobs (`Needs Approval`), watch proportional phase timings (`Download/Setup/Train/Upload`) and zero-glow WebSocket terminal logs, and download verified artifacts.
- **Constraints:** Do NOT modify `backend/`, `worker/`, or `desktop/src/services/api.ts` API contracts; preserve all button labels, ARIA roles/names, and interactive flows required by `verify-aether`; maintain >=4.5:1 WCAG contrast on obsidian plates, zero layout shift, <=200ms `transform`/`opacity` motion with full `prefers-reduced-motion` support, and fit the `Home` 2x2 bento matrix cleanly inside `1280x800`. `Settings` remains a `Soon` stub.
- **Chosen Direction & Memorable Moment:** Obsidian Precision Bento Workbench (Dark Bento UI Kit reference `media_1797062996386_ff214150.jpg`) — `#06070A` canvas, `#0C0E14 -> #090B10` layered bento plates with `1px` specular top hairlines, subtle `+` grid crosshairs, and unified semantic top-corner radial washes.
- **Unresolved / Deferred:** `Settings` navigation stub remains deferred to a future milestone.

## Direction contract

THESIS: An obsidian GPU compute workbench where dark layered bento telemetry tiles, precision grid crosshairs, and strictly semantic corner luminescence make local NVML load, trusted peer topology, and training execution scannable at a glance without marketing fluff or multi-hue chaos.

OWN-WORLD: Deep obsidian ground (`#06070A`), layered bento plates (`linear-gradient(180deg, #0C0E14 0%, #090B10 100%)`), recessed wells (`#07090D`, terminal well `#050608`), `1px` specular top-edge hairlines (`rgba(255,255,255,0.09)`) with crisp hairline borders (`rgba(255,255,255,0.075)`), subtle `+` bento grid crosshairs, cool ice-cyan (`#58C7F3`) for primary CTAs, active sidebar rail pill, focus luminance, and running CUDA execution, emerald (`#38B27B`) for armed GPU sharing, online readiness, and verified uploads, amber (`#E5A033`) strictly for pending approvals/warnings, and muted crimson (`#EF6461` / `#F6908D`) for errors and destructive kill-switch/unfriend actions; self-hosted Inter UI paired strictly with tabular JetBrains Mono for metrics, IDs, timings, and terminal output.

STORY: An operator launches Aether at `1280x800`, registers or signs in on a matching obsidian specular plate, scans the `Home` 2x2 bento matrix to read live NVML GPU utilization/VRAM ring gauge + rolling 5s sparkline alongside their real accepted-friend cluster topology, spotlights online peer GPUs to launch a run, or switches smoothly via the sliding sidebar pill to `Peers & GPUs` and the `Jobs` execution console.

FIRST VIEWPORT: `236px` left rail with animated active cyan pill (`Home`, `Peers & GPUs`, `Jobs` active; `Settings` `Soon`; user badge, copyable `aether_id` pill, `Logout`) beside a `1280x800` asymmetric 2x2 `Home` bento grid: top row `1.38fr 1fr` (`ProviderInterlockCard` hero ring gauge + sparkline + 24-segment VRAM + kill-switch | `ClusterTopologyCard` local hub + SVG links to real friend nodes); bottom row `1.15fr 1fr` (`PeerGpusPanel` illuminated spotlight rows + `Submit Job` | `RecentJobsPanel` top-lit card + Pending/Running/Done pills + clickable job rows).

FORM: Obsidian Precision Bento Workbench, pinned directly from the prompt and Dark Bento UI Kit reference (`media_1797062996386_ff214150.jpg`), seed: none (pinned) — "Deep obsidian canvas (`#06070A`) with layered bento cards (`#0C0E14` -> `#090B10` subtle vertical gradient), crisp `1px` specular top-edge hairlines (`rgba(255,255,255,0.09)`), recessed inner wells, and subtle technical `+` corner crosshairs".

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
