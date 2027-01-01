"""Shared worker image defaults and registry pull policy helpers."""

from __future__ import annotations

from collections.abc import Mapping
import logging
import os

from docker.errors import APIError, DockerException, ImageNotFound
from requests.exceptions import RequestException

logger = logging.getLogger("aether.worker.config")

DEFAULT_LOCAL_TRAINER_IMAGE = "aether-trainer:latest"
DEFAULT_TRAINER_IMAGE = "ghcr.io/gagan-dv/aether-trainer:latest"
TRAINER_IMAGE_ENV = "AETHER_TRAINER_IMAGE"
TRAINER_PULL_ENV = "AETHER_TRAINER_PULL"
_FALSY_VALUES = frozenset({"0", "false", "no", "off"})
_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})


def resolve_trainer_image(
    configured_image: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve trainer image from explicit arg or AETHER_TRAINER_IMAGE, defaulting to GHCR.

    Pass ``"local"`` explicitly to select the local ``aether-trainer:latest`` build.
    """
    source_env = os.environ if env is None else env
    raw = configured_image if configured_image is not None else source_env.get(TRAINER_IMAGE_ENV)
    cleaned = (raw or "").strip()
    if not cleaned:
        return DEFAULT_TRAINER_IMAGE
    if cleaned.lower() == "local":
        return DEFAULT_LOCAL_TRAINER_IMAGE
    return cleaned


def should_pull_trainer_image(
    image: str,
    *,
    allow_pull: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True when missing trainer images should be pulled from a container registry."""
    if allow_pull is not None:
        return allow_pull
    source_env = os.environ if env is None else env
    raw_flag = (source_env.get(TRAINER_PULL_ENV) or "").strip().lower()
    if raw_flag in _FALSY_VALUES:
        return False
    if raw_flag in _TRUTHY_VALUES:
        return True
    cleaned = image.strip()
    if not cleaned or cleaned == DEFAULT_LOCAL_TRAINER_IMAGE:
        return False
    first_segment = cleaned.split("/", 1)[0]
    return "/" in cleaned and ("." in first_segment or ":" in first_segment or first_segment == "localhost")


def pull_image_if_allowed(
    docker_client,
    image: str,
    *,
    error_factory,
    allow_pull: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    """Pull a missing registry-hosted trainer image once, raising error_factory on failure."""
    if not should_pull_trainer_image(image, allow_pull=allow_pull, env=env):
        raise error_factory(
            f"Trainer image '{image}' is not present locally. "
            "Run scripts/setup-worker.sh or build worker/Dockerfile.trainer."
        )
    logger.info("Trainer image '%s' missing locally; pulling from registry...", image)
    try:
        docker_client.images.pull(image)
    except (ImageNotFound, APIError, DockerException, RequestException, OSError) as exc:
        raise error_factory(
            f"Failed to pull trainer image '{image}': {exc}"
        ) from exc
