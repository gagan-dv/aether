"""Optional Tailscale/Headscale mesh daemon lifecycle (kernel TUN only)."""

from __future__ import annotations

from importlib.util import find_spec
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

if find_spec("shared") is None:
    _repo_root = Path(__file__).resolve().parents[1]
    if (_repo_root / "shared" / "aether_policy.py").is_file() and str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))

from shared.aether_policy import TAILSCALE_IPV4_NET  # noqa: E402

logger = logging.getLogger("aether.worker.mesh")

KERNEL_TUN_NAME = "tailscale0"
_SAFE_HOSTNAME_RE = re.compile(r"[^a-z0-9-]+")
DEFAULT_MESH_BASE_DIR = Path.home() / ".local" / "share" / "aether" / "mesh"


class _MeshStartError(RuntimeError):
    """Internal startup error triggering single-path teardown in start()."""


def sanitize_mesh_hostname(worker_id: str) -> str:
    """Build a valid RFC-1123 Tailscale hostname prefixed with `aether-` (<= 63 chars)."""
    cleaned = _SAFE_HOSTNAME_RE.sub("-", worker_id.strip().lower()).strip("-")
    suffix = (cleaned or "worker")[:55].rstrip("-")
    return f"aether-{suffix}"


def has_tun_device(device_path: Path = Path("/dev/net/tun")) -> bool:
    """Return True when /dev/net/tun exists and is readable/writable by the current process."""
    return device_path.exists() and os.access(device_path, os.R_OK | os.W_OK)


def resolve_mesh_runtime(
    bin_dir: str | Path | None = None,
    tun: str | None = None,
) -> tuple[str, str, str] | None:
    """Return `(tailscaled_bin, tailscale_bin, tun_name)` iff binaries and kernel TUN are usable."""
    binaries = resolve_mesh_binaries(bin_dir)
    if binaries is None:
        return None
    explicit = (tun if tun is not None else os.environ.get("AETHER_MESH_TUN", "")).strip()
    tun_name = explicit or KERNEL_TUN_NAME
    if tun_name == "userspace-networking" or not has_tun_device():
        return None
    return binaries[0], binaries[1], tun_name


def is_mesh_capable(
    bin_dir: str | Path | None = None,
    tun: str | None = None,
) -> bool:
    """Return True only when Tailscale binaries exist and a kernel TUN device is usable."""
    return resolve_mesh_runtime(bin_dir, tun) is not None


def resolve_mesh_binaries(bin_dir: str | Path | None = None) -> tuple[str, str] | None:
    """Locate `tailscaled` and `tailscale` executables in `bin_dir` / `AETHER_MESH_BIN_DIR` or `PATH`."""
    search_dir = bin_dir if bin_dir is not None else os.environ.get("AETHER_MESH_BIN_DIR")
    if search_dir:
        candidate_dir = Path(search_dir).expanduser()
        tailscaled_path = candidate_dir / "tailscaled"
        tailscale_path = candidate_dir / "tailscale"
        if (
            tailscaled_path.is_file()
            and os.access(tailscaled_path, os.X_OK)
            and tailscale_path.is_file()
            and os.access(tailscale_path, os.X_OK)
        ):
            return str(tailscaled_path), str(tailscale_path)

    which_daemon = shutil.which("tailscaled")
    which_cli = shutil.which("tailscale")
    if which_daemon and which_cli:
        return which_daemon, which_cli
    return None


def build_tailscaled_cmd(
    tailscaled_bin: str,
    *,
    state_dir: Path,
    socket_path: Path,
    tun: str = KERNEL_TUN_NAME,
) -> list[str]:
    """Build `tailscaled` command line using kernel TUN (`tailscale0`)."""
    return [
        tailscaled_bin,
        f"--tun={tun}",
        f"--statedir={state_dir}",
        f"--socket={socket_path}",
    ]


def build_tailscale_up_cmd(
    tailscale_bin: str,
    *,
    socket_path: Path,
    login_server: str,
    auth_key_file: Path,
    worker_id: str,
) -> list[str]:
    """Build `tailscale up` command reading the ephemeral authkey from a 0o600 file."""
    return [
        tailscale_bin,
        f"--socket={socket_path}",
        "up",
        f"--login-server={login_server.strip().rstrip('/')}",
        f"--authkey=file:{auth_key_file}",
        f"--hostname={sanitize_mesh_hostname(worker_id)}",
    ]


def build_tailscale_ip_cmd(tailscale_bin: str, *, socket_path: Path) -> list[str]:
    """Build `tailscale ip -4` command reading the assigned mesh IPv4 address."""
    return [tailscale_bin, f"--socket={socket_path}", "ip", "-4"]


def parse_mesh_ipv4(stdout: str) -> str | None:
    """Parse an assigned Tailscale/Headscale IPv4 address (100.64.0.0/10) from CLI stdout."""
    for raw_line in stdout.splitlines():
        candidate = raw_line.strip()
        if not candidate:
            continue
        try:
            addr = ipaddress.ip_address(candidate)
        except ValueError:
            continue
        if addr.version == 4 and addr in TAILSCALE_IPV4_NET:
            return str(addr)
    return None


def is_tailscale_ipv4(host: str | None) -> bool:
    """Return True when host is a valid IPv4 address inside Tailscale's 100.64.0.0/10 range."""
    raw = (host or "").strip()
    if not raw:
        return False
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return False
    return addr.version == 4 and addr in TAILSCALE_IPV4_NET


def detect_active_tailscale_ipv4() -> str | None:
    """Return an active 100.64.0.0/10 IPv4 from system `tailscale ip -4` or a `tailscale*` interface."""
    tailscale_bin = shutil.which("tailscale")
    if tailscale_bin:
        try:
            proc = subprocess.run(
                [tailscale_bin, "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if proc.returncode == 0:
                parsed = parse_mesh_ipv4(proc.stdout)
                if parsed is not None:
                    return parsed
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        ip_proc = subprocess.run(
            ["ip", "-j", "addr", "show"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if ip_proc.returncode != 0 or not ip_proc.stdout:
        return None
    try:
        payload = json.loads(ip_proc.stdout)
    except ValueError:
        return None
    if not isinstance(payload, list):
        return None
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        ifname = str(entry.get("ifname") or "").strip().lower()
        if not ifname.startswith("tailscale"):
            continue
        addr_info = entry.get("addr_info")
        if not isinstance(addr_info, list):
            continue
        for item in addr_info:
            if not isinstance(item, dict):
                continue
            local_ip = str(item.get("local") or "").strip()
            if is_tailscale_ipv4(local_ip):
                return local_ip
    return None


def _write_secret_key_file(runtime_dir: Path, auth_key: str) -> Path:
    """Write an ephemeral authkey to a private 0o600 file inside runtime_dir."""
    fd, raw_path = tempfile.mkstemp(prefix=".authkey-", dir=str(runtime_dir))
    key_path = Path(raw_path)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(auth_key)
    except Exception:
        key_path.unlink(missing_ok=True)
        raise
    return key_path


class MeshManager:
    """Manages an optional kernel-TUN `tailscaled` subprocess."""

    def __init__(
        self,
        *,
        bin_dir: str | Path | None = None,
        tun: str | None = None,
        base_dir: Path | None = None,
        socket_wait_seconds: float = 5.0,
        up_timeout_seconds: float = 20.0,
        ip_wait_seconds: float = 10.0,
    ) -> None:
        self.bin_dir = bin_dir
        self.configured_tun = tun
        self.base_dir = base_dir or DEFAULT_MESH_BASE_DIR
        self.socket_wait_seconds = socket_wait_seconds
        self.up_timeout_seconds = up_timeout_seconds
        self.ip_wait_seconds = ip_wait_seconds
        self._proc: subprocess.Popen[bytes] | None = None
        self._socket_path: Path | None = None
        self._mesh_ip: str | None = None

    @property
    def mesh_ip(self) -> str | None:
        return self._mesh_ip

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _prepare_runtime_dir(self, safe_id: str) -> tuple[Path, Path, Path]:
        runtime_dir = self.base_dir / safe_id
        state_dir = runtime_dir / "state"
        socket_path = runtime_dir / "tailscaled.sock"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        state_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(runtime_dir, 0o700)
        os.chmod(state_dir, 0o700)
        socket_path.unlink(missing_ok=True)
        return runtime_dir, state_dir, socket_path

    def _wait_for_socket(self, proc: subprocess.Popen[bytes], socket_path: Path) -> None:
        deadline = time.monotonic() + self.socket_wait_seconds
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise _MeshStartError(f"tailscaled exited early with code {proc.returncode}.")
            if socket_path.exists():
                return
            time.sleep(0.1)
        raise _MeshStartError(f"Timed out waiting for tailscaled socket at {socket_path}.")

    def _run_tailscale_up(
        self,
        tailscale_bin: str,
        *,
        runtime_dir: Path,
        socket_path: Path,
        login_server: str,
        auth_key: str,
        worker_id: str,
    ) -> None:
        key_file = _write_secret_key_file(runtime_dir, auth_key)
        try:
            up_cmd = build_tailscale_up_cmd(
                tailscale_bin,
                socket_path=socket_path,
                login_server=login_server,
                auth_key_file=key_file,
                worker_id=worker_id,
            )
            up_proc = subprocess.run(
                up_cmd,
                capture_output=True,
                text=True,
                timeout=self.up_timeout_seconds,
                check=False,
            )
        finally:
            key_file.unlink(missing_ok=True)

        if up_proc.returncode != 0:
            detail = (up_proc.stderr or up_proc.stdout or "tailscale up failed").strip()
            raise _MeshStartError(f"Failed to join Headscale mesh: {detail}")

    def _wait_for_mesh_ip(
        self,
        proc: subprocess.Popen[bytes],
        tailscale_bin: str,
        socket_path: Path,
    ) -> str:
        ip_cmd = build_tailscale_ip_cmd(tailscale_bin, socket_path=socket_path)
        deadline = time.monotonic() + self.ip_wait_seconds
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise _MeshStartError("tailscaled exited before assigning mesh IP.")
            ip_proc = subprocess.run(
                ip_cmd,
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            mesh_ip = parse_mesh_ipv4(ip_proc.stdout)
            if mesh_ip is not None:
                return mesh_ip
            time.sleep(0.25)
        raise _MeshStartError("Joined Headscale, but did not receive a 100.64.0.0/10 IPv4 address.")

    def start(
        self,
        *,
        worker_id: str,
        login_server: str | None,
        auth_key: str | None,
    ) -> str | None:
        """Start `tailscaled`, join Headscale, and return the assigned 100.64.x.y IP."""
        clean_server = (login_server or "").strip().rstrip("/")
        clean_key = (auth_key or "").strip()
        if not clean_server or not clean_key:
            return None

        runtime = resolve_mesh_runtime(self.bin_dir, self.configured_tun)
        if runtime is None:
            logger.info(
                "Skipping Headscale mesh startup: tailscaled/tailscale binaries or kernel /dev/net/tun "
                "are unavailable (continuing without mesh)."
            )
            return None

        tailscaled_bin, tailscale_bin, tun_mode = runtime
        safe_id = sanitize_mesh_hostname(worker_id)

        self.stop()
        try:
            runtime_dir, state_dir, socket_path = self._prepare_runtime_dir(safe_id)
            self._socket_path = socket_path

            daemon_cmd = build_tailscaled_cmd(
                tailscaled_bin,
                state_dir=state_dir,
                socket_path=socket_path,
                tun=tun_mode,
            )
            proc = subprocess.Popen(
                daemon_cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._proc = proc
            self._wait_for_socket(proc, socket_path)
            self._run_tailscale_up(
                tailscale_bin,
                runtime_dir=runtime_dir,
                socket_path=socket_path,
                login_server=clean_server,
                auth_key=clean_key,
                worker_id=worker_id,
            )
            mesh_ip = self._wait_for_mesh_ip(proc, tailscale_bin, socket_path)
            self._mesh_ip = mesh_ip
            logger.info("Joined Headscale mesh as %s (%s, tun=%s).", safe_id, mesh_ip, tun_mode)
            return mesh_ip
        except (_MeshStartError, OSError, subprocess.SubprocessError) as exc:
            logger.warning("Mesh startup aborted: %s", exc)
            self.stop()
            return None

    def stop(self) -> None:
        """Terminate `tailscaled` cleanly and remove its control socket."""
        proc = self._proc
        socket_path = self._socket_path
        self._proc = None
        self._socket_path = None
        self._mesh_ip = None

        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    pass

        if socket_path is not None:
            try:
                socket_path.unlink(missing_ok=True)
            except OSError:
                pass

    def __enter__(self) -> "MeshManager":
        return self

    def __exit__(self, *_args: object) -> None:
        self.stop()
