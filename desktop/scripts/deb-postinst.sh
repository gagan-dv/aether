#!/usr/bin/env bash
set -e

if command -v groupadd >/dev/null 2>&1; then
  groupadd -f docker || true
fi

TARGET_USER="${SUDO_USER:-}"
if [[ -z "$TARGET_USER" && -n "${PKEXEC_UID:-}" ]]; then
  TARGET_USER="$(getent passwd "$PKEXEC_UID" 2>/dev/null | cut -d: -f1 || true)"
fi

if [[ -n "$TARGET_USER" && "$TARGET_USER" != "root" ]] && id "$TARGET_USER" >/dev/null 2>&1; then
  if ! id -nG "$TARGET_USER" 2>/dev/null | tr ' ' '\n' | grep -qx 'docker'; then
    if command -v usermod >/dev/null 2>&1; then
      usermod -aG docker "$TARGET_USER" || true
      printf 'Aether: Docker permissions configured for %s. Please log out and log back in once before launching Aether from the app menu (or run `sg docker -c aether` right now).\n' "$TARGET_USER"
    fi
  fi
fi

if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
  if systemctl list-unit-files docker.service >/dev/null 2>&1; then
    systemctl enable --now docker || true
  fi
fi

chmod 4755 /opt/Aether/chrome-sandbox || true
ln -sf /opt/Aether/aether-desktop /usr/local/bin/aether-desktop || true

exit 0
