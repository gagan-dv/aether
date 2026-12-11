# Registration & Aether ID issuance

New operators register a workstation account to receive a unique human-readable `aether_id` (`AETH-XXXX-XXXX`), copy it cleanly, and continue into the authenticated workspace.

## Sub-features

- `reg-entry` navigates from the initial Login screen to `Register node`.
- `reg-validation` surfaces inline field errors for short names, invalid email, short passwords, and mismatched confirmation.
- `reg-submit` creates the account in PostgreSQL and transitions to `Aether ID Issued`.
- `reg-copy` copies the issued `aether_id` with crisp `Copied` feedback.
- `reg-continue` transitions into the authenticated `Home` shell (`Local Hardware & Peer Mesh`).

## How to get to it (user POV)

- From `Sign in to Aether`, select the `Register node` link button in the footer.

## Driving it with aether-ctl

Preconditions:

- Isolated stack is healthy (`doctor` reports `"healthy": true`) on the default `Sign in to Aether` screen.
- No user with email `aarav@example.com` exists in `aether_verify_<id>`.

- **Open Register screen.** Choose `Register node`. Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Register node" --exact` and `node .agents/skills/verify-aether/scripts/aether-ctl.mjs wait-for --run <id> --role heading --name "Register node"`. The heading `Register node` and inputs `Full name`, `Email`, `Password`, `Confirm password` appear.
- **Check inline validation.** Trigger a mismatch first by entering `Aarav` into `Full name`, `aarav@example.com` into `Email`, `password123` into `Password`, and `wrong` into `Confirm password`, then click `Create Node Account`:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs fill --run <id> --role textbox --name "Full name" --value "Aarav" --exact`, `fill ... --name "Email" --value "aarav@example.com" --exact`, `fill ... --name "Password" --value "password123" --exact`, `fill ... --name "Confirm password" --value "wrong" --exact`, then `click ... --role button --name "Create Node Account" --exact` and `wait-for ... --text "Passwords do not match."`. Inline validation blocks submission and alerts `Passwords do not match.`.
- **Submit valid registration.** Replace `Confirm password` with `password123` and submit:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs fill --run <id> --role textbox --name "Confirm password" --value "password123" --exact`, `node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Create Node Account" --exact`, and `node .agents/skills/verify-aether/scripts/aether-ctl.mjs wait-for --run <id> --role heading --name "Aether ID Issued"`. The confirmation screen renders `Aether ID Issued`, `Node Ready`, a generated `AETH-XXXX-XXXX` code, and `Continue to Home`.
- **Verify copy and issuance evidence.** Click the copy control and capture the confirmation state before leaving it:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Copy Aether ID"`, `node .agents/skills/verify-aether/scripts/aether-ctl.mjs wait-for --run <id> --text "Copied"`, `node .agents/skills/verify-aether/scripts/aether-ctl.mjs snapshot --run <id> --path /tmp/aether-verify-<id>/evidence/registration/issued.aria.txt`, and `node .agents/skills/verify-aether/scripts/aether-ctl.mjs screenshot --run <id> --path /tmp/aether-verify-<id>/evidence/registration/issued.png`. Wait for `Copied` immediately because the label reverts after 1.8s.
- **Verify PostgreSQL row and enter Home.** Inspect `users` and continue to Home:
  Run `node .agents/skills/verify-aether/scripts/aether-ctl.mjs db-query --run <id> --sql "SELECT name, email, aether_id FROM users WHERE email = 'aarav@example.com'"`, `node .agents/skills/verify-aether/scripts/aether-ctl.mjs click --run <id> --role button --name "Continue to Home" --exact`, and `node .agents/skills/verify-aether/scripts/aether-ctl.mjs wait-for --run <id> --role region --name "Local GPU provider status and kill-switch"`. Capture `home.aria.txt` and `home.png`. The DB row matches the issued `aether_id`, and `Home` displays the operator name, `aether_id` pill in the sidebar, and hydrated GPU interlock panel.

## Gotchas

- FastAPI uses Pydantic `EmailStr` (`email-validator`), which rejects reserved special-use TLDs such as `.local` with HTTP 422 on `email`. Use an RFC-valid test domain such as `@example.com`.
- `CopyIdControl` sets `aria-label="Copy Aether ID AETH-..."` (and `"Copied AETH-..."` after copying), which overrides the visible `<span>` text in Chromium's AX tree. Match the button with substring `--name "Copy Aether ID"` rather than `"Copy ID"` or `--exact`.
