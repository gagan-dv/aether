#!/usr/bin/env bash
set -euo pipefail

DEFAULT_IMAGE="ghcr.io/gagan-dv/aether-trainer:latest"
IMAGE="${AETHER_TRAINER_IMAGE:-$DEFAULT_IMAGE}"
CHECK_ONLY=0

usage() {
  cat <<'EOF'
Usage: setup-worker.sh [--check-only] [--image <image-ref>]

Checks or installs Aether Linux GPU worker prerequisites:
  1. NVIDIA GPU driver (nvidia-smi)
  2. Docker Engine and tailscaled (installed without logging in to SaaS Tailscale)
  3. NVIDIA Container Toolkit configured for Docker
  4. GHCR trainer image pull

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
    log_progress 25 "Installing Docker Engine..."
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
  log_progress 45 "Installing tailscaled (without SaaS login)..."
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
  # Never invoke `tailscale up` automatically; Aether connects via self-hosted mesh auth keys if configured.
  mark_ok "tailscaled"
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
    log_progress 60 "Installing NVIDIA Container Toolkit..."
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
  log_progress 72 "Configuring Docker NVIDIA runtime..."
  nvidia-ctk runtime configure --runtime=docker
  if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    systemctl restart docker
  fi
  mark_ok "nvidia-container-toolkit"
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
  log_progress 85 "Pulling trainer image ${IMAGE}..."
  if ! docker pull "$IMAGE"; then
    printf '[ERROR] Failed to pull trainer image %s. Confirm network access and that the GHCR package is published.\n' "$IMAGE" >&2
    exit 1
  fi
  mark_ok "trainer-image"
}

# Step 1: Verify NVIDIA GPU driver
log_step "1/4" "Checking NVIDIA GPU driver..."
log_progress 10 "Checking NVIDIA GPU availability..."
if ! command -v nvidia-smi >/dev/null 2>&1 || ! nvidia-smi >/dev/null 2>&1; then
  printf '[NO_GPU] No NVIDIA GPU or working driver detected (nvidia-smi unavailable). GPU sharing was skipped.\n'
  log_progress 100 "No NVIDIA GPU detected; setup skipped cleanly."
  exit 0
fi
mark_ok "nvidia-smi"
log_progress 20 "NVIDIA GPU detected."

# Step 2: Docker Engine & tailscaled
log_step "2/4" "Checking Docker Engine and tailscaled..."
ensure_docker
ensure_tailscaled
log_progress 50 "Docker Engine and tailscaled check complete."

# Step 3: NVIDIA Container Toolkit
log_step "3/4" "Configuring NVIDIA Container Toolkit..."
ensure_nvidia_toolkit
log_progress 78 "NVIDIA Container Toolkit check complete."

# Step 4: Trainer image
log_step "4/4" "Checking trainer image ${IMAGE}..."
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
