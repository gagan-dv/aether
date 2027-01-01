"""Unit and loopback integration tests for P2P mesh bundle/artifact transfers."""

from __future__ import annotations

import hashlib
from pathlib import Path
import time
import zipfile

import httpx
import pytest

from api_client import (
    download_and_verify_archive,
    parse_claimed_job,
    upload_artifact_to_peer,
)
from mesh_transfer import (
    HEADER_ARTIFACT_NAME,
    HEADER_SHA256,
    HEADER_TRANSFER_TOKEN,
    MeshTransferServer,
    validate_mesh_bind_host,
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_sample_zip(path: Path) -> tuple[bytes, str]:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("train.py", "print('hello p2p', flush=True)\n")
    raw = path.read_bytes()
    return raw, _sha256_bytes(raw)


def test_validate_mesh_bind_host_rejects_unspecified_and_non_mesh() -> None:
    assert validate_mesh_bind_host("100.64.0.12") == "100.64.0.12"
    assert validate_mesh_bind_host("100.127.255.254") == "100.127.255.254"
    assert validate_mesh_bind_host("127.0.0.1", allow_loopback_for_tests=True) == "127.0.0.1"

    for bad in ("0.0.0.0", "::", "192.168.1.5", "10.0.0.2", "8.8.8.8", "localhost", ""):
        with pytest.raises(ValueError):
            validate_mesh_bind_host(bad, allow_loopback_for_tests=False)

    with pytest.raises(ValueError):
        validate_mesh_bind_host("0.0.0.0", allow_loopback_for_tests=True)


def test_p2p_bundle_download_and_hash_verification(tmp_path: Path) -> None:
    bundle_path = tmp_path / "bundle.zip"
    raw_zip, zip_sha = _make_sample_zip(bundle_path)
    output_dir = tmp_path / "output"
    dl_target = tmp_path / "downloaded.zip"
    job_id = "job-p2p-1"
    token = "secret-transfer-token-123"

    with MeshTransferServer("127.0.0.1", 0, allow_loopback_for_tests=True) as srv:
        srv.register_job(
            job_id=job_id,
            transfer_token=token,
            bundle_path=bundle_path,
            expected_bundle_sha256=zip_sha,
            output_dir=output_dir,
        )

        # Valid download + hash check succeeds
        bundle_url = f"{srv.transfer_base_url}/transfer/{job_id}/bundle"
        download_and_verify_archive(
            bundle_url,
            zip_sha,
            dl_target,
            transfer_token=token,
        )
        assert dl_target.read_bytes() == raw_zip

        # Missing or invalid token returns 401
        assert httpx.get(bundle_url, timeout=5.0).status_code == 401
        assert (
            httpx.get(
                bundle_url,
                headers={"Authorization": "Bearer wrong-token"},
                timeout=5.0,
            ).status_code
            == 401
        )
        assert (
            httpx.get(
                bundle_url,
                headers={HEADER_TRANSFER_TOKEN: "wrong-token"},
                timeout=5.0,
            ).status_code
            == 401
        )

        # Hash mismatch raises ValueError and deletes partial/corrupt file
        bad_target = tmp_path / "bad.zip"
        with pytest.raises(ValueError, match="SHA-256 mismatch"):
            download_and_verify_archive(
                bundle_url,
                "0" * 64,
                bad_target,
                transfer_token=token,
            )
        assert not bad_target.exists()


def test_p2p_expired_token_returns_401(tmp_path: Path) -> None:
    bundle_path = tmp_path / "bundle.zip"
    _, zip_sha = _make_sample_zip(bundle_path)
    with MeshTransferServer("127.0.0.1", 0, allow_loopback_for_tests=True) as srv:
        srv.register_job(
            job_id="job-exp",
            transfer_token="tok-exp",
            bundle_path=bundle_path,
            expected_bundle_sha256=zip_sha,
            output_dir=tmp_path / "out",
            ttl_seconds=0.05,
        )
        time.sleep(0.08)
        resp = httpx.get(
            f"{srv.transfer_base_url}/transfer/job-exp/bundle",
            headers={"Authorization": "Bearer tok-exp"},
            timeout=5.0,
        )
        assert resp.status_code == 401


def test_p2p_artifact_upload_hash_mismatch_and_path_traversal(tmp_path: Path) -> None:
    bundle_path = tmp_path / "bundle.zip"
    _, zip_sha = _make_sample_zip(bundle_path)
    output_dir = tmp_path / "requester_output"
    job_id = "job-art-1"
    token = "tok-art-1"

    ckpt_path = tmp_path / "model.pt"
    ckpt_bytes = b"fake-pytorch-checkpoint-weights-0123456789"
    ckpt_path.write_bytes(ckpt_bytes)
    ckpt_sha = _sha256_bytes(ckpt_bytes)

    with MeshTransferServer("127.0.0.1", 0, allow_loopback_for_tests=True) as srv:
        srv.register_job(
            job_id=job_id,
            transfer_token=token,
            bundle_path=bundle_path,
            expected_bundle_sha256=zip_sha,
            output_dir=output_dir,
        )
        art_url = f"{srv.transfer_base_url}/transfer/{job_id}/artifacts"

        # Invalid token -> 401
        resp_unauth = httpx.post(
            art_url,
            content=ckpt_bytes,
            headers={
                HEADER_ARTIFACT_NAME: "model.pt",
                HEADER_SHA256: ckpt_sha,
                "Authorization": "Bearer invalid",
            },
            timeout=5.0,
        )
        assert resp_unauth.status_code == 401

        # Path traversal -> 400
        for bad_name in ("../../evil.pt", "/etc/passwd", "sub\\..\\escape.pt", "a/../../b.pt"):
            resp_bad = httpx.post(
                art_url,
                content=ckpt_bytes,
                headers={
                    HEADER_ARTIFACT_NAME: bad_name,
                    HEADER_SHA256: ckpt_sha,
                    "Authorization": f"Bearer {token}",
                },
                timeout=5.0,
            )
            assert resp_bad.status_code == 400, f"expected 400 for {bad_name!r}, got {resp_bad.status_code}"

        # SHA-256 mismatch -> 409 Conflict and nothing persisted
        resp_mismatch = httpx.post(
            art_url,
            content=ckpt_bytes,
            headers={
                HEADER_ARTIFACT_NAME: "corrupt.pt",
                HEADER_SHA256: "f" * 64,
                "Authorization": f"Bearer {token}",
            },
            timeout=5.0,
        )
        assert resp_mismatch.status_code == 409
        assert not (output_dir / "corrupt.pt").exists()

        # Valid upload back to requester -> 201 Created and bytes match
        result = upload_artifact_to_peer(
            srv.transfer_base_url,
            job_id,
            token,
            "checkpoints/model.pt",
            ckpt_sha,
            ckpt_path,
        )
        assert result["artifact_name"] == "checkpoints/model.pt"
        assert result["file_hash"] == ckpt_sha
        saved = output_dir / "checkpoints" / "model.pt"
        assert saved.read_bytes() == ckpt_bytes


def test_upload_artifact_to_offline_requester_retries_and_errors_clearly(tmp_path: Path) -> None:
    ckpt_path = tmp_path / "model.pt"
    ckpt_path.write_bytes(b"weights")
    sha = _sha256_bytes(b"weights")
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("Connection refused", request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_client:
        with pytest.raises(RuntimeError, match="requester may be offline"):
            upload_artifact_to_peer(
                "http://100.64.0.99:9999",
                "job-off",
                "tok-off",
                "model.pt",
                sha,
                ckpt_path,
                max_attempts=2,
                base_delay=0.01,
                s3_client=mock_client,
            )
    assert attempts == 2


def test_parse_claimed_job_derives_bundle_url_from_p2p_metadata() -> None:
    claimed = parse_claimed_job(
        {
            "job": {"job_id": "job-42", "entry_file": "train.py"},
            "input_sha256": "a" * 64,
            "transfer_base_url": "http://100.64.0.5:8900/",
            "transfer_token": "tok-42",
        }
    )
    assert claimed is not None
    assert claimed.transfer_base_url == "http://100.64.0.5:8900"
    assert claimed.transfer_token == "tok-42"
    assert claimed.input_download_url == "http://100.64.0.5:8900/transfer/job-42/bundle"
