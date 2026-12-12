# Settings & Dynamic Control Plane URL

Operators configure the active Control Plane server URL dynamically before login (via the collapsible `Server URL` drawer on `Sign in to Aether`) or while authenticated inside `Settings`, probe `GET /health` round-trip latency, inspect Identity + Local Worker details, and copy a pre-filled `worker/agent.py` launch command.

## Sub-features

- `settings-nav` unlocks `Settings` in the persistent sidebar as a first-class workspace view.
- `settings-health-probe` executes `GET <url>/health` with a 5000ms timeout and displays emerald `Online · <N> ms` or crimson `Unreachable` badges.
- `settings-url-persist-reset` validates and stores custom `http://` or `https://` URLs under `localStorage["aether.api_base_url"]`, signs out cleanly when switching hosts while authenticated, and restores `DEFAULT_API_BASE_URL` on `Reset`.
- `settings-identity-worker` displays `Name`, `Email`, copyable `Aether ID`, and live `Local Worker` status (`hostname` + `advertised_host`, or `Requester Only`).
- `settings-worker-launch` renders the pre-filled command `python agent.py --api-url <active_url> --email <user_email> --advertise-host <your_lan_or_tailscale_ip>` with one-click `Copy`.
- `login-server-url-drawer` exposes a collapsible `Server URL` toggle on `LoginView` so operators can target a remote LAN/Tailscale host before signing in.

## How to get to it (user POV)

- Before signing in, click `Server URL` in the top-right header of `Sign in to Aether`.
- While authenticated, click `Settings` in the left navigation rail.

## Driving it with aether-ctl

Preconditions:

- Isolated stack is healthy (`doctor` reports `"healthy": true`).
- Operator is signed in (or on `Sign in to Aether` when driving `login-server-url-drawer`).

- **Test live Control Plane latency.** Click `Settings` in the sidebar, wait for heading `Settings`, click `Test` (`--exact`), and `wait-for` `"Online ·"`. Capture `settings-online.aria.txt` + `settings-online.png`.
- **Copy Worker Launch command.** Click `Copy` (`--name "Copy worker launch command"`) and `wait-for` `"Copied"`.
- **Verify unreachable & custom host save + reset.** Fill `Server URL` with `http://127.0.0.1:1`, click `Test` (`--exact`), and `wait-for` `"Unreachable"`. Restore a reachable URL (`http://localhost:<apiPort>`) -> verify inline notice `"Switching hosts signs out of the current session."` -> click `Save` -> `wait-for` heading `Sign in to Aether`. Open `Server URL` on `LoginView`, click `Reset`, verify default URL restores, and sign back in.

## Gotchas

- `aether-ctl.mjs` passes `VITE_API_BASE_URL` to Vite, so `DEFAULT_API_BASE_URL` equals the isolated ephemeral API URL during verification runs (`http://127.0.0.1:8000` in standard dev/production defaults).
- Switching hosts via `Save` while logged in calls `api.logout()` before updating `aether.api_base_url`, preventing stale JWT reuse across different servers.
