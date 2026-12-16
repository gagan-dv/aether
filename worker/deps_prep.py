"""Stage-1 CPU-only pip wheel resolver/installer mounted read-only into Aether containers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

# Single source of truth shared with worker/deps_staging.py.
WHEEL_ERROR_MARKERS: tuple[str, ...] = (
    "only-binary",
    "no matching distribution found",
    "could not find a version that satisfies",
)


def build_pip_dry_run_cmd(
    req_path: str,
    *,
    wheel_dir: str,
    offline: bool,
    report_path: str = "/tmp/pip-report.json",
) -> list[str]:
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--dry-run",
        "--quiet",
        "--report",
        report_path,
        "--break-system-packages",
        "--disable-pip-version-check",
        "--only-binary=:all:",
    ]
    if offline:
        cmd.extend(["--no-index", "--find-links", wheel_dir])
    cmd.extend(["-r", req_path])
    return cmd


def extract_pins(report_path: str = "/tmp/pip-report.json") -> list[str]:
    with open(report_path, encoding="utf-8") as handle:
        report: dict[str, Any] = json.load(handle)
    return [
        f"{item['metadata']['name']}=={item['metadata']['version']}"
        for item in report.get("install", [])
        if isinstance(item, dict) and isinstance(item.get("metadata"), dict)
    ]


def has_wheel_error_marker(message: str) -> bool:
    lower = message.lower()
    return any(marker in lower for marker in WHEEL_ERROR_MARKERS)


def _print_failure(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
    if has_wheel_error_marker(message):
        print(
            "AETHER_HINT: Package lacks a compatible binary wheel (.whl) under --only-binary=:all:.",
            file=sys.stderr,
            flush=True,
        )


def run_deps_prep(
    req_path: str,
    *,
    cache_root: str | None = None,
    target_dir: str = "/workspace/deps",
    report_path: str = "/tmp/pip-report.json",
    resolved_path: str = "/tmp/resolved-requirements.txt",
) -> int:
    resolved_cache = cache_root or os.environ.get("PIP_CACHE_DIR", "/pip-cache")
    wheel_dir = os.path.join(resolved_cache, "wheels")
    os.makedirs(wheel_dir, exist_ok=True)

    dry = subprocess.run(
        build_pip_dry_run_cmd(req_path, wheel_dir=wheel_dir, offline=True, report_path=report_path),
        capture_output=True,
        text=True,
    )
    offline_hit = dry.returncode == 0
    if not offline_hit:
        dry = subprocess.run(
            build_pip_dry_run_cmd(req_path, wheel_dir=wheel_dir, offline=False, report_path=report_path),
            capture_output=True,
            text=True,
        )
        if dry.returncode != 0:
            _print_failure((dry.stderr or dry.stdout or "pip dependency resolution failed").strip())
            return dry.returncode

    pins = extract_pins(report_path)
    if not pins:
        print("[deps] All requirements already satisfied by base trainer image.", flush=True)
        return 0

    with open(resolved_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(pins) + "\n")

    if offline_hit:
        print(
            f"[deps] Cache hit: installing {len(pins)} wheel(s) offline: {', '.join(pins)}",
            flush=True,
        )
    else:
        print(
            f"[deps] Downloading {len(pins)} wheel(s) into cache: {', '.join(pins)}",
            flush=True,
        )
        download = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--disable-pip-version-check",
                "--only-binary=:all:",
                "--no-deps",
                "--find-links",
                wheel_dir,
                "--wheel-dir",
                wheel_dir,
                "-r",
                resolved_path,
            ],
            capture_output=True,
            text=True,
        )
        if download.returncode != 0:
            _print_failure((download.stderr or download.stdout or "pip wheel download failed").strip())
            return download.returncode

    install = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-index",
            "--find-links",
            wheel_dir,
            "--disable-pip-version-check",
            "--only-binary=:all:",
            "--no-deps",
            "--target",
            target_dir,
            "-r",
            resolved_path,
        ],
        check=False,
    )
    return install.returncode


def main(argv: list[str]) -> int:
    if len(argv) < 2 or not argv[1].strip():
        print("Usage: python deps_prep.py <requirements_path>", file=sys.stderr, flush=True)
        return 2
    return run_deps_prep(argv[1])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
