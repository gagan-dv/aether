# Authentication, session restore & logout

Registered operators sign in with email and password, receive clear error messages on invalid credentials, stay signed in across reloads via Bearer JWT (`GET /api/v1/auth/me`), and revoke their token server-side on logout.

## Sub-features

- `auth-invalid` displays `Invalid email or password.` for mismatched credentials.
- `auth-login` signs in a registered user and opens `Local Hardware & Peer Mesh`.
- `auth-session-restore` restores the active session across `Page.reload` via `GET /api/v1/auth/me`.
- `auth-logout` revokes the JWT `jti` in `revoked_tokens`, clears local storage, and returns to `Sign in to Aether`.

## How to get to it (user POV)

- Launch the app unauthenticated to land on `Sign in to Aether`, or choose `Sign in` from the footer on `Register node`.
- Choose `Logout` in the bottom of the authenticated sidebar to sign out.

## Driving it with aether-ctl

Preconditions:

- Isolated stack is healthy (`doctor` reports `"healthy": true`) on `Sign in to Aether`.
- Account `aarav@example.com` with password `password123` exists in `aether_verify_<id>` (either via `registration-and-id` + `Logout`, or seeded via `api` `/api/v1/auth/register`).

- **Reject bad credentials.** Enter wrong password and submit:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs fill --run <id> --role textbox --name "Email" --value "aarav@example.com" --exact`, `fill ... --name "Password" --value "wrong-pass" --exact`, `click ... --role button --name "Sign in" --exact`, and `wait-for ... --text "Invalid email or password."`. Capture `/tmp/aether-verify-<id>/evidence/auth/invalid-login.aria.txt`. The screen stays on `Sign in to Aether` with the alert message visible.
- **Sign in with valid credentials.** Enter `password123` and submit:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs fill --run <id> --role textbox --name "Password" --value "password123" --exact`, `click ... --role button --name "Sign in" --exact`, and `wait-for ... --role region --name "Local GPU provider status and kill-switch"`. The authenticated shell opens with `Home` active and hydrated.
- **Prove session persistence across reload.** Reload the Electron page:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs reload --run <id>` and `node .agents/skills/verify-aether/scripts/aether-ctl.mjs wait-for --run <id> --role region --name "Local GPU provider status and kill-switch"`. Capture `snapshot` and `screenshot` at `/tmp/aether-verify-<id>/evidence/auth/restored-home.*`. `GET /api/v1/auth/me` validates the stored token and returns directly to `Home` without showing `Sign in to Aether`.
- **Logout and verify server-side token revocation.** Click `Logout` and inspect PostgreSQL:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Logout" --exact`, `wait-for ... --role heading --name "Sign in to Aether"`, `db-query --run <id> --sql "SELECT jti, expires_at FROM revoked_tokens ORDER BY expires_at DESC LIMIT 5"`, `snapshot ... --path /tmp/aether-verify-<id>/evidence/auth/logged-out.aria.txt`, and `screenshot ... --path /tmp/aether-verify-<id>/evidence/auth/logged-out.png`. Both the UI return to Login and a new row in `revoked_tokens` are confirmed.

## Gotchas

- `LoginView` does not have a demo quick-fill button (`Fill demo node` was removed); an account must exist in `aether_verify_<id>` before `Sign in` succeeds.
- Clicking `Logout` also reloads cleanly into `Sign in to Aether` because local storage token `aether.desktop.token.v1` is cleared before `POST /api/v1/auth/logout` finishes.
- `Password` has accessible role `textbox` in Chromium's AX tree even though its DOM `type="password"`.
