# Single-GPU & Multi-Worker DDP Jobs + Live Execution Console

Operators submit zipped or tarred PyTorch project bundles directly to RustFS via presigned PUT URLs (in either `Single GPU` or multi-worker `Distributed (DDP)` mode), approve incoming requests from `Needs Approval` with SHA-256 verification and all-peer DDP quorum, monitor per-rank status in `Ranks`, filter WebSocket console logs per rank alongside stale-stream indicators and phase timings (`Download`, `Setup`, `Train`, `Upload`), download output checkpoints, and halt active runs immediately with `Stop Job`.

## Sub-features

- `jobs-dispatch-entry` navigates from `Peer GPUs` (`Submit Job`) or `Recent Jobs` (`+ New Job`, `aria-label="New Training Job"`) straight into `Jobs` with `SubmitJobModal` open and pre-targeted when launched from a peer row.
- `jobs-submit-upload` supports `Single GPU` (default) and `Distributed (DDP)` (`>= 2` peer workers checklist, `Auto` / `NCCL` / `Gloo` backend selector, optional `Dataset Reference`), computes client-side SHA-256, calls `POST /api/v1/jobs`, streams the bundle directly to RustFS via presigned `PUT`, and verifies checksum via `POST /api/v1/jobs/{id}/upload-complete`.
- `jobs-provider-inbox` displays pending incoming single and distributed jobs (`pending` / `pending_approval`) in `Needs Approval` with sender Aether ID, `DDP ×{world_size}` tags, entrypoint, `SHA-256 Verified` badge, sidebar counter badge, and `Approve` / `Reject` actions.
- `jobs-live-console` streams live rank-tagged worker lifecycle and container `stdout`/`stderr` lines over `WS /api/v1/jobs/{id}/ws?token=<jwt>` into `Execution Console` with auto-scroll, `LIVE WS` / `Stream Stale · Reconnecting` / `SYNCED` indicators, `Ranks` progress cards, and clickable `All` / `Rank 0` / `Rank 1` log filter pills.
- `jobs-timings-and-artifacts` displays measured phase timings (`Download`, `Setup`, `Train`, `Upload`) and downloadable output artifacts (Rank 0 only for distributed jobs) fetched cleanly via presigned RustFS GET URLs into Electron's download handler.
- `jobs-stop-killswitch` stops `pending`, `pending_approval`, `approved`, or `running` jobs via `Stop Job`, terminates all assigned worker Docker containers cleanly, sets `jobs.status = 'stopped'`, and leaves zero orphaned `aether.managed=true` containers.

## How to get to it (user POV)

- Click `Jobs` in the left navigation rail (showing an amber count badge whenever incoming jobs await your approval).
- Click `Submit Job` on an online shared friend row in `Peer GPUs` on `Home`.
- Click `New Job` or any job row inside `Recent Jobs` on `Home`.

## Driving it with aether-ctl

Preconditions:

- Isolated stack launched via `aether-ctl.mjs launch --run <id>` with RustFS (`infra/docker-compose.yml`), Docker daemon, and NVIDIA GPU ready.
- For single-GPU: User A (Provider) and User B (Requester) exist in `aether_verify_<id>` with an `accepted` friendship and User A running `worker-start` with `SHARING ENABLED`.
- For distributed DDP: User A (Provider 1) and User C (Provider 2) both have `accepted` friendships with User B (Requester), both run distinct local workers (`--worker-name node-rank0`, `--worker-name node-rank1`) with `SHARING ENABLED`, and a `.zip` bundle of `examples/ddp_mlp/train.py` exists in `/tmp/aether-verify-<id>/runtime/`.

- **Submit a single-GPU job as User B.** Sign into Electron as User B on `Home`, confirm User A's GPU appears under `Peer GPUs`, click `Submit Job`, fill `Job Name`, attach the `.zip` archive via `upload-file --run <id> --selector "#submit-archive-file" --path <zipPath>`, wait until `"sha256:"` renders in the modal, click `Submit & Upload`, and confirm the new job appears with status `Pending Approval`.
- **Submit a Distributed (DDP) job as User B.** Open `New Training Job`, click `Distributed (DDP)`, select both peer workers in the checklist (`world_size 2`), pick `Gloo` for same-host dual-worker tests (`Backend`), enter `Job Name`, attach the `examples/ddp_mlp/train.py` `.zip` archive, wait for `"sha256:"`, click `Submit & Upload`, and confirm the job appears with `DDP ×2` and `Pending Approval`.
- **Approve across peers & verify DDP execution.** Approve via Peer 1 (status stays `Pending Approval`, Peer 1 rank badge shows `Approved`), approve via Peer 2 (status moves `Approved` -> `Running` with `Master 127.0.0.1:<port>`), `wait-for` `Completed`, test `All` / `Rank 0` / `Rank 1` log filtering, and download `model.pt` cleanly into `state.downloadDir`.
- **Verify mid-run Stop Job kill-switch.** Submit and approve a second long-running CUDA loop `.zip` job, `wait-for` status `Running`, capture `running.png`, click `Stop Job`, `wait-for` status `Stopped`, verify `db-query` confirms `status = 'stopped'`, confirm `docker ps -a --filter label=aether.managed=true` reports zero containers, and capture `stopped.aria.txt` + `stopped.png`.

## Gotchas

- Electron's `will-navigate` and `setWindowOpenHandler` block external navigation. `api.downloadJobArtifact` fetches presigned RustFS GET URLs into a browser `Blob` before triggering `<a download>`, and `aether-ctl.mjs` sets `AETHER_DOWNLOAD_DIR` so Electron saves downloads cleanly into `/tmp/aether-verify-<id>/runtime/downloads` without popping an interactive GTK Save dialog.
- Presigned S3 browser `PUT`/`GET` transfers require bucket CORS on `aether-artifacts` (auto-configured inside `StorageService.ensure_bucket_exists()`).
- When running two local worker daemons against a single physical GPU on one machine, select `Backend = Gloo` (`ddp_backend: "gloo"`) because NCCL rejects duplicate physical GPU UUIDs inside the same process group.
- Always inspect `/tmp/aether-verify-<id>/runtime/logs/worker-*.log` if a job stays in `Approved` unexpectedly; an idle worker claims approved jobs on its next heartbeat (`--interval 2` in verification runs).
