from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from agent import parse_args
from config import (
    DEFAULT_LOCAL_TRAINER_IMAGE,
    DEFAULT_TRAINER_IMAGE,
    pull_image_if_allowed,
    resolve_trainer_image,
    should_pull_trainer_image,
)
from runner import RunnerError


def test_resolve_trainer_image_defaults_to_ghcr_and_supports_explicit_local() -> None:
    assert resolve_trainer_image(env={}) == DEFAULT_TRAINER_IMAGE
    assert DEFAULT_TRAINER_IMAGE == "ghcr.io/gagan-dv/aether-trainer:latest"
    assert resolve_trainer_image(env={"AETHER_TRAINER_IMAGE": "   "}) == DEFAULT_TRAINER_IMAGE
    assert resolve_trainer_image(env={"AETHER_TRAINER_IMAGE": "local"}) == DEFAULT_LOCAL_TRAINER_IMAGE
    assert resolve_trainer_image("local") == DEFAULT_LOCAL_TRAINER_IMAGE
    assert (
        resolve_trainer_image(env={"AETHER_TRAINER_IMAGE": "ghcr.io/acme/custom:v1"})
        == "ghcr.io/acme/custom:v1"
    )


def test_should_pull_trainer_image_respects_registry_and_override_env() -> None:
    assert should_pull_trainer_image(DEFAULT_TRAINER_IMAGE, env={}) is True
    assert should_pull_trainer_image("localhost:5000/aether-trainer:dev", env={}) is True
    assert should_pull_trainer_image(DEFAULT_LOCAL_TRAINER_IMAGE, env={}) is False
    assert (
        should_pull_trainer_image(DEFAULT_TRAINER_IMAGE, env={"AETHER_TRAINER_PULL": "false"})
        is False
    )
    assert (
        should_pull_trainer_image(DEFAULT_LOCAL_TRAINER_IMAGE, env={"AETHER_TRAINER_PULL": "1"})
        is True
    )


def test_pull_image_if_allowed_pulls_ghcr_and_rejects_local_fallback() -> None:
    client = MagicMock()
    pull_image_if_allowed(
        client,
        DEFAULT_TRAINER_IMAGE,
        error_factory=RunnerError,
        env={},
    )
    client.images.pull.assert_called_once_with(DEFAULT_TRAINER_IMAGE)

    local_client = MagicMock()
    with pytest.raises(RunnerError, match="not present locally"):
        pull_image_if_allowed(
            local_client,
            DEFAULT_LOCAL_TRAINER_IMAGE,
            error_factory=RunnerError,
            env={},
        )
    local_client.images.pull.assert_not_called()


def test_parse_args_uses_aether_trainer_image_env_and_cli_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AETHER_TRAINER_IMAGE", "ghcr.io/example/trainer:sha-abc")
    cfg = parse_args(["--api-url", "https://api.example.com", "--no-jobs"])
    assert cfg.runner_config.image == "ghcr.io/example/trainer:sha-abc"

    local_cfg = parse_args(["--api-url", "https://api.example.com", "--trainer-image", "local"])
    assert local_cfg.runner_config.image == DEFAULT_LOCAL_TRAINER_IMAGE
