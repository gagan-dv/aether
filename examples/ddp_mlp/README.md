# Distributed MLP (PyTorch DDP) Example

Minimal multi-rank PyTorch `DistributedDataParallel` training script for Aether distributed jobs.

## What It Does

- Reads `RANK`, `WORLD_SIZE`, `MASTER_ADDR`, `MASTER_PORT`, and `AETHER_DDP_BACKEND` (`nccl` for CUDA or `gloo` when CPU/requested).
- Initializes `torch.distributed.init_process_group(backend=backend, init_method="env://")` and wraps `DdpMLP` in `DistributedDataParallel`.
- Trains for 6 epochs printing `[Rank {rank}/{world_size}] epoch=... loss=...`.
- Verifies post-training parameter checksum equality across all ranks via `dist.all_reduce` (`MIN` / `MAX`).
- Writes `/workspace/output/model.pt` and `/workspace/output/metrics.json` on Rank 0 only.

## Packaging for Aether

```bash
cd examples/ddp_mlp
zip -r ddp_mlp.zip train.py
```

Submit `ddp_mlp.zip` with `training_mode="distributed"`, `ddp_backend="auto"` (or `"gloo"` / `"nccl"`), and `entry_file="train.py"`.
