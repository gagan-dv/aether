# Peers & GPUs discovery & friendship lifecycle

Operators switch to `Peers & GPUs`, look up other nodes by exact `AETH-XXXX-XXXX`, handle lookup errors and contextual relationship actions, manage incoming/outgoing requests, and unfriend peers via an inline 2-step confirmation backed by PostgreSQL.

## Sub-features

- `peers-nav` switches instantly from `Home` to `Peers & GPUs` with the persistent sidebar intact.
- `peers-lookup-guards` rejects malformed formats, self-ID lookup, and unknown IDs without crashing.
- `peers-send-cancel` sends a friend request from a lookup card (`Send Request` -> `Request Pending`), reveals it inside collapsible `Outgoing Pending`, and cancels it via `Cancel`.
- `peers-accept-reject` receives an incoming request in `Incoming Requests`, rejects or accepts it (`Accept` / `Reject` or lookup `Accept Incoming`), and promotes accepted peers to `Trusted Friends`.
- `peers-unfriend` reveals the inline 2-step `Unfriend` -> `Confirm` / `Cancel` swap and deletes the accepted row cleanly from PostgreSQL.

## How to get to it (user POV)

- From the authenticated shell, select `Peers & GPUs` in the left navigation rail.

## Driving it with aether-ctl

Preconditions:

- Primary operator User A is signed into Electron (`Home` active).
- A second operator User B (`rohan@example.com`, `B_AETHER_ID`, `B_JWT`) exists in `aether_verify_<id>` (created via `api` `POST /api/v1/auth/register`).

- **Navigate to Peers & GPUs.** Choose `Peers & GPUs`:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Peers & GPUs" --exact` and `wait-for ... --role heading --name "Peers & GPUs"`. Heading `Peers & GPUs`, empty `Trusted Friends` (`0`), and empty `Incoming Requests` (`0`) appear.
- **Test lookup validation & unknown ID.** Submit a bad format, self-ID, and unknown valid format:
  Fill `Lookup peer by Aether ID` with `bad-id` and click `Search` -> wait for `Enter a valid Aether ID (format: AETH-XXXX-XXXX).`. Fill with `AETH-2222-2222` (unassigned) and click `Search` -> wait for `No peer found with that Aether ID.`.
- **Look up User B and send request.** Search for User B's exact `B_AETHER_ID`:
  Run `fill ... --role textbox --name "Lookup peer by Aether ID" --value "<B_AETHER_ID>" --exact`, `click ... --role button --name "Search" --exact`, and `wait-for ... --role button --name "Send Request"`. Then `click ... --role button --name "Send Request" --exact` and `wait-for ... --text "Request Pending"`. Expand `Outgoing Pending` by clicking `Outgoing Pending` -> verify User B appears with `Cancel`, capture `snapshot` + `screenshot`, then click `Cancel` to confirm cancellation (`No outgoing pending requests.`).
- **Receive and accept incoming request from User B.** Have User B send a request to User A via `api`:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs api --run <id> --method POST --path /api/v1/friends/requests --token <B_JWT> --json '{"aether_id":"<A_AETHER_ID>"}'`. Refresh (`reload` or switch `Home` -> `Peers & GPUs`) and wait for User B inside `Incoming Requests`. Click `Accept`, wait for User B under `Trusted Friends` (displaying live GPU telemetry if User B's worker is online, or `Worker offline`), verify PostgreSQL row via `db-query --sql "SELECT status FROM friendships"`, and capture `accepted.aria.txt` + `accepted.png`.
- **Inline guarded unfriend.** Click `Unfriend`, cancel once to prove guard (`Cancel`), then click `Unfriend` -> `Confirm`:
  Run `click ... --role button --name "Unfriend" --exact`, `wait-for ... --role button --name "Confirm"`, `click ... --role button --name "Cancel" --exact` (row remains), then click `Unfriend` -> `Confirm` and `wait-for ... --text "No trusted friends yet"`. Run `db-query` confirming `friendships` is empty (`[]`), and save `unfriended.aria.txt` + `unfriended.png`.

## Gotchas

- `Incoming Requests` and `Outgoing Pending` fetch snapshots on mount and after UI actions (there is no WebSocket push yet in Phase 1B). After using `api` on behalf of User B, reload or toggle `Home` -> `Peers & GPUs` to pull the new incoming request cleanly.
- Partial Aether IDs never match by design (`search_peer_by_aether_id` requires exact `AETH-XXXX-XXXX`).
- Keep only one item active per section during baseline scripted tests because `Reject` or `Cancel` labels match globally across visible rows when `--exact` is used alone.
