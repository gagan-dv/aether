"""Minimal single-GPU PyTorch MLP example for Aether."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time

import torch
import torch.nn as nn


class TinyMLP(nn.Module):
    """Compact two-layer MLP for fast GPU verification runs."""

    def __init__(self, in_features: int = 32, hidden_features: int = 64, out_features: int = 4) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_features, hidden_features),
            nn.ReLU(),
            nn.Linear(hidden_features, out_features),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


def main() -> None:
    has_cuda = torch.cuda.is_available()
    device = torch.device("cuda:0" if has_cuda else "cpu")
    print(f"device={device} cuda_available={has_cuda}", flush=True)

    torch.manual_seed(42)
    epochs = int(os.environ.get("AETHER_EPOCHS", "8"))
    batch_size = 128
    batches_per_epoch = 8

    x_all = torch.randn(batch_size * batches_per_epoch, 32, device=device)
    true_w = torch.randn(32, 4, device=device)
    y_all = torch.tanh(x_all @ true_w) + 0.05 * torch.randn(batch_size * batches_per_epoch, 4, device=device)

    model = TinyMLP().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=5e-3)
    loss_fn = nn.MSELoss()

    history: list[dict[str, float | int]] = []
    run_start = time.perf_counter()

    for epoch in range(1, epochs + 1):
        epoch_start = time.perf_counter()
        total_loss = 0.0
        for step in range(batches_per_epoch):
            sl = slice(step * batch_size, (step + 1) * batch_size)
            optimizer.zero_grad(set_to_none=True)
            preds = model(x_all[sl])
            loss = loss_fn(preds, y_all[sl])
            loss.backward()
            optimizer.step()
            total_loss += float(loss.item())

        if has_cuda:
            torch.cuda.synchronize()
        elapsed = max(1e-6, time.perf_counter() - epoch_start)
        samples_per_sec = (batch_size * batches_per_epoch) / elapsed
        avg_loss = total_loss / batches_per_epoch
        history.append(
            {
                "epoch": epoch,
                "loss": round(avg_loss, 6),
                "samples_per_sec": round(samples_per_sec, 2),
            }
        )
        print(
            f"epoch={epoch}/{epochs} loss={avg_loss:.6f} throughput={samples_per_sec:.1f} samples/s",
            flush=True,
        )

    total_seconds = round(time.perf_counter() - run_start, 4)
    output_dir = Path(os.environ.get("AETHER_OUTPUT_DIR", "/workspace/output"))
    output_dir.mkdir(parents=True, exist_ok=True)

    torch.save(
        {
            "state_dict": {k: v.cpu() for k, v in model.state_dict().items()},
            "device": str(device),
            "epochs": epochs,
        },
        output_dir / "model.pt",
    )
    metrics = {
        "device": str(device),
        "cuda_available": has_cuda,
        "epochs": epochs,
        "final_loss": history[-1]["loss"],
        "total_seconds": total_seconds,
        "history": history,
    }
    (output_dir / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    print(f"TINY_MLP_CUDA_DONE final_loss={metrics['final_loss']:.6f}", flush=True)


if __name__ == "__main__":
    main()
