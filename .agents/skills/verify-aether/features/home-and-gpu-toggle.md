# Home workspace, live worker telemetry & GPU sharing kill-switch

Authenticated operators inspect real local NVML GPU telemetry from `worker/agent.py`, persist GPU sharing kill-switch state in PostgreSQL, monitor friend-only `Available Peer GPUs`, and view `Recent Training Jobs` placeholder status on `Home`.

## Sub-features

- `home-shell` displays operator identity, derived node slug, copyable `aether_id` pill, active `Home` + `Peers & GPUs` nav items, and disabled `Soon` stubs for `Jobs` and `Settings`.
- `home-unregistered-state` renders `No Local GPU Worker Registered` with `Enable GPU Sharing` disabled when `/api/v1/workers/me` returns zero workers.
- `home-live-worker-telemetry` reflects `worker/agent.py` NVML readings (`gpu_name`, total/available VRAM MB, utilization %, temperature °C, CUDA driver version, worker status, and Used/Free VRAM legend) within one 5-second poll cycle or reload.
- `home-kill-switch` persists `PATCH /api/v1/workers/{worker_id}/sharing` across `SHARING ENABLED` (`Online · Ready` / `Disable GPU Sharing`) and `SHARING PAUSED` (`Paused · Local Only` / `Enable GPU Sharing`), surviving `reload`.
- `home-friend-only-gpus` populates `Available Peer GPUs` exclusively from accepted friends with online workers and `sharing_enabled = true` (`GET /api/v1/gpus/available`), keeping `Recent Training Jobs` in its empty placeholder state until Phase 2B/3.

## How to get to it (user POV)

- Sign in or complete `Aether ID Issued` -> `Continue to Home`.
- Or choose `Home` in the left navigation rail from `Peers & GPUs`.

## Driving it with aether-ctl

Preconditions:

- Authenticated session is on `Local Hardware & Peer Mesh` (`Home` active), plus a remote peer user registered via `api` (`<PEER_B_TOKEN>` and `<PEER_B_ID>`) if testing friend-only peer GPU visibility.

- **Confirm initial unregistered state & stubs.** Capture baseline `Home`:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs snapshot --run <id> --path /tmp/aether-verify-<id>/evidence/home/unregistered.aria.txt`. Confirm `No Local GPU Worker Registered`, `Enable GPU Sharing` `[disabled]`, `No peer GPUs online`, `No training jobs yet`, and `New Training Job` `[disabled]`.
- **Start local NVML worker and verify live telemetry.** Launch worker for the Electron operator (`--email <USER_A_EMAIL> --password <USER_A_PW>` or `--token <USER_A_TOKEN>`):
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs worker-start --run <id> --email <USER_A_EMAIL> --password <USER_A_PW> --worker-name <host>-node --interval 2`.
  Newly registered workers default to `sharing_enabled = false`. Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs wait-for --run <id> --text "Paused · Local Only"` (and confirm the real NVIDIA GPU model name, non-zero VRAM MB, and `Enable GPU Sharing` enabled), then click `Enable GPU Sharing`:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Enable GPU Sharing" --exact` and `wait-for ... --text "SHARING ENABLED"`, then capture `snapshot` + `screenshot` (`evidence/home/live-enabled.aria.txt`, `.png`), and inspect `workers` / `gpu_devices` rows via `db-query`.
- **Verify reload persistence and engage kill-switch.**
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs reload --run <id>` and `wait-for ... --text "SHARING ENABLED"` to prove DB persistence across reloads.
  Click `Disable GPU Sharing` (`--exact`) and `wait-for ... --text "SHARING PAUSED"`, and verify `workers.sharing_enabled = false` in PostgreSQL via `db-query`. Confirm `GET /api/v1/gpus/available` with Peer B's token returns `gpus: []` even if Peer B is already a friend, then re-enable `Enable GPU Sharing` before checking friend GPU visibility.
- **Verify friend-only visibility on `GET /api/v1/gpus/available` and in `Available Peer GPUs`.**
  Before friendship: verify `api --path /api/v1/gpus/available --token <PEER_B_TOKEN>` returns `"gpus": []`.
  Send/accept friendship between Peer B and User A via `Peers & GPUs` (or `api` for Peer B + Electron accept for User A), then verify `api --path /api/v1/gpus/available --token <PEER_B_TOKEN>` returns User A's live GPU (`owner_aether_id`, `worker_name`, `gpu_name`, `available_vram_mb`). Also start a second worker for Peer B (`worker-start --run <id> --token <PEER_B_TOKEN> --worker-name peer-b-gpu`) and run `wait-for --run <id> --text "peer-b-gpu"` on User A's Electron `Home` window to prove the `Available Peer GPUs` table updates on the 5s poll (`evidence/home/peer-gpus-live.aria.txt`, `.png`).
- **Verify graceful worker stop.** Run `worker-stop --run <id> --worker-name <host>-node` and confirm PostgreSQL marks that worker `status = 'offline'`.

## Gotchas

- **Current mock boundary:** Local worker NVML telemetry (`workers`, `gpu_devices`), `Disable GPU Sharing` / `Enable GPU Sharing`, and `Available Peer GPUs` are all live PostgreSQL + FastAPI + NVML (`worker/agent.py`). Only `Recent Training Jobs` remains a placeholder (`No training jobs yet`, disabled `New Training Job`) until Phase 2B/3.
- Two workers running on the same physical machine via `worker-start` both probe the same host NVIDIA GPU via NVML; assign distinct `--worker-name` values (`--worker-name node-a`, `--worker-name node-b`) so database rows stay distinct.
- Sidebar's `CopyIdControl` sets `aria-label="Copy Aether ID AETH-..."`, not `Copy`, so match by `--name "Copy Aether ID"`.
