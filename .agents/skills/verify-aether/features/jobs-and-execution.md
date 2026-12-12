# Single-GPU Jobs & Live Execution Console

Operators submit zipped or tarred PyTorch project bundles directly to RustFS via presigned PUT URLs, approve incoming requests from `Needs Approval` with SHA-256 verification status, watch container stdout/stderr stream live over WebSocket inside `Execution Console` alongside phase timings (`Download`, `Setup`, `Train`, `Upload`), download output checkpoints, and halt active runs immediately with `Stop Job`.

## Sub-features

- `jobs-dispatch-entry` navigates from `Available Peer GPUs` (`Submit Job`) or `Recent Training Jobs` (`New Training Job`) straight into `Jobs` with `SubmitJobModal` open and pre-targeted when launched from a peer row.
- `jobs-submit-upload` computes client-side SHA-256, calls `POST /api/v1/jobs`, streams the `.zip`/`.tar.gz` bundle directly to RustFS via presigned `PUT` (requiring RustFS CORS), and verifies checksum via `POST /api/v1/jobs/{id}/upload-complete`.
- `jobs-provider-inbox` displays pending incoming jobs in `Needs Approval` with sender Aether ID, entrypoint, `SHA-256 Verified` badge, sidebar counter badge, and `Approve` / `Reject` actions.
- `jobs-live-console` streams live worker lifecycle and container `stdout`/`stderr` lines over `WS /api/v1/jobs/{id}/ws?token=<jwt>` into `Execution Console` with auto-scroll and `LIVE WS` / `STREAM ENDED` indicators.
- `jobs-timings-and-artifacts` displays measured phase timings (`Download`, `Setup`, `Train`, `Upload`) and downloadable output artifacts fetched cleanly via presigned RustFS GET URLs into Electron's download handler.
- `jobs-stop-killswitch` stops `pending`, `approved`, or `running` jobs via `Stop Job`, terminates the worker's Docker container cleanly, sets `jobs.status = 'stopped'`, and leaves zero orphaned `aether.managed=true` containers.

## How to get to it (user POV)

- Click `Jobs` in the left navigation rail (showing an amber count badge whenever incoming jobs await approval).
- Click `Submit Job` on an online shared friend row in `Available Peer GPUs` on `Home`.
- Click `+ New Training Job` or any job row inside `Recent Training Jobs` on `Home`.

## Driving it with aether-ctl

Preconditions:

- Isolated stack launched via `aether-ctl.mjs launch --run <id>` with RustFS (`infra/docker-compose.yml`), Docker daemon, and NVIDIA GPU ready.
- User A (Provider) and User B (Requester) exist in `aether_verify_<id>` with an `accepted` friendship.
- User A runs a live local worker via `worker-start --run <id>` and has `SHARING ENABLED` toggled on (`PATCH /api/v1/workers/{worker_id}/sharing` or `Enable GPU Sharing` on `Home`).
- A `.zip` project bundle containing `train.py` (using PyTorch CUDA and saving `/workspace/output/model.pt`) exists in `/tmp/aether-verify-<id>/runtime/`.

- **Submit a GPU job as User B.** Sign into Electron as User B on `Home`, confirm User A's GPU appears under `Available Peer GPUs`, click `Submit Job`, fill `Job Name`, attach the `.zip` archive via `upload-file --run <id> --selector "#submit-archive-file" --path <zipPath>`, wait until `"sha256:"` renders in the modal, click `Submit & Upload`, and confirm the new job appears with status `Pending`.
- **Approve & execute as User A.** Switch Electron session to User A (`Logout` -> sign in as User A), inspect the amber `Jobs` sidebar counter badge (`1`), click `Jobs`, verify the submitted job appears in `Needs Approval` with `SHA-256 Verified`, capture `inbox.aria.txt` + `inbox.png`, click `Approve`, and `wait-for` status `Completed`.
- **Verify streaming console, timings & checkpoint download.** Confirm `Execution Console` shows container training lines and `[DONE]` / `STREAM ENDED`, `Download` / `Setup` / `Train` / `Upload` timings are populated, and `Output Artifacts` lists `model.pt`. Click `Download`, verify `model.pt` saves inside `state.downloadDir` (`/tmp/aether-verify-<id>/runtime/downloads/model.pt`), verify persisted rows via `db-query` on `jobs`, `job_events`, and `artifacts`, and capture `completed.aria.txt` + `completed.png`.
- **Verify mid-run Stop Job kill-switch.** Submit and approve a second long-running CUDA loop `.zip` job, `wait-for` status `Running`, capture `running.png`, click `Stop Job`, `wait-for` status `Stopped`, verify `db-query` confirms `status = 'stopped'`, confirm `docker ps -a --filter label=aether.managed=true` reports zero containers, and capture `stopped.aria.txt` + `stopped.png`.

## Gotchas

- Electron's `will-navigate` and `setWindowOpenHandler` block external navigation. `api.downloadJobArtifact` fetches presigned RustFS GET URLs into a browser `Blob` before triggering `<a download>`, and `aether-ctl.mjs` sets `AETHER_DOWNLOAD_DIR` so Electron saves downloads cleanly into `/tmp/aether-verify-<id>/runtime/downloads` without popping an interactive GTK Save dialog.
- Presigned S3 browser `PUT`/`GET` transfers require bucket CORS on `aether-artifacts` (auto-configured inside `StorageService.ensure_bucket_exists()`).
- Always inspect `/tmp/aether-verify-<id>/runtime/logs/worker-*.log` if a job stays in `Approved` unexpectedly; an idle worker claims approved jobs on its next heartbeat (`--interval 2` in verification runs).
