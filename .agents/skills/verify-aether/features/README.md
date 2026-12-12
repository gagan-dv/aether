# Aether verification map

This directory is the maintained source for verifying the user-facing behavior of Aether across its Electron UI, FastAPI control plane, and PostgreSQL schema. Read this index before driving the app, then follow the matching feature recipe.

## Baseline preconditions

- Launch an isolated stack with `node .agents/skills/verify-aether/scripts/aether-ctl.mjs launch --run <id>`.
- Store all proof artifacts under `/tmp/aether-verify-<id>/evidence/<feature>/` so `cleanup` never deletes them.
- Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs doctor --run <id>` before executing steps and require `"healthy": true`.
- Never drive an Electron window, Vite server, backend port, or PostgreSQL database not owned by the active `--run <id>`.

## Driving conventions

- Start every recipe from a fresh isolated DB (`launch`) or after completing explicit setup preconditions noted in the feature file.
- Use accessible roles and names from each recipe (`--role` and `--name`, adding `--exact` when another control has a longer overlapping label).
- Pass `--run <id>` on every `aether-ctl.mjs` invocation.
- Use `wait-for` on visible text or accessible nodes rather than fixed shell sleeps.
- When proving a remote peer interaction (incoming friend request or cross-account lookup), use `api` only for the remote peer account and drive the local actor exclusively through Electron UI controls.

## Proof and skip reporting

- Capture both user actions and the resulting UI state, not just a closing screenshot.
- UI proof includes both an accessible tree `snapshot` (`.aria.txt`) and a PNG `screenshot` (`.png`) from Electron.
- Database-backed flows include a `db-query` output proving persisted rows (`users`, `revoked_tokens`, `friendships`, `workers`, `gpu_devices`) and, where applicable, a `reload` round-trip confirming persistence.
- Record `<feature-id>` and entry point alongside saved evidence files.
- Report any blocked or skipped entry point with the exact attempted command and unmet precondition; never report an untested path as verified via another path.

## Feature entry contract

Each feature file begins with an H1 title and one summary paragraph describing the user-visible behavior, followed by four H2 sections in order:

1. `Sub-features` — short IDs with one line per observable behavior.
2. `How to get to it (user POV)` — every user-facing entry point.
3. `Driving it with aether-ctl` — begins with `Preconditions:` and pairs each user step with exact commands and observable outcomes.
4. `Gotchas` — real UI/backend edge cases, current mock boundaries, and verification traps.

## Features

- [Registration & Aether ID issuance](./features/registration-and-id.md) covers switching to node registration, inline validation, registration + generated `AETH-XXXX-XXXX` confirmation, copy feedback, and continuing to `Home`.
- [Authentication, session restore & logout](./features/auth-and-session.md) covers login validation, invalid credentials feedback, reloading to prove JWT session persistence, and server-side token revocation on logout.
- [Home workspace & GPU sharing kill-switch](./features/home-and-gpu-toggle.md) covers the persistent sidebar identity pill, the live `Disable GPU Sharing` / `Enable GPU Sharing` kill-switch, and active empty states.
- [Peers & GPUs discovery & friendship lifecycle](./features/peers-and-friendships.md) covers exact `AETH-XXXX-XXXX` lookup, validation/not-found errors, sending/cancelling outgoing requests, accepting/rejecting incoming requests, and guarded inline `Unfriend` -> `Confirm`/`Cancel`.
- [Single-GPU & DDP Jobs + Live Execution Console](./features/jobs-and-execution.md) covers dispatching single-GPU or multi-worker DDP jobs from Home/Peers, client-side SHA-256 + RustFS presigned upload, `Needs Approval` quorum inbox decisions, `Ranks` progress + per-rank log filtering, stale WebSocket indicators, phase timings, artifact downloads, and mid-run `Stop Job` container termination.
- [Settings & Dynamic Server URL](./features/settings-and-server-url.md) covers testing Control Plane `/health` latency, saving/resetting the dynamic server URL (`aether.api_base_url`), inspecting Identity + Local Worker metadata, and copying the worker launch command.
