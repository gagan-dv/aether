---
name: "Aether Desktop"
description: "Beamline Dispatch Ledger — dark slate-charcoal peer-to-peer GPU pooling console with safety amber CTAs, phosphor sage readiness, and muted-red interlock controls."
colors:
  safety-amber: "#e5a033"
  amber-hover: "#eeb14c"
  phosphor-sage: "#38b27b"
  crisp-crimson: "#ef6461"
  crimson-ink: "#f6908d"
  slate-canvas: "#0c0e11"
  recessed-well: "#0e1116"
  ash-plate: "#111419"
  hover-slate: "#181d25"
  active-plate: "#1a2029"
  segment-idle: "#1e242e"
  hairline-subtle: "#1b2028"
  hairline-default: "#222730"
  hairline-strong: "#303744"
  bone-chalk: "#eceff4"
  ash-secondary: "#9aa4b5"
  slate-muted: "#7c8596"
typography:
  headline:
    fontFamily: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
    fontSize: "20px"
    fontWeight: 600
    lineHeight: 1.45
    letterSpacing: "-0.02em"
  title:
    fontFamily: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.45
    letterSpacing: "-0.015em"
  body:
    fontFamily: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.45
    letterSpacing: "0em"
  label:
    fontFamily: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
    fontSize: "12px"
    fontWeight: 500
    lineHeight: 1.45
    letterSpacing: "0em"
  mono-id:
    fontFamily: "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace"
    fontSize: "18px"
    fontWeight: 600
    lineHeight: 1.45
    letterSpacing: "0.04em"
    fontFeature: "tnum"
  mono-data:
    fontFamily: "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace"
    fontSize: "11.5px"
    fontWeight: 500
    lineHeight: 1.45
    letterSpacing: "0em"
    fontFeature: "tnum"
rounded:
  sm: "4px"
  md: "6px"
  lg: "8px"
spacing:
  2xs: "3px"
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "20px"
  2xl: "24px"
components:
  button-primary:
    backgroundColor: "{colors.safety-amber}"
    textColor: "{colors.slate-canvas}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 16px"
    height: "36px"
  button-primary-hover:
    backgroundColor: "{colors.amber-hover}"
  button-secondary:
    backgroundColor: "{colors.recessed-well}"
    textColor: "{colors.bone-chalk}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "34px"
  button-secondary-hover:
    backgroundColor: "{colors.hover-slate}"
  button-sage:
    backgroundColor: "rgba(56, 178, 123, 0.13)"
    textColor: "{colors.phosphor-sage}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 12px"
    height: "34px"
  button-sage-sm:
    backgroundColor: "rgba(56, 178, 123, 0.13)"
    textColor: "{colors.phosphor-sage}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 10px"
    height: "28px"
  button-danger-ghost:
    backgroundColor: "{colors.recessed-well}"
    textColor: "{colors.crisp-crimson}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 10px"
    height: "28px"
  button-danger-solid:
    backgroundColor: "rgba(239, 100, 97, 0.13)"
    textColor: "{colors.crimson-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 10px"
    height: "28px"
  button-ghost-sm:
    backgroundColor: "{colors.recessed-well}"
    textColor: "{colors.ash-secondary}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 10px"
    height: "28px"
  kill-switch-enabled:
    backgroundColor: "rgba(239, 100, 97, 0.13)"
    textColor: "{colors.crimson-ink}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 14px"
    height: "36px"
    width: "196px"
  kill-switch-paused:
    backgroundColor: "{colors.recessed-well}"
    textColor: "{colors.bone-chalk}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 14px"
    height: "36px"
    width: "196px"
  copy-button:
    backgroundColor: "{colors.ash-plate}"
    textColor: "{colors.bone-chalk}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    padding: "0 10px"
    height: "32px"
  input-field:
    backgroundColor: "{colors.recessed-well}"
    textColor: "{colors.bone-chalk}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 11px"
    height: "36px"
  input-field-focus:
    backgroundColor: "{colors.slate-canvas}"
  nav-item-active:
    backgroundColor: "{colors.active-plate}"
    textColor: "{colors.bone-chalk}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "36px"
  nav-item-stub:
    textColor: "{colors.slate-muted}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "36px"
  auth-plate:
    backgroundColor: "{colors.ash-plate}"
    textColor: "{colors.bone-chalk}"
    rounded: "{rounded.lg}"
    padding: "24px 26px"
    width: "420px"
  interlock-card:
    backgroundColor: "{colors.ash-plate}"
    textColor: "{colors.bone-chalk}"
    rounded: "{rounded.lg}"
    padding: "18px 22px"
  panel-card:
    backgroundColor: "{colors.ash-plate}"
    textColor: "{colors.bone-chalk}"
    rounded: "{rounded.lg}"
    padding: "16px 20px"
---

# Design System: Aether Desktop

## Overview

**Creative North Star: "Beamline Dispatch Ledger"**

Aether Desktop is an accelerator dispatch console in `desktop/` where trusted peer GPU capacity, instant hardware sharing state, friend-mesh authorization, and single/DDP job readiness read like a beamline interlock board rather than a SaaS dashboard. Over a deep slate-charcoal ground (`#0c0e11`), cool ash plates (`#111419`) and recessed wells (`#0e1116`) step cleanly apart along crisp `1px` slate hairlines (`#222730` / `#1b2028` / `#303744`). Inside `.app-shell`, a persistent `236px` `Sidebar` switches between `Home`—anchoring the eye on the full-width `ProviderInterlockCard` and its `24`-segment VRAM bar above side-by-side peer and job ledger tables—and `Peers & GPUs`, pairing an exact `aether_id` lookup plate with live bidirectional friend-trust panels backed by FastAPI and PostgreSQL.

Chromatic color is strictly operational: safety amber (`#e5a033`) drives primary auth and peer-lookup CTAs, keyboard focus outlines, live shared VRAM segments, `Copy` pill accents, and `In Use` / `Stopped` / `Request Pending` badges; phosphor sage (`#38b27b`) signals `SHARING ENABLED` interlock state, `Online · Ready` worker status, free VRAM headroom, `Available` peer nodes, `Running` jobs, `Already Friends` pills, `Accept` actions, and `Copied` feedback; crisp crimson (`#ef6461`) and crimson ink (`#f6908d`) flag validation or sync errors, `Failed` runs, destructive `Disable GPU Sharing` interlock disengagement, and `Unfriend` / `Reject` / `Confirm` controls. Every metric cell, button width, action slot, and validation slot locks to fixed geometry inside the zoom-locked `1280×800` Electron window (`desktop/electron/main.ts`) so toggling the kill-switch, arming inline unfriend confirmations, or switching empty states never shifts surrounding UI.

**Key Characteristics:**
- Dark slate-charcoal canvas (`#0c0e11`) paired with cool ash plates (`#111419`), recessed control wells (`#0e1116`), and a 3-step `1px` border ladder (`#1b2028`, `#222730`, `#303744`) defined in `desktop/src/styles/tokens.css`.
- Tri-signal operational palette reserving safety amber (`#e5a033`) for primary CTAs and active/pending states, phosphor sage (`#38b27b`) for active sharing readiness, free VRAM, and approvals, and crisp crimson (`#ef6461`) / crimson ink (`#f6908d`) for errors, failed jobs, and destructive controls (`Disable GPU Sharing`, `Unfriend`, `Reject`).
- Self-hosted `Inter` (`400 700`) and `JetBrains Mono` (`400 600` with `tabular-nums`) WOFF2 fonts bundled in `desktop/src/assets/fonts/` and declared in `desktop/src/styles/fonts.css`.
- Signature `24`-segment `10px` VRAM allocation strip (`ProviderInterlockCard`) paired with a single-click `196px` muted-red kill-switch and `4`-column telemetry readout on `Home`, alongside exact `aether_id` lookup and modal-free 2-step trust controls on `Peers & GPUs`.
- Fixed-geometry control footprints, reserved validation/alert slots, `140ms`/`160ms` `cubic-bezier(0.23, 1, 0.32, 1)` press/entry transitions, `@media (hover: hover) and (pointer: fine)` hover gating, and static loading skeletons.

## Colors

Aether builds structural separation from cool dark slate neutrals (`#0c0e11` to `#eceff4`) and limits saturated hues to three functional signals: safety amber, phosphor sage, and crisp crimson (with crimson ink for dark-tinted destructive fills).

### Primary
- **Safety Amber** (`#e5a033`, `--signal-amber`) & **Amber Hover** (`#eeb14c`, `--signal-amber-hover`): Primary action and active-load signal. Powers `.btn-primary` fill (including `.lookup-submit-btn` and `.lookup-action-btn` `Send Request`, with `#0c0e11` `--text-inverse` text), `.vram-segment.is-used-live`, `.copy-pill-btn` label, `In Use` peer, `Stopped` job, and `Request Pending` `.lookup-status-pill` `.status-badge.is-amber` indicators, `:focus-visible` (`2px` outline), `.field-input:focus` border, text caret, `::selection` highlight, `BrandMark` center dot (`#E5A033`), and the subtle `rgba(229, 160, 51, 0.045)` top radial wash on `.auth-stage`. Paired with `--signal-amber-dim` (`rgba(229, 160, 51, 0.14)`) and `--signal-amber-border` (`rgba(229, 160, 51, 0.38)`).

### Secondary
- **Phosphor Sage** (`#38b27b`, `--signal-sage`): Healthy readiness, sharing-active, and approval signal. Powers `.sharing-tally.is-enabled` (`SHARING ENABLED`, matching `.worker-badge.is-ready` `Online · Ready` / `Active · Running Job`), unused `.vram-segment.is-free` segments, active workspace `.meta-dot` (active sharing on `Home` or trusted friends present on `Peers & GPUs`), `Available` peer, `Running` job, and `Already Friends` `.lookup-status-pill` `.status-badge.is-sage` tags, `Node Ready` `.issued-status-pill`, `.btn-sage` (`Accept Incoming`) and `.btn-sage-sm` (`Accept`) controls, `.is-copied` copy confirmation states, and `.kill-switch-btn.is-paused:hover` border feedback. Paired with `--signal-sage-dim` (`rgba(56, 178, 123, 0.13)`, intensifying to `rgba(56, 178, 123, 0.22)` on `.btn-sage:hover` / `.btn-sage-sm:hover`) and `--signal-sage-border` (`rgba(56, 178, 123, 0.36)`).

### Tertiary
- **Crisp Crimson** (`#ef6461`, `--signal-crimson`) & **Crimson Ink** (`#f6908d`, `--signal-crimson-ink`): Error, failure, and muted-red destructive action signal. `--signal-crimson` powers `.field-input.has-error` borders, `.field-error-slot` validation copy, `.form-alert` authentication and peer-action banners, `.meta-dot.is-error` initial sync-failure indicators, `Failed` job `.status-badge.is-crimson` tags, `.btn-danger-ghost` (`Unfriend`, `Reject`) text, and hover/active borders on `.kill-switch-btn.is-enabled` and `.btn-danger-solid`. `--signal-crimson-ink` (`#f6908d`) provides lighter, high-legibility foreground ink over dark-tinted destructive fills on `.kill-switch-btn.is-enabled` (`Disable GPU Sharing`, `--signal-crimson-dim` fill and `--signal-crimson-border` border, shifting to `rgba(239, 100, 97, 0.22)` fill and `--signal-crimson` border on fine-pointer hover) and `.btn-danger-solid` (`Confirm`, `--signal-crimson-dim` fill and `1px solid --signal-crimson` border, shifting to `rgba(239, 100, 97, 0.24)` on hover). Paired with `--signal-crimson-dim` (`rgba(239, 100, 97, 0.13)`) and `--signal-crimson-border` (`rgba(239, 100, 97, 0.36)`).

### Neutral
- **Slate Canvas** (`#0c0e11`, `--bg-canvas` / `--text-inverse`): Root Electron window (`backgroundColor: '#0C0E11'` in `desktop/electron/main.ts`), app shell background, `.field-input:focus` fill, scrollbar track, and inverse button text on amber CTAs.
- **Recessed Well** (`#0e1116`, `--bg-recessed`): Sunken control and container surface for `.field-input`, `.node-env-tag`, `.btn-secondary`, `.btn-danger-ghost`, `.btn-ghost-sm`, `.issued-id-box`, `.issued-note`, `.lookup-result`, `.nav-soon-pill`, `.sidebar-id-pill`, `.sharing-tally.is-paused`, `.kill-switch-btn.is-paused`, `.panel-count`, `.panel-toggle-btn`, `.status-badge.is-neutral` (including `.telemetry-placeholder-badge`), `.mode-tag`, `.empty-icon-frame`, `.skeleton-block`, and `BrandMark` tile fill (`#0E1116`).
- **Ash Plate** (`#111419`, `--bg-plate`): Primary surface plate for `.auth-plate`, `236px` `.sidebar`, `.workspace-meta`, `.interlock-card`, `.lookup-card`, `.panel-card`, `.outgoing-card`, `.copy-btn-fixed`, and `.copy-pill-btn`.
- **Hover Slate** (`#181d25`, `--bg-hover`), **Active Plate** (`#1a2029`, `--bg-active`), & **Idle Segment** (`#1e242e`, `--bg-segment-idle`): Fine-pointer hover fills (including inactive enabled `.nav-btn`, `.btn-ghost-sm:hover`, and `.outgoing-toggle-header:hover`), active `.nav-btn.is-active` background, and base `.vram-segment` slot fill.
- **Hairline Borders** (`#1b2028` `--border-subtle`, `#222730` `--border-default`, `#303744` `--border-strong`): Three-tier `1px` border ladder separating header/footer/list rows (`.peer-list-row`, `.request-row`), panels/plates/cards/inputs (`.lookup-card`, `.outgoing-body`), and hovered or emphasized controls (`.lookup-result`, `.issued-id-box`, `.kill-switch-btn.is-paused`; `BrandMark.tsx` uses `#2F3643` for its `1.5px` plate stroke).
- **Bone-Chalk Ink** (`#eceff4`, `--text-primary`): High-contrast primary ink for headings, metrics, device names, active nav labels, primary list/table cells, `.lookup-peer-name`, and `BrandMark` `A` chevron (`#ECEFF4`).
- **Ash Secondary** (`#9aa4b5`, `--text-secondary`): Secondary ink for subtitles, field labels, metric labels, idle nav items, `Paused · Local Only` worker status, `Completed` job badge, `.mode-tag`, `.peer-id-code`, `.telemetry-placeholder-badge`, `.lookup-peer-sub`, `.btn-ghost-sm`, `.outgoing-chevron`, `.outgoing-empty`, and `.empty-desc`.
- **Slate Muted** (`#7c8596`, `--text-muted` / `--text-disabled`): Muted and disabled ink for `.node-env-tag`, input placeholders, `.nav-soon-pill`, `.sidebar-user-node`, paused `.meta-dot.is-paused`, paused-sharing local VRAM segments (`.vram-segment.is-used-local`), `.lookup-format-hint`, `.request-row-sub`, `.metric-sub`, `.data-table th`, `.cell-secondary`, and `.empty-icon-frame`.

### Named Rules
**The Tri-Signal Interlock Rule.** Safety amber (`#e5a033`) belongs strictly to primary CTAs, focus/caret indicators, live shared VRAM segments, `Copy` pill accents, and `In Use` / `Stopped` / `Request Pending` tags; phosphor sage (`#38b27b`) signals `SHARING ENABLED` / `Online · Ready` readiness, free VRAM headroom, `Available` / `Running` / `Already Friends` states, `Accept` controls, and copy confirmation; crisp crimson (`#ef6461`) and crimson ink (`#f6908d`) signal validation/sync errors, `Failed` jobs, and destructive actions (`Disable GPU Sharing`, `Unfriend`, `Reject`, `Confirm`)—never introduce decorative multi-hue gradients or SaaS marketing tints onto workspace plates.

**The Contrast Floor Rule.** All readable foreground text meets or exceeds WCAG AA on `#111419` ash plates and `#0c0e11` canvas (`#7c8596` muted `4.97:1` on plates / `5.20:1` on canvas, `#9aa4b5` secondary `7.34:1`, `#eceff4` primary `16.01:1`, `#0c0e11` inverse on `#e5a033` `8.66:1`, and `#f6908d` crimson ink `6.99:1` on `--signal-crimson-dim` / `6.06:1` on `rgba(239, 100, 97, 0.22)` hover over `#111419`).

## Typography

**Headline / UI Font:** `Inter` (self-hosted WOFF2 `400 700` `latin` + `latin-ext` in `desktop/src/assets/fonts/`, fallback `-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif`)
**Body Font:** `Inter` (self-hosted WOFF2 `400 700`, fallback `-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif`)
**Label / Mono Font:** `JetBrains Mono` (self-hosted WOFF2 `400 600` `latin` + `latin-ext` in `desktop/src/assets/fonts/`, fallback `ui-monospace, SFMono-Regular, Menlo, monospace`)

**Character:** Compact, technical desktop density pairing crisp geometric `Inter` headings (`20px` page/auth headers, `-0.02em` tracking) with tabular `JetBrains Mono` (`tabular-nums`) for `aether_id` credentials, lookup inputs/hints, VRAM MB/GB pairs, GPU utilization/thermals, RTT latencies, worker slugs, mode tags, and relative/display timestamps.

### Hierarchy
- **Headline** (`Inter` 600, `20px`, `line-height: 1.45`, `letter-spacing: -0.02em`): `.auth-heading` in `LoginView` / `RegisterView` and `.workspace-title` (`Local Hardware & Peer Mesh` in `HomeView`, `Peers & GPUs` in `PeersView`).
- **Title** (`Inter` 600, `15px`, `line-height: 1.45`, `letter-spacing: -0.015em` on `.brand-name`): `.brand-name` wordmark and `.gpu-device-name` (`NVIDIA GeForce RTX 4090`), stepping to `14px` `600` on `.worker-badge` and `13.5px` `600` on `.empty-title` and `.lookup-peer-name`.
- **Body** (`Inter` 400–600, `13px`, `line-height: 1.45`): Root `body` base (`400`), `.auth-subtitle`, `.field-input`, `.nav-btn` (`500` when active), `.sidebar-user-name` (`600`), `.panel-title` (`600`), and `.btn-primary` (`600`), stepping to `12.5px` on `.auth-footer`, `.issued-note`, `.logout-btn`, `.kill-switch-btn` (`600`), `.lookup-action-btn` (`600`), `.btn-sage` (`600`), and `.data-table td`.
- **Label** (`Inter` 500, `12px`, `line-height: 1.45`): `.field-label`, `.form-alert` (`400`), `.btn-secondary`, `.copy-btn-fixed`, `.gpu-arch-spec` (`400`), `.lookup-peer-sub` (`400`), `.lookup-status-pill`, `.outgoing-empty` (`400`), and `.empty-desc` (`400`); compact labels step to `11.5px` (`.issued-status-pill` `600`, `.field-error-slot`, `.sidebar-user-node`, `.workspace-meta`, `.metric-label`, `.metric-sub`, `.panel-toggle-btn`, `.panel-action-stub`, `.cell-secondary`, `.peer-id-code`, `.request-row-sub`, `.outgoing-chevron`, `.btn-sage-sm` `600`, `.btn-danger-ghost` `500`, `.btn-danger-solid` `600`, `.btn-ghost-sm` `500`), `11px` (`.node-env-tag`, `.copy-pill-btn`, `.sharing-tally` `600` `0.04em`, `.lookup-format-hint`, `.telemetry-placeholder-badge`, `.data-table th`, `.status-badge`, `.mode-tag`), and `10px` (`.nav-soon-pill`).
- **Mono ID** (`JetBrains Mono` 600, `18px`, `line-height: 1.45`, `letter-spacing: 0.04em`, `tabular-nums`): Issued Aether ID confirmation code (`.issued-id-value`).
- **Mono Data** (`JetBrains Mono` 400–600, `11px–16px`, `line-height: 1.45`, `tabular-nums`): `.metric-value.mono-data` (`16px` `600`), `.lookup-input.mono-data` (`13px` `0.04em`), `.data-table td.mono-data` (`12.5px`), `.sidebar-id-text` (`11.5px` `500` `0.02em`), `.metric-sub.mono-data` (`11.5px`), `.cell-secondary.mono-data` (`11.5px`), `.peer-id-code` (`11.5px`), `.request-row-sub` IDs & relative timestamps (`11.5px`), `.panel-count.mono-data` (`11px`), `.lookup-format-hint` (`11px`), and `.mode-tag.mono-data` (`11px` `500`, uppercase). (`PeerGpusPanel` applies `.mono-data` to `worker_name`, `latency_ms`, `free_vram_mb`, and `utilization_percent`, whereas `RecentJobsPanel` applies `.mono-data` to `.panel-count`, `.mode-tag`, and `timestamp` while keeping `job_name` in `Inter`.)

### Named Rules
**The Tabular Telemetry Rule.** Every `aether_id`, lookup input, VRAM readout, percentage, temperature, port, peer count, RTT latency, mode tag, and timestamp renders with `font-variant-numeric: tabular-nums` (`.mono-data` using `JetBrains Mono`) so live updates never introduce horizontal jitter.

## Layout

Aether runs inside an Electron `BrowserWindow` (`1280×800` default, `960×680` minimum, `autoHideMenuBar: true`, zoom locked via `zoomFactor: 1.0` and `setVisualZoomLevelLimits(1, 1)` in `desktop/electron/main.ts`) with `scrollbar-gutter: stable` on `body`:

1. **Top-Weighted Auth Stage (`LoginView`, `RegisterView`)**: `.auth-stage` (`min-height: 100vh`, `align-items: flex-start`, `padding: clamp(20px, 5vh, 48px) 20px 24px`) centers a single `420px` max-width `.auth-plate` (`padding: 24px 26px`, `gap: 16px`), stacking `.auth-form` (`gap: 8px`) and `.field-group` (`gap: 4px`) above permanently reserved `.field-error-slot` (`min-height: 16px`) and `.form-alert-slot` (`min-height: 36px`).
2. **Authenticated Dispatch Shell (`App.tsx` -> `HomeView` / `PeersView`)**: `.app-shell` (`min-height: 100vh`, flex row) keeps the fixed `236px` `.sidebar` (`padding: 18px 14px`, `gap: 20px`) persistent across active routes (`Home` and `Peers & GPUs`) beside a fluid `.main-workspace` (`flex: 1`, `min-width: 0`, `padding: 20px 24px`, `gap: 16px`):
   - **Workspace Header (`.workspace-header`)**: `20px` `.workspace-title` opposite `238px` min-width `.workspace-meta` status pill (`padding: 5px 10px`).
   - **`Home` — Provider Hardware Interlock (`.interlock-card`) & Split Ledger (`.dashboard-panels`)**: Full-width `.interlock-card` (`padding: 18px 22px`, `gap: 14px`) stacks `.interlock-header` (`164px` `.sharing-tally` + device identity + `196px` `.kill-switch-btn`), the `24`-column `.vram-segments` bar (`height: 10px`, `gap: 3px`), and the `4`-column `.interlock-metrics` grid (`gap: 16px`, `padding-top: 12px`, `1px` top `--border-subtle` divider), above `.dashboard-panels` (`grid-template-columns: 1.04fr 1fr`, `gap: 20px`, `min-height: 360px`) pairing `PeerGpusPanel` and `RecentJobsPanel` `.panel-card` containers (`padding: 16px 20px`, `min-height: 360px`).
   - **`Peers & GPUs` — Exact Lookup & Trust Mesh (`PeersView`)**: `.peers-lookup-section` (`gap: 6px`) stacks `.lookup-card` (`16px 20px` padding, `gap: 10px`, `.lookup-form` with fluid `.lookup-input` + `132px` `.lookup-submit-btn`, `16px` `.field-error-slot`, and conditional `.lookup-result` box) directly above a reserved `36px` `.form-alert-slot`. Below it, `.peers-panels` (`grid-template-columns: 1.18fr 1fr`, `gap: 20px`, `align-items: start`) pairs the `Trusted Friends` `.panel-card` (with `162px` min-width `.peer-row-actions-fixed`) beside `.peers-side-column` (`gap: 16px`, stacking `Incoming Requests` `.panel-card` above collapsible `.outgoing-card` `Outgoing Pending`). Initial load failures replace `.peers-panels` with a single `.panel-card.peers-error-panel` (`min-height: 320px`) retry view.

**Responsive Breakpoints (`desktop/src/styles/global.css`):**
- `<= 1120px`: `.interlock-metrics` collapses from 4 columns to `repeat(2, minmax(0, 1fr))`; both `.dashboard-panels` (`1.04fr 1fr`) and `.peers-panels` (`1.18fr 1fr`) stack to `1fr`; `.panel-card` reduces `min-height` from `360px` to `290px`, while `.outgoing-card` retains `min-height: auto`.
- `<= 820px`: `.app-shell` stacks vertically, `.sidebar` converts to a full-width top bar (`padding: 14px 16px`, bottom hairline border), `.sidebar-nav` wraps horizontally (`width: auto` on `.nav-btn`), and `.main-workspace` tightens padding to `18px 16px`.

### Named Rules
**The Interlock-First Hierarchy Rule.** `HomeView` anchors the full-width `ProviderInterlockCard` immediately beneath `.workspace-header`, above the `1.04fr 1fr` `PeerGpusPanel` and `RecentJobsPanel` split, keeping local GPU headroom and kill-switch reversibility unmistakable at `1280×800`.

**The Zero-Jump Geometry Rule.** Interactive toggles, inline confirmations, and async validation preserve exact outer dimensions via fixed/minimum widths (`196px` `.kill-switch-btn`, `164px` `.sharing-tally`, `238px` min-width `.workspace-meta`, `132px` `.lookup-submit-btn`, `146px` min-width `.lookup-action-btn` / `.lookup-status-pill`, `162px` min-width `.peer-row-actions-fixed`, `108px` min-width `.panel-toggle-btn`, `92px` min-width `.outgoing-cancel-btn`, `88px` min-width `.copy-btn-fixed`, `76px` min-width `.copy-pill-btn`, `54px` min-width `.mode-tag`), reserved slots (`16px` `.field-error-slot`, `36px` `.form-alert-slot` in auth forms and below `.lookup-card`), and `table-layout: fixed`.

## Elevation & Depth

Depth in the authenticated workspace relies purely on tonal surface layering (`#0c0e11` canvas → `#111419` plates → `#0e1116` recessed wells → `#181d25`/`#1a2029` interactive layers) separated by `1px` `#1b2028` / `#222730` / `#303744` hairlines, with zero drop shadows (`box-shadow: none`). Only the standalone `.auth-plate` carries an ambient shadow above `.auth-stage`'s subtle `rgba(229, 160, 51, 0.045)` radial top glow.

### Shadow Vocabulary
- **Auth Plate Shadow** (`box-shadow: 0 18px 42px rgba(0, 0, 0, 0.45)`): Applied solely to `.auth-plate` in `LoginView` and `RegisterView` (`--shadow-auth`).

### Named Rules
**The Hairline-Plate Separation Rule.** Authenticated workspace cards (`.interlock-card`, `.lookup-card`, `.panel-card`, `.outgoing-card`, `.sidebar`, `.workspace-meta`) remain shadowless on `#111419` bounded by `1px` `#222730` hairlines; drop shadows are reserved strictly for `.auth-plate`.

## Shapes

Aether uses three core radius steps plus micro-segment and indicator primitives:
- **sm (`4px`, `--radius-sm`)**: `.node-env-tag`, `.issued-status-pill`, `.copy-btn-fixed`, `.nav-soon-pill`, `.copy-pill-btn`, `.workspace-meta`, `.sharing-tally`, `.panel-count`, `.panel-toggle-btn`, `.btn-sage-sm`, `.btn-danger-ghost`, `.btn-danger-solid`, `.btn-ghost-sm`, `.status-badge` (including `.lookup-status-pill` and `.telemetry-placeholder-badge`), `.mode-tag`, `.skeleton-block`, and scrollbar thumbs.
- **md (`6px`, `--radius-md`)**: `.field-input`, `.form-alert`, `.btn-primary`, `.btn-secondary`, `.btn-sage`, `.issued-id-box`, `.issued-note`, `.lookup-result`, `.nav-btn`, `.sidebar-id-pill`, `.logout-btn`, `.kill-switch-btn`, and `.empty-icon-frame`.
- **lg (`8px`, `--radius-lg`)**: `.auth-plate`, `.interlock-card`, `.lookup-card`, and `.panel-card` (including `.outgoing-card`, which sets `overflow: hidden` so `.outgoing-toggle-header` hover fills clip cleanly inside the `8px` corners).
- **Segment & Indicator (`1px` / `50%`)**: `.vram-segment` bars use `1px` radius; `.meta-dot` (`7×7px`, with `.is-paused` and `.is-error`) uses `50%`. (`tokens.css` also defines `--radius-xs: 2px`, currently unreferenced.)

Keyboard focus uses `:focus-visible` `2px solid var(--signal-amber)` (`#e5a033`) with `2px` offset (`.field-input:focus` uses `1px` `#e5a033` border shift over `#0c0e11`). Custom `8px` scrollbars use `#0c0e11` tracks and `#222730` thumbs inset by a `2px solid #0c0e11` border (`#303744` on hover).

## Components

Interactive controls share `--duration-fast` (`140ms`) `--ease-hover` (`ease`) surface transitions, `--ease-out` (`cubic-bezier(0.23, 1, 0.32, 1)`) `:active` `scale(0.97)` press feedback, `@media (hover: hover) and (pointer: fine)` hover gating, and `@media (prefers-reduced-motion: reduce)` transform/animation suppression.

### Buttons & Kill-Switch
- **Shape:** `6px` radius on `.btn-primary`, `.btn-secondary`, `.btn-sage`, `.kill-switch-btn`, and `.logout-btn`; `4px` on `.btn-sage-sm`, `.btn-danger-ghost`, `.btn-danger-solid`, `.btn-ghost-sm`, `.copy-btn-fixed`, `.copy-pill-btn`, and `.panel-toggle-btn`.
- **Primary (`.btn-primary`):** `#e5a033` safety amber fill, `#0c0e11` `600` ink, `36px` height, `0 16px` padding (`.lookup-submit-btn` locks `132px` width, `0 12px` padding; `.lookup-action-btn` locks `146px` min-width, `34px` height, `0 12px` padding, `12.5px`); `#eeb14c` on fine-pointer hover; `0.55` opacity disabled; `650ms linear infinite` `.spin` loader during async submission.
- **Kill-Switch (`.kill-switch-btn`):** Fixed `196px` width, `36px` height, `0 14px` padding, `12.5px` `600` weight, `120ms` color/border transitions (`aria-pressed` + `aria-busy`, `0.65` opacity disabled). Enabled state (`Disable GPU Sharing`) uses muted-red destructive styling (`--signal-crimson-dim` `rgba(239, 100, 97, 0.13)` fill, `1px solid --signal-crimson-border` border, `--signal-crimson-ink` `#f6908d` text; shifting to `rgba(239, 100, 97, 0.22)` fill and `--signal-crimson` border on fine-pointer hover); paused state (`Enable GPU Sharing`) uses `#0e1116` fill / `1px solid #303744` border / `#eceff4` text (`#181d25` fill and `#38b27b` border on fine-pointer hover).
- **Sage Approval (`.btn-sage` & `.btn-sage-sm`):** `.btn-sage` (`34px` height, `0 12px` padding, `6px` radius, `12.5px` `600` weight, `6px` gap) and `.btn-sage-sm` (`28px` height, `0 10px` padding, `4px` radius, `11.5px` `600` weight, `4px` gap) use `--signal-sage-dim` fill, `1px solid --signal-sage-border`, and `--signal-sage` text; fine-pointer hover shifts to `rgba(56, 178, 123, 0.22)` fill and `--signal-sage` border; `:disabled` drops to `0.55` opacity with `cursor: not-allowed`.
- **Danger & Neutral Row Actions (`.btn-danger-ghost`, `.btn-danger-solid`, `.btn-ghost-sm`):** All `28px` height, `0 10px` padding, `4px` radius, `11.5px` size, with `0.55` opacity and `cursor: not-allowed` when `:disabled`. `.btn-danger-ghost` (`Unfriend`, `Reject`) uses `--bg-recessed`, `--border-default`, `--signal-crimson` `500` text (hovering to `--signal-crimson-dim` / `--signal-crimson-border`); `.btn-danger-solid` (`Confirm` unfriend) uses `--signal-crimson-dim`, `1px solid --signal-crimson`, `--signal-crimson-ink` `#f6908d` `600` text (hovering to `rgba(239, 100, 97, 0.24)`); `.btn-ghost-sm` (`Cancel`, `.outgoing-cancel-btn` `min-width: 92px`) uses `--bg-recessed`, `--border-default`, `--text-secondary` `500` text (hovering to `--bg-hover` / `--text-primary`).
- **Secondary & Utility:** `.btn-secondary` (`34px` height, `0 12px` padding, `#0e1116` fill, `1px solid #222730`, `#eceff4` text, used on `Retry`; `.panel-action-stub` tightens to `28px` height, `0 9px` padding, `#7c8596` disabled text), `.panel-toggle-btn` (`min-width: 108px`, `28px` height, `#0e1116` fill, `#9aa4b5` text), `.copy-btn-fixed` (`min-width: 88px`, `32px` height, `#111419` fill; shifts to `--signal-sage-dim`/`border`/`#38b27b` when `.is-copied`), and `.copy-pill-btn` (`min-width: 76px`, `24px` height, `#e5a033` text, shifting to sage on `.is-copied`).

### Provider Interlock Card (`ProviderInterlockCard`)
Full-width local hardware strip combining interlock status, kill-switch control, segmented VRAM bar, and 4-column telemetry.
- **Header:** `164px` fixed-width `.sharing-tally` (`26px` height, `11px` `600` `0.04em` uppercase `SHARING ENABLED` in phosphor sage `--signal-sage` on `--signal-sage-dim` / `--signal-sage-border` matching `.worker-badge.is-ready`, or `SHARING PAUSED` in `#0e1116` / `#303744` / `#9aa4b5`), `15px` `600` `.gpu-device-name`, `12px` `#9aa4b5` `.gpu-arch-spec`, and `196px` muted-red/neutral `.kill-switch-btn`.
- **24-Segment VRAM Bar (`.vram-segments`):** `display: grid; grid-template-columns: repeat(24, minmax(0, 1fr)); gap: 3px; height: 10px` (`1px` segment radius, `120ms` color transition). Used segments render `#e5a033` (`.is-used-live`) when sharing is enabled or `#7c8596` (`.is-used-local`) when paused; free segments render `#38b27b` (`.is-free`).
- **Telemetry Grid (`.interlock-metrics`):** 4 equal columns (`repeat(4, minmax(0, 1fr))`, `16px` gap, `1px` top `#1b2028` border) displaying `Available / Total VRAM`, `GPU Utilization`, `Worker Status` (`.worker-badge.is-ready` `#38b27b` or `.is-paused` `#9aa4b5`), and `Local Worker` (`16px` `600` `.metric-value` + `11.5px` `#7c8596` `.metric-sub`).

### Status Badges & Mode Tags
Structured `4px`-radius telemetry indicators inside cards and table cells.
- **Status Badges (`.status-badge`):** `2px 8px` padding, `11px` `500` text, `1px` tinted border: `.is-sage` (`Available`, `Running`, `Already Friends`), `.is-amber` (`In Use`, `Stopped`, `Request Pending`), `.is-crimson` (`Failed`), and `.is-neutral` (`Completed`, `.telemetry-placeholder-badge`). `.lookup-status-pill` fixes `min-width: 146px`, `height: 30px`, `font-size: 12px`; `.telemetry-placeholder-badge` allows `white-space: normal; line-height: 1.35` (`Worker offline · GPU telemetry coming in Phase 2`). `.issued-status-pill` (`Node Ready`) uses `4px 10px` padding, `11.5px` `600` sage styling.
- **Tags (`.mode-tag`, `.panel-count`, `.node-env-tag`, `.nav-soon-pill`):** `.mode-tag` (`min-width: 54px`, `2px 7px` padding, `11px` uppercase `#9aa4b5` over `#0e1116` / `#222730` for `DDP` / `SINGLE`), `.panel-count` (`2px 7px`, `11px` `#9aa4b5`, `#1b2028` border), `.node-env-tag` (`2px 7px`, `11px` `#7c8596`), and `.nav-soon-pill` (`2px 6px`, `10px` `#7c8596`).

### Cards / Containers
- **Auth Plate (`.auth-plate`):** `420px` max-width, `#111419` fill, `1px solid #222730`, `8px` radius, `24px 26px` padding, `0 18px 42px rgba(0, 0, 0, 0.45)` shadow.
- **Issued ID Confirmation (`.issued-panel`):** Enters via `@starting-style` (`opacity: 0; transform: translateY(4px)`) over `160ms cubic-bezier(0.23, 1, 0.32, 1)` (`120ms ease` opacity only under `prefers-reduced-motion`), containing `#0e1116` `.issued-id-box` (`1px solid #303744`, `14px` padding, `6px` radius) and `.issued-note` (`10px 12px` padding).
- **Dashboard & Peer Panels (`.panel-card`, `.lookup-card`, `.outgoing-card`):** `#111419` fill, `1px solid #222730`, `8px` radius, `16px 20px` padding, zero shadow. `.panel-card` sets `min-height: 360px` (`290px` at `<= 1120px`); `.peers-error-panel` sets `min-height: 320px`; `.outgoing-card` overrides to `min-height: auto; padding: 0; overflow: hidden`.
- **Empty States & Skeletons:** `.empty-state` centers a `38×38px` `.empty-icon-frame` (`6px` radius, `#0e1116` / `#222730`), `13.5px` `600` `.empty-title`, and `12px` `.empty-desc` (`320px` max-width). `.skeleton-block` renders static `#0e1116` placeholders with `#1b2028` border and zero shimmer animation.

### Inputs / Fields
- **Style:** `36px` height, `0 11px` padding, `6px` radius, `#0e1116` fill, `1px solid #222730` border, `13px` `#eceff4` text, `#7c8596` placeholder, `#e5a033` caret.
- **Hover / Focus:** Border shifts to `#303744` on fine-pointer hover and `#e5a033` on `:focus` (`outline: none`, background `#0c0e11`).
- **Error / Disabled:** `.has-error` sets border `#ef6461` above reserved `16px` `.field-error-slot`; form-level and peer action errors render inside `36px` `.form-alert-slot` (`.form-alert` with crimson dim/border/text). Disabled inputs use `0.6` opacity.

### Navigation (`Sidebar`)
Persistent `236px` left `.sidebar` (`#111419`, `1px solid #222730` right border, `18px 14px` padding) mounted by `App.tsx` inside `.app-shell` across active routes.
- **Brand Header:** `BrandMark` (`20×20` SVG: `#0E1116` plate, `#2F3643` stroke, `#ECEFF4` `A`, `#E5A033` center dot) + `15px` `600` `Aether` wordmark + `.node-env-tag` (`v0.1`).
- **Nav Items:** `36px` tall, `0 10px` padding, `6px` radius, `13px` label (`15px` Lucide icons, `9px` gap). Active route (`Home` or `Peers & GPUs`) uses `#1a2029` fill, `1px solid #222730`, `#eceff4` `500` text; inactive enabled route gains `#181d25` fill and `#eceff4` text on fine-pointer hover; remaining stub routes (`Jobs`, `Settings`) render `#7c8596` disabled text with `.nav-soon-pill` (`Soon`) and `cursor: not-allowed`.
- **Operator Footer:** `user.name` (`13px` `600`), `user.node_label` (`11.5px` `#7c8596` with `11px` `Cpu` icon), `.sidebar-id-pill` (`#0e1116`, `#222730` border, `6px 8px` padding, `11.5px` mono `aether_id`, `76px` amber `.copy-pill-btn`), and `32px` `.logout-btn`.

### Split Telemetry Tables (`PeerGpusPanel` & `RecentJobsPanel`)
Fixed-layout data tables inside `.panel-card` (`table-layout: fixed`).
- **Columns & Alignment:** `PeerGpusPanel` uses `25% / 27% / 20% / 10% / 18%` (`Worker`, `GPU`, `Free VRAM`, `Util`, `Status`); `RecentJobsPanel` uses `38% / 18% / 24% / 20%` (`Job`, `Mode`, `Status`, `Updated`). Numeric columns right-align (`.is-right`).
- **Rows & Dividers:** Header cells sit at `11px` `#7c8596` (`10px 8px 10px 0` padding, `1px solid #222730`); body cells sit at `12.5px` (`11px 8px 11px 0` padding, `1px solid #1b2028`, omitted on last row).

### Peers & GPUs Workspace (`PeersView`)
Live friend-mesh lookup and request ledger wired to `/api/v1/friends` endpoints inside `.main-workspace`.
- **Exact Lookup (`.peers-lookup-section` / `.lookup-card`):** `.lookup-form` (`gap: 10px`) pairs uppercase-normalizing `.lookup-input.mono-data` (`0.04em` tracking) with `132px` `.lookup-submit-btn` (`Search`), above a `16px` `.field-error-slot`, optional `.lookup-result` well (`#0e1116`, `1px solid #303744`, `6px` radius, `12px 14px` padding) with `146px` min-width `.lookup-action-btn` / `.lookup-status-pill` (`Send Request` `.btn-primary`, `Accept Incoming` `.btn-sage`, `Request Pending` `.is-amber`, `Already Friends` `.is-sage`), and a permanently reserved `36px` `.form-alert-slot` immediately beneath `.lookup-card`.
- **Trusted Friends & Requests Grid (`.peers-panels`):** `1.18fr 1fr` grid (`1fr` at `<= 1120px`) pairing `Trusted Friends` (`.peer-list-row` rows with `.telemetry-placeholder-badge` and `162px` min-width `.peer-row-actions-fixed` supporting modal-free inline 2-step `Unfriend` → `Confirm` / `Cancel`) beside `.peers-side-column` (`Incoming Requests` `.request-row` items with `.btn-sage-sm` `Accept` + `.btn-danger-ghost` `Reject`, and collapsible `Outgoing Pending` `.outgoing-card` with `overflow: hidden`, full-width `.outgoing-toggle-header` `padding: 14px 20px`, `.outgoing-body`, and `92px` min-width `.btn-ghost-sm.outgoing-cancel-btn`).
- **Loading & Initial Error States:** Initial load skeleton mirrors the `1.18fr 1fr` split plus `52px` outgoing bar; initial load failures render `.panel-card.peers-error-panel` (`min-height: 320px`) with `.btn-secondary` `Retry`.

## Do's and Don'ts

### Do:
- **Do** anchor surfaces on `#0c0e11` canvas, `#111419` ash plates, `#0e1116` recessed wells, and `1px` slate hairlines (`#1b2028` / `#222730` / `#303744`), keeping ambient drop shadow exclusive to `.auth-plate`.
- **Do** obey `The Tri-Signal Interlock Rule`, reserving `#e5a033` amber for primary CTAs/focus/live VRAM/`In Use`/`Stopped`/`Request Pending`, `#38b27b` sage for active sharing readiness/free VRAM/`Available`/`Running`/`Already Friends`/`Accept`/copied states, and `#ef6461` / `#f6908d` crimson for errors/failed runs and destructive `Disable GPU Sharing`, `Unfriend`, `Reject`, and `Confirm` controls.
- **Do** pair `Inter` UI typography with tabular `JetBrains Mono` (`.mono-data`) across `aether_id` codes, lookup inputs/hints, VRAM pairs, utilization %, thermals, ports, RTT latencies, mode tags, and timestamps.
- **Do** enforce `The Zero-Jump Geometry Rule` with fixed widths on dynamic controls (`196px` kill-switch, `164px` tally, `238px` min-width workspace meta, `132px` lookup submit, `146px` min-width lookup action/status, `162px` min-width `.peer-row-actions-fixed`, `108px` min-width preview toggle, `92px` min-width outgoing cancel, `88px`/`76px` min-width copy controls), reserved validation/alert slots (`16px` / `36px`), inline 2-step confirmations, and `table-layout: fixed`.
- **Do** gate hover transitions inside `@media (hover: hover) and (pointer: fine)` and preserve `@media (prefers-reduced-motion: reduce)` fallbacks (`transform: none`, `animation: none`, `120ms` opacity fade) plus static `.skeleton-block` loading geometry.

### Don't:
- **Don't** add drop shadows to workspace cards (`.interlock-card`, `.lookup-card`, `.panel-card`, `.outgoing-card`), or introduce decorative multi-hue gradients and marketplace/billing chrome.
- **Don't** animate `.skeleton-block` placeholders with sub-300ms shimmer effects, replace inline `.peer-row-actions-fixed` 2-step confirmations with modal popups, or allow dynamic status labels to jump surrounding layout geometry.
- **Don't** render new telemetry or IDs in proportional sans-serif typography, or drop `.mono-data` from future job/peer table columns.
- **Don't** place kickers or eyebrows above headings, or substitute Unicode glyphs/emoji for `lucide-react` and `BrandMark` SVGs.
- **Don't** bypass `desktop/src/services/api.ts` and `desktop/src/types/aether.ts` with hardcoded state, replace self-hosted `Inter`/`JetBrains Mono` in `desktop/src/assets/fonts/`, or remove the `1.0` zoom lock in `desktop/electron/main.ts`.
