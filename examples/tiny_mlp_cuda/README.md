# Tiny MLP CUDA Example

Minimal single-GPU PyTorch MLP job ready to zip and submit through Aether.

## What It Does

- Checks `torch.cuda.is_available()` and trains a 2-layer `TinyMLP` on `cuda:0` (or `cpu` fallback).
- Streams flushed `epoch=... loss=... throughput=...` log lines per epoch.
- Writes `/workspace/output/model.pt` and `/workspace/output/metrics.json` for RustFS upload.

## Packaging for Aether

```bash
cd examples/tiny_mlp_cuda
zip -r tiny_mlp_cuda.zip train.py
```

Submit `tiny_mlp_cuda.zip` with `training_mode="single"` and `entry_file="train.py"`.
