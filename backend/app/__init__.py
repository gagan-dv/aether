"""Aether FastAPI control plane package."""

from importlib.util import find_spec
from pathlib import Path
import sys

# Ensure repo-root `shared/` is importable during local runs from `backend/`
# (in Docker and CI, `shared/` sits directly on PYTHONPATH).
if find_spec("shared") is None:
    _repo_root = Path(__file__).resolve().parents[2]
    if (_repo_root / "shared" / "aether_policy.py").is_file() and str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
