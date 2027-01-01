"""Multi-worker PyTorch DistributedDataParallel (DDP) MLP example for Aether."""

from __future__ import annotations

import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import time

import torch
import torch.distributed as dist
import torch.nn as nn
from torch.nn.parallel import DistributedDataParallel as DDP


class DdpMLP(nn.Module):
    """Compact two-layer MLP wrapped in DistributedDataParallel."""

    def __init__(self, in_features: int = 32, hidden_features: int = 64, out_features: int = 4) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_features, hidden_features),
            nn.ReLU(),
            nn.Linear(hidden_features, out_features),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


def _resolve_backend(has_cuda: bool) -> str:
    requested = os.environ.get("AETHER_DDP_BACKEND", "").strip().lower()
    if requested in {"", "auto"}:
        return "nccl" if has_cuda else "gloo"
    if requested == "nccl" and not has_cuda:
        return "gloo"
    if requested in {"nccl", "gloo"}:
        return requested
    raise ValueError(f"Unsupported AETHER_DDP_BACKEND: {requested!r}")


def _parameter_checksum(module: nn.Module) -> float:
    return sum(float(param.detach().to(torch.float64).sum().item()) for param in module.parameters())


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Aether DDP MLP training example")
    parser.add_argument(
        "--resume-from",
        default=os.environ.get("AETHER_RESUME_FROM") or None,
        help="Optional path to a checkpoint_latest.pt file to resume from",
    )
    return parser.parse_args()


def _save_checkpoint_atomic(
    checkpoint_dir: Path,
    *,
    epoch: int,
    model: nn.Module,
    optimizer: torch.optim.Optimizer,
    backend: str,
    world_size: int,
) -> Path:
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    target = checkpoint_dir / "checkpoint_latest.pt"
    tmp_path = checkpoint_dir / ".checkpoint_latest.pt.tmp"
    torch.save(
        {
            "epoch": epoch,
            "model_state_dict": {k: v.cpu() for k, v in model.state_dict().items()},
            "optimizer_state_dict": optimizer.state_dict(),
            "backend": backend,
            "world_size": world_size,
        },
        tmp_path,
    )
    tmp_path.replace(target)
    return target


def main() -> None:
    args = _parse_args()
    rank = int(os.environ.get("RANK", "0"))
    world_size = int(os.environ.get("WORLD_SIZE", "1"))
    master_addr = os.environ.get("MASTER_ADDR", "127.0.0.1")
    master_port = os.environ.get("MASTER_PORT", "29500")
    os.environ.setdefault("RANK", str(rank))
    os.environ.setdefault("WORLD_SIZE", str(world_size))
    os.environ.setdefault("MASTER_ADDR", master_addr)
    os.environ.setdefault("MASTER_PORT", master_port)

    has_cuda = torch.cuda.is_available()
    backend = _resolve_backend(has_cuda)
    device = torch.device("cuda:0" if has_cuda else "cpu")

    init_timeout_seconds = max(5, int(os.environ.get("AETHER_DDP_INIT_TIMEOUT_SECONDS", "90")))
    print(
        f"[Rank {rank}/{world_size}] init_process_group backend={backend} "
        f"device={device} master={master_addr}:{master_port} timeout={init_timeout_seconds}s",
        flush=True,
    )
    try:
        dist.init_process_group(
            backend=backend,
            init_method="env://",
            timeout=timedelta(seconds=init_timeout_seconds),
        )
    except (RuntimeError, OSError, TimeoutError) as exc:
        print(
            f"[DDP_NETWORK_ERROR] Direct rank-to-rank TCP to MASTER_ADDR={master_addr}:{master_port} "
            f"failed (world_size={world_size}, backend={backend}): {exc}. "
            f"NAT or a firewall may be blocking inbound TCP {master_port} between nodes.",
            flush=True,
        )
        raise

    try:
        # Distinct initial seeds verify DDP broadcasts Rank 0 parameters and syncs gradients.
        torch.manual_seed(100 + rank)
        base_model = DdpMLP().to(device)
        start_epoch = 1
        resume_state: dict[str, object] | None = None
        if args.resume_from:
            resume_path = Path(args.resume_from)
            if resume_path.is_file():
                resume_state = torch.load(resume_path, map_location=device, weights_only=True)
                if isinstance(resume_state.get("model_state_dict"), dict):
                    base_model.load_state_dict(resume_state["model_state_dict"])  # type: ignore[arg-type]
                if isinstance(resume_state.get("epoch"), int):
                    start_epoch = int(resume_state["epoch"]) + 1
                print(
                    f"[Rank {rank}/{world_size}] resumed from {resume_path} at epoch={start_epoch}",
                    flush=True,
                )

        ddp_model = DDP(base_model, device_ids=[0]) if has_cuda else DDP(base_model)

        optimizer = torch.optim.SGD(ddp_model.parameters(), lr=0.05, momentum=0.9)
        if resume_state is not None and isinstance(resume_state.get("optimizer_state_dict"), dict):
            optimizer.load_state_dict(resume_state["optimizer_state_dict"])  # type: ignore[arg-type]
        loss_fn = nn.MSELoss()

        torch.manual_seed(1000 + rank)
        epochs = int(os.environ.get("AETHER_EPOCHS", "6"))
        batch_size = 64
        x = torch.randn(batch_size, 32, device=device)
        target = torch.sin(x[:, :4])
        checkpoint_dir = Path(os.environ.get("AETHER_CHECKPOINT_DIR", "/workspace/output/checkpoints"))

        history: list[dict[str, float | int]] = []
        start_time = time.perf_counter()

        for epoch in range(start_epoch, epochs + 1):
            optimizer.zero_grad(set_to_none=True)
            output = ddp_model(x)
            loss = loss_fn(output, target)
            loss.backward()
            optimizer.step()
            if has_cuda:
                torch.cuda.synchronize()
            loss_val = float(loss.item())
            history.append({"epoch": epoch, "loss": round(loss_val, 6)})
            print(f"[Rank {rank}/{world_size}] epoch={epoch} loss={loss_val:.6f}", flush=True)
            if rank == 0:
                _save_checkpoint_atomic(
                    checkpoint_dir,
                    epoch=epoch,
                    model=ddp_model.module,
                    optimizer=optimizer,
                    backend=backend,
                    world_size=world_size,
                )

        local_checksum = _parameter_checksum(ddp_model.module)
        min_tensor = torch.tensor([local_checksum], dtype=torch.float64, device=device)
        max_tensor = min_tensor.clone()
        dist.all_reduce(min_tensor, op=dist.ReduceOp.MIN)
        dist.all_reduce(max_tensor, op=dist.ReduceOp.MAX)
        max_diff = abs(float(max_tensor.item()) - float(min_tensor.item()))
        if max_diff >= 1e-5:
            raise RuntimeError(
                f"DDP parameter sync mismatch on rank {rank}: "
                f"min={float(min_tensor.item()):.8f} max={float(max_tensor.item()):.8f}"
            )

        print(
            f"[Rank {rank}/{world_size}] sync_verified=True "
            f"param_checksum={local_checksum:.6f} max_diff={max_diff:.2e}",
            flush=True,
        )

        if rank == 0:
            output_dir = Path(os.environ.get("AETHER_OUTPUT_DIR", "/workspace/output"))
            output_dir.mkdir(parents=True, exist_ok=True)
            torch.save(
                {
                    "state_dict": {k: v.cpu() for k, v in ddp_model.module.state_dict().items()},
                    "backend": backend,
                    "world_size": world_size,
                    "param_checksum": local_checksum,
                },
                output_dir / "model.pt",
            )
            metrics = {
                "backend": backend,
                "world_size": world_size,
                "epochs": epochs,
                "start_epoch": start_epoch,
                "final_loss": history[-1]["loss"] if history else None,
                "param_checksum": local_checksum,
                "max_rank_param_diff": max_diff,
                "total_seconds": round(time.perf_counter() - start_time, 4),
                "history": history,
            }
            (output_dir / "metrics.json").write_text(
                json.dumps(metrics, indent=2) + "\n",
                encoding="utf-8",
            )
            print(f"[Rank 0/{world_size}] saved model.pt and metrics.json", flush=True)
    finally:
        dist.destroy_process_group()


if __name__ == "__main__":
    main()
