#!/usr/bin/env bash
set -euo pipefail

DEFAULT_IMAGE="ghcr.io/gagan-dv/aether-trainer:latest"
IMAGE="${AETHER_TRAINER_IMAGE:-$DEFAULT_IMAGE}"
CHECK_ONLY=0
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  cat <<'EOF'
Usage: setup-worker.sh [--check-only] [--image <image-ref>]

Checks or installs Aether Linux GPU worker prerequisites:
  1. NVIDIA GPU driver (nvidia-smi)
  2. Docker Engine and tailscaled (installed without logging in to SaaS Tailscale)
  3. NVIDIA Container Toolkit configured for Docker
  4. Dedicated Python worker virtualenv (docker, httpx, nvidia-ml-py, pydantic-settings)
  5. GHCR trainer image pull

Options:
  --check-only     Inspect prerequisites without installing or pulling anything.
  --image <ref>    Override trainer image (default: AETHER_TRAINER_IMAGE or GHCR latest).
  -h, --help       Show this help message.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check-only)
      CHECK_ONLY=1
      shift
      ;;
    --image)
      if [[ $# -lt 2 ]]; then
        printf '[ERROR] Missing argument for --image\n' >&2
        exit 2
      fi
      IMAGE="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      printf '[ERROR] Unknown option: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! "$IMAGE" =~ ^[a-zA-Z0-9][a-zA-Z0-9._/:@-]{0,255}$ ]]; then
  printf '[ERROR] Invalid trainer image reference: %s\n' "$IMAGE" >&2
  exit 2
fi

log_step() {
  printf '[STEP %s] %s\n' "$1" "$2"
}

log_progress() {
  printf '[PROGRESS %s%%] %s\n' "$1" "$2"
}

MISSING_ITEMS=()

mark_ok() {
  printf '[CHECK_OK] %s\n' "$1"
}

mark_missing() {
  MISSING_ITEMS+=("$1")
  printf '[CHECK_MISSING] %s\n' "$1"
}

require_root_for_install() {
  if [[ "$CHECK_ONLY" -eq 0 && "$(id -u)" -ne 0 ]]; then
    printf '[ERROR] Administrator privileges are required to install prerequisites. Run via pkexec or sudo.\n' >&2
    exit 1
  fi
}

install_apt_prerequisites() {
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y --no-install-recommends ca-certificates curl gnupg lsb-release
}

resolve_worker_dir() {
  if [[ -f "/opt/Aether/resources/worker/agent.py" ]]; then
    printf '%s\n' "/opt/Aether/resources/worker"
    return 0
  fi
  local sibling_worker
  sibling_worker="$(dirname "$SCRIPT_DIR")/worker"
  if [[ -f "${sibling_worker}/agent.py" ]]; then
    printf '%s\n' "$sibling_worker"
    return 0
  fi
  return 1
}

resolve_invoking_user_and_home() {
  INVOKING_USER=""
  INVOKING_HOME="${HOME:-/tmp}"
  if [[ -n "${PKEXEC_UID:-}" ]]; then
    local entry
    entry="$(getent passwd "$PKEXEC_UID" || true)"
    if [[ -n "$entry" ]]; then
      INVOKING_USER="$(printf '%s' "$entry" | cut -d: -f1)"
      INVOKING_HOME="$(printf '%s' "$entry" | cut -d: -f6)"
      return 0
    fi
  fi
  if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]]; then
    local entry
    entry="$(getent passwd "$SUDO_USER" || true)"
    if [[ -n "$entry" ]]; then
      INVOKING_USER="$SUDO_USER"
      INVOKING_HOME="$(printf '%s' "$entry" | cut -d: -f6)"
      return 0
    fi
  fi
}

venv_has_worker_deps() {
  local py="$1"
  [[ -x "$py" ]] && "$py" -c "import docker, httpx, pynvml, pydantic_settings" >/dev/null 2>&1
}

ensure_docker() {
  if command -v docker >/dev/null 2>&1; then
    mark_ok "docker"
  elif [[ "$CHECK_ONLY" -eq 1 ]]; then
    mark_missing "docker"
    return 0
  else
    require_root_for_install
    if ! command -v apt-get >/dev/null 2>&1; then
      printf '[ERROR] Automatic Docker installation currently supports Debian/Ubuntu (apt-get) only.\n' >&2
      exit 1
    fi
    log_progress 22 "Installing Docker Engine..."
    install_apt_prerequisites
    apt-get install -y docker.io
    if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
      systemctl enable --now docker
    fi
    mark_ok "docker"
  fi

  if [[ "$CHECK_ONLY" -eq 0 ]] && command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    if ! docker info >/dev/null 2>&1; then
      systemctl enable --now docker
    fi
  fi

  if docker info >/dev/null 2>&1; then
    mark_ok "docker-daemon"
  else
    mark_missing "docker-daemon"
    if [[ "$CHECK_ONLY" -eq 0 ]]; then
      printf '[ERROR] Docker daemon is not responding after setup.\n' >&2
      exit 1
    fi
  fi
}

ensure_tailscaled() {
  if command -v tailscaled >/dev/null 2>&1; then
    mark_ok "tailscaled"
    return 0
  fi
  if [[ "$CHECK_ONLY" -eq 1 ]]; then
    mark_missing "tailscaled"
    return 0
  fi
  require_root_for_install
  if ! command -v apt-get >/dev/null 2>&1; then
    printf '[ERROR] Automatic tailscaled installation currently supports Debian/Ubuntu (apt-get) only.\n' >&2
    exit 1
  fi
  log_progress 38 "Installing tailscaled (without SaaS login)..."
  install_apt_prerequisites
  if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
  fi
  DISTRO_ID="${ID:-ubuntu}"
  DISTRO_CODENAME="${VERSION_CODENAME:-noble}"
  install -m 0755 -d /usr/share/keyrings
  curl -fsSL "https://pkgs.tailscale.com/stable/${DISTRO_ID}/${DISTRO_CODENAME}.noarmor.gpg" \
    -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  curl -fsSL "https://pkgs.tailscale.com/stable/${DISTRO_ID}/${DISTRO_CODENAME}.tailscale-keyring.list" \
    -o /etc/apt/sources.list.d/tailscale.list
  apt-get update -y
  apt-get install -y tailscale
  if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    systemctl enable --now tailscaled
  fi
  # Never invoke `tailscale up` to SaaS Tailscale automatically; join self-hosted Headscale via join_headscale_mesh().
  mark_ok "tailscaled"
}

join_headscale_mesh() {
  local login_server="${AETHER_MESH_LOGIN_SERVER:-}"
  local auth_key="${AETHER_MESH_AUTHKEY:-}"
  # Immediately drop the raw auth key from the environment so child processes never inherit it.
  unset AETHER_MESH_AUTHKEY

  if [[ -z "$login_server" || -z "$auth_key" ]]; then
    if command -v tailscale >/dev/null 2>&1 && tailscale status >/dev/null 2>&1; then
      mark_ok "tailscale-mesh"
    fi
    unset auth_key
    return 0
  fi

  login_server="${login_server%/}"
  if [[ "$CHECK_ONLY" -eq 1 ]]; then
    unset auth_key
    if command -v tailscale >/dev/null 2>&1 && tailscale status >/dev/null 2>&1; then
      mark_ok "tailscale-mesh"
    else
      mark_missing "tailscale-mesh"
    fi
    return 0
  fi

  if [[ ! "$login_server" =~ ^https?://[a-zA-Z0-9.:-]+(/.*)?$ ]]; then
    unset auth_key
    printf '[ERROR] Invalid AETHER_MESH_LOGIN_SERVER URL.\n' >&2
    exit 1
  fi

  if ! command -v tailscale >/dev/null 2>&1; then
    unset auth_key
    printf '[ERROR] tailscale CLI is unavailable; cannot join mesh.\n' >&2
    exit 1
  fi

  if tailscale status >/dev/null 2>&1; then
    unset auth_key
    mark_ok "tailscale-mesh"
    return 0
  fi

  require_root_for_install
  local short_host
  short_host="$(hostname -s 2>/dev/null || echo node)"
  log_progress 42 "Joining Aether private mesh..."
  local up_output=""
  if ! up_output="$(
    tailscale up \
      --login-server="$login_server" \
      --authkey="$auth_key" \
      --hostname="aether-${short_host}" \
      --accept-dns=false \
      --ssh=false 2>&1
  )"; then
    up_output="${up_output//$auth_key/[REDACTED]}"
    unset auth_key
    printf '[ERROR] Failed to join Headscale mesh: %s\n' "${up_output:-tailscale up failed}" >&2
    exit 1
  fi
  unset auth_key
  mark_ok "tailscale-mesh"
}

has_docker_nvidia_runtime() {
  docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q '"nvidia"'
}

ensure_nvidia_toolkit() {
  if command -v nvidia-ctk >/dev/null 2>&1 && has_docker_nvidia_runtime; then
    mark_ok "nvidia-container-toolkit"
    return 0
  fi
  if [[ "$CHECK_ONLY" -eq 1 ]]; then
    mark_missing "nvidia-container-toolkit"
    return 0
  fi
  require_root_for_install
  if ! command -v apt-get >/dev/null 2>&1; then
    printf '[ERROR] Automatic NVIDIA Container Toolkit installation currently supports Debian/Ubuntu (apt-get) only.\n' >&2
    exit 1
  fi
  if ! command -v nvidia-ctk >/dev/null 2>&1; then
    log_progress 55 "Installing NVIDIA Container Toolkit..."
    install_apt_prerequisites
    install -m 0755 -d /usr/share/keyrings
    curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
      | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
    curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
      | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
      > /etc/apt/sources.list.d/nvidia-container-toolkit.list
    apt-get update -y
    apt-get install -y nvidia-container-toolkit
  fi
  log_progress 65 "Configuring Docker NVIDIA runtime..."
  nvidia-ctk runtime configure --runtime=docker
  if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    systemctl restart docker
  fi
  mark_ok "nvidia-container-toolkit"
}

ensure_worker_venv() {
  resolve_invoking_user_and_home
  local worker_dir=""
  worker_dir="$(resolve_worker_dir || true)"
  local primary_venv=""
  if [[ -n "$worker_dir" ]]; then
    primary_venv="${worker_dir}/.venv"
  else
    primary_venv="/opt/Aether/resources/worker/.venv"
  fi
  local fallback_venv="${INVOKING_HOME}/.local/share/aether/worker-venv"

  if venv_has_worker_deps "${primary_venv}/bin/python" || venv_has_worker_deps "${fallback_venv}/bin/python"; then
    mark_ok "worker-venv"
    return 0
  fi

  if [[ "$CHECK_ONLY" -eq 1 ]]; then
    mark_missing "worker-venv"
    return 0
  fi

  require_root_for_install
  umask 022

  local target_venv="$primary_venv"
  local use_fallback=0
  local target_parent
  target_parent="$(dirname "$primary_venv")"
  if [[ ! -d "$target_parent" || ! -w "$target_parent" ]]; then
    target_venv="$fallback_venv"
    use_fallback=1
    mkdir -p "$(dirname "$target_venv")"
  fi

  if ! command -v python3 >/dev/null 2>&1; then
    if ! command -v apt-get >/dev/null 2>&1; then
      printf '[ERROR] python3 is required to create the Aether worker environment.\n' >&2
      exit 1
    fi
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -y
    apt-get install -y --no-install-recommends python3 python3-venv python3-pip
  elif ! command -v uv >/dev/null 2>&1; then
    if ! python3 -c "import venv, ensurepip" >/dev/null 2>&1; then
      if command -v apt-get >/dev/null 2>&1; then
        log_progress 75 "Installing python3-venv and pip..."
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -y
        apt-get install -y --no-install-recommends python3-venv python3-pip
      else
        printf '[ERROR] python3-venv / ensurepip is missing. Install python3-venv or uv first.\n' >&2
        exit 1
      fi
    fi
  fi

  local req_file=""
  if [[ -n "$worker_dir" && -f "${worker_dir}/requirements.txt" ]]; then
    req_file="${worker_dir}/requirements.txt"
  fi

  log_progress 78 "Creating worker Python virtualenv at ${target_venv}..."
  if command -v uv >/dev/null 2>&1; then
    uv venv --allow-existing "$target_venv"
    if [[ -n "$req_file" ]]; then
      uv pip install --python "${target_venv}/bin/python" -r "$req_file"
    else
      uv pip install --python "${target_venv}/bin/python" \
        "docker>=7.1.0" "httpx>=0.28.1" "nvidia-ml-py>=12.570.86" "pydantic-settings>=2.8.1"
    fi
  else
    python3 -m venv "$target_venv"
    "${target_venv}/bin/python" -m pip install --upgrade pip
    if [[ -n "$req_file" ]]; then
      "${target_venv}/bin/python" -m pip install -r "$req_file"
    else
      "${target_venv}/bin/python" -m pip install \
        "docker>=7.1.0" "httpx>=0.28.1" "nvidia-ml-py>=12.570.86" "pydantic-settings>=2.8.1"
    fi
  fi

  if [[ "$use_fallback" -eq 1 && "$(id -u)" -eq 0 && -n "$INVOKING_USER" ]]; then
    chown -R "${INVOKING_USER}:${INVOKING_USER}" "$(dirname "$target_venv")"
  fi

  if ! venv_has_worker_deps "${target_venv}/bin/python"; then
    printf '[ERROR] Worker virtualenv verification failed (missing docker/httpx/pynvml/pydantic_settings).\n' >&2
    exit 1
  fi
  mark_ok "worker-venv"
}

ensure_trainer_image() {
  if command -v docker >/dev/null 2>&1 && docker image inspect "$IMAGE" >/dev/null 2>&1; then
    mark_ok "trainer-image"
    return 0
  fi
  if [[ "$CHECK_ONLY" -eq 1 ]]; then
    mark_missing "trainer-image"
    return 0
  fi
  require_root_for_install
  log_progress 92 "Pulling trainer image ${IMAGE}..."
  if ! docker pull "$IMAGE"; then
    printf '[ERROR] Failed to pull trainer image %s. Confirm network access and that the GHCR package is published.\n' "$IMAGE" >&2
    exit 1
  fi
  mark_ok "trainer-image"
}

# Step 1: Verify NVIDIA GPU driver
log_step "1/5" "Checking NVIDIA GPU driver..."
log_progress 10 "Checking NVIDIA GPU availability..."
if ! command -v nvidia-smi >/dev/null 2>&1 || ! nvidia-smi >/dev/null 2>&1; then
  printf '[NO_GPU] No NVIDIA GPU or working driver detected (nvidia-smi unavailable). GPU sharing was skipped.\n'
  log_progress 100 "No NVIDIA GPU detected; setup skipped cleanly."
  exit 0
fi
mark_ok "nvidia-smi"
log_progress 15 "NVIDIA GPU detected."

# Step 2: Docker Engine & tailscaled
log_step "2/5" "Checking Docker Engine and tailscaled..."
ensure_docker
ensure_tailscaled
join_headscale_mesh
log_progress 45 "Docker Engine and tailscaled check complete."

# Step 3: NVIDIA Container Toolkit
log_step "3/5" "Configuring NVIDIA Container Toolkit..."
ensure_nvidia_toolkit
log_progress 70 "NVIDIA Container Toolkit check complete."

# Step 4: Dedicated Python worker virtualenv
log_step "4/5" "Setting up Python worker environment..."
ensure_worker_venv
log_progress 85 "Python worker environment check complete."

# Step 5: Trainer image
log_step "5/5" "Checking trainer image ${IMAGE}..."
ensure_trainer_image

if [[ "$CHECK_ONLY" -eq 1 ]]; then
  if [[ "${#MISSING_ITEMS[@]}" -gt 0 ]]; then
    log_progress 100 "Check complete; missing: ${MISSING_ITEMS[*]}"
    exit 0
  fi
  log_progress 100 "Check complete; all GPU worker prerequisites are ready."
  exit 0
fi

log_progress 100 "GPU worker prerequisites are ready."
