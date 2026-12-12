"""Multi-worker PyTorch DistributedDataParallel (DDP) MLP example for Aether."""

from __future__ import annotations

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


def main() -> None:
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

    print(
        f"[Rank {rank}/{world_size}] init_process_group backend={backend} "
        f"device={device} master={master_addr}:{master_port}",
        flush=True,
    )
    dist.init_process_group(backend=backend, init_method="env://")

    try:
        # Distinct initial seeds verify DDP broadcasts Rank 0 parameters and syncs gradients.
        torch.manual_seed(100 + rank)
        base_model = DdpMLP().to(device)
        ddp_model = DDP(base_model, device_ids=[0]) if has_cuda else DDP(base_model)

        optimizer = torch.optim.SGD(ddp_model.parameters(), lr=0.05, momentum=0.9)
        loss_fn = nn.MSELoss()

        torch.manual_seed(1000 + rank)
        epochs = int(os.environ.get("AETHER_EPOCHS", "6"))
        batch_size = 64
        x = torch.randn(batch_size, 32, device=device)
        target = torch.sin(x[:, :4])

        history: list[dict[str, float | int]] = []
        start_time = time.perf_counter()

        for epoch in range(1, epochs + 1):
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
                "final_loss": history[-1]["loss"],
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
