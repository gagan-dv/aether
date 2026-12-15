# Aether Infrastructure & Deployment Guide

This directory contains Docker Compose stacks and reverse-proxy configs for running the Aether control plane (**PostgreSQL 18**, **RustFS S3 object storage**, **FastAPI**, and **Caddy HTTPS proxy**).

---

## 1. Local Development (`docker-compose.yml`)

Starts PostgreSQL 18 (`127.0.0.1:5432`) and RustFS (`127.0.0.1:9000` S3, `127.0.0.1:9001` console):

```bash
cd infra
docker compose up -d
docker compose ps
```

In local development, `backend/.env` leaves `S3_PUBLIC_ENDPOINT_URL` unset so presigned URLs automatically fall back to `S3_ENDPOINT_URL=http://127.0.0.1:9000`.

---

## 2. Production VPS + HTTPS Deployment (`docker-compose.prod.yml`)

### Prerequisites
- DNS A/AAAA records pointing two hostnames at your VPS public IP:
  - `api.aether.example.com` -> FastAPI control plane (`/api/*`, `/ws/*`, `/health`)
  - `s3.aether.example.com` -> RustFS presigned upload/download endpoint
- Ports `80/tcp`, `443/tcp`, and `443/udp` open in your VPS firewall for Let's Encrypt ACME + HTTP/3.

### Setup Steps
1. Create the active Caddyfile from the example:
   ```bash
   cd infra
   cp Caddyfile.example Caddyfile
   ```

2. Create `infra/.env` (never commit real secrets):
   ```env
   POSTGRES_DB=aether
   POSTGRES_USER=aether
   POSTGRES_PASSWORD=replace-with-strong-postgres-password

   JWT_SECRET_KEY=replace-with-64-byte-random-hex-secret

   S3_ACCESS_KEY=replace-with-rustfs-access-key
   S3_SECRET_KEY=replace-with-rustfs-secret-key
   S3_BUCKET_NAME=aether-artifacts
   S3_REGION=us-east-1

   AETHER_ACME_EMAIL=ops@your-domain.com
   AETHER_API_DOMAIN=api.your-domain.com
   AETHER_S3_DOMAIN=s3.your-domain.com

   # FastAPI talks internally to http://rustfs:9000 while signing presigned URLs
   # with the public HTTPS domain routed by Caddy (Host header preserved for SigV4):
   S3_PUBLIC_ENDPOINT_URL=https://s3.your-domain.com

   # Allow Electron packaged renderer (file:// / null) and your desktop/dev origins
   CORS_ORIGINS=["http://localhost:5173","http://127.0.0.1:5173","file://","null"]
   # Optional regex for LAN/Tailscale Electron dev servers:
   # CORS_ORIGIN_REGEX=^https?://(localhost|127\.0\.0\.1|100\.\d+\.\d+\.\d+)(:\d+)?$
   ```

3. Build and start the production stack (`backend/Dockerfile` automatically runs `alembic upgrade head` before starting Uvicorn):
   ```bash
   docker compose --env-file .env -f docker-compose.prod.yml up -d --build
   docker compose -f docker-compose.prod.yml ps
   ```

4. Verify TLS and health:
   ```bash
   curl -fsS https://api.your-domain.com/health
   ```

---

## 3. Cross-Machine Tailscale Mesh (VPS Control Plane + Friend GPU Nodes)

For multi-machine single-GPU and distributed PyTorch DDP runs across peers on a Tailscale tailnet:

1. **Control-Plane VPS:**
   - Option A (Public HTTPS + Caddy above): workers and Electron desktops connect to `https://api.your-domain.com` and upload/download artifacts via `https://s3.your-domain.com`.
   - Option B (Private Tailnet Control Plane without public DNS): run `tailscale up` on the host, bind FastAPI (`uvicorn --host <vps-tailscale-ip> --port 8000`) and RustFS (`<vps-tailscale-ip>:9000`), and set `S3_PUBLIC_ENDPOINT_URL=http://<vps-tailscale-ip>:9000` in `backend/.env` so RustFS SigV4 `Host` signatures match `<vps-tailscale-ip>:9000`.

2. **GPU Worker Machines (each peer with an NVIDIA GPU + Docker + NVIDIA Container Toolkit):**
   - Join the tailnet (`tailscale up`) and note each peer's Tailscale IP (`tailscale ip -4`, e.g., `100.64.0.10`).
   - Run the worker daemon pointing at the control plane and advertising its reachable Tailscale IP + interface:
     ```bash
     cd worker
     .venv/bin/python agent.py \
       --api-url https://api.your-domain.com \
       --email peer@example.com \
       --password "..." \
       --advertise-host 100.64.0.10 \
       --ddp-interface tailscale0
     ```

3. **Firewall & Distributed DDP Networking Notes:**
   - Distributed DDP jobs run Stage-2 containers with `--network=host` and `MASTER_ADDR` set to Rank 0's `advertised_host`.
   - Ensure peers can reach Rank 0 on TCP rendezvous ports **`29500-29699`** and ephemeral NCCL/Gloo socket ports over `tailscale0`.
   - Do **not** expose PostgreSQL (`5432`) publicly—in `docker-compose.prod.yml`, PostgreSQL stays isolated inside the `aether-internal` Docker bridge.
