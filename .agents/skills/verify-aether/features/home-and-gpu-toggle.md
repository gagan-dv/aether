# Home workspace & GPU sharing kill-switch

Authenticated operators monitor local GPU sharing status, toggle the GPU Sharing kill-switch immediately without layout shift, inspect navigation stubs, and preview empty states on `Home`.

## Sub-features

- `home-shell` displays operator identity, derived node slug, copyable `aether_id` pill, active `Home` + `Peers & GPUs` nav items, and disabled `Soon` stubs for `Jobs` and `Settings`.
- `home-kill-switch` flips `Disable GPU Sharing` (`SHARING ENABLED` / `Online · Ready`) <-> `Enable GPU Sharing` (`SHARING PAUSED` / `Paused · Local Only`).
- `home-empty-previews` toggles empty states for `Available Peer GPUs` (`Empty state` / `Show peers`) and `Recent Training Jobs` (`Empty state` / `Show jobs`) while keeping `New Training Job` disabled.

## How to get to it (user POV)

- Sign in or complete `Aether ID Issued` -> `Continue to Home`.
- Or choose `Home` in the left navigation rail from `Peers & GPUs`.

## Driving it with aether-ctl

Preconditions:

- Authenticated session is on `Local Hardware & Peer Mesh` (`Home` active).

- **Confirm sidebar state & disabled stubs.** Capture initial state:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs snapshot --run <id> --path /tmp/aether-verify-<id>/evidence/home/initial.aria.txt`. Confirm `Home`, `Peers & GPUs` are enabled, `Jobs Soon` and `Settings Soon` appear `[disabled]`, and `SHARING ENABLED` + `Online · Ready` are rendered.
- **Engage GPU Sharing kill-switch.** Click `Disable GPU Sharing`:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Disable GPU Sharing" --exact`, `wait-for ... --text "SHARING PAUSED"`, `snapshot ... --path /tmp/aether-verify-<id>/evidence/home/paused.aria.txt`, and `screenshot ... --path /tmp/aether-verify-<id>/evidence/home/paused.png`. Verify button flips to `Enable GPU Sharing`, status reads `Paused · Local Only`, and header meta flips from `Interlock Active` to `Local Only`.
- **Re-enable GPU Sharing.** Click `Enable GPU Sharing`:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Enable GPU Sharing" --exact` and `wait-for ... --text "SHARING ENABLED"`. Confirm `Disable GPU Sharing` and `Online · Ready` return cleanly.
- **Toggle empty state previews.** Toggle peer and job previews:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Empty state"`, `wait-for ... --text "No peer GPUs online"`, then click `Show peers` and confirm the table returns. Confirm `New Training Job` stays `[disabled]` in `snapshot`.

## Gotchas

- **Current mock boundary:** GPU telemetry, `Disable GPU Sharing` / `Enable GPU Sharing`, `Available Peer GPUs`, and `Recent Training Jobs` on `Home` use in-memory mock state inside `desktop/src/services/api.ts` until Phase 2 worker telemetry ships. Reloading resets `Home` telemetry to its initial enabled snapshot; verify this by wording any proof report as UI + kill-switch verification, not real CUDA telemetry.
- Both `Available Peer GPUs` and `Recent Training Jobs` expose an `Empty state` button; avoid `--exact` ambiguities or target the first/subsequent visible button cleanly and verify the expected empty title (`No peer GPUs online` vs `No training jobs yet`).
- Sidebar's `CopyIdControl` sets `aria-label="Copy Aether ID AETH-..."`, not `Copy`, so match by `--name "Copy Aether ID"`.
