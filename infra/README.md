# Aether Infrastructure & Deployment Guide

Docker Compose stacks and reverse-proxy configs for running the Aether control plane (**PostgreSQL 18**, **RustFS S3 object storage**, **FastAPI**, **Caddy HTTPS proxy**, and optional **Headscale** peer mesh).

---

## 1. Local Development (`docker-compose.yml`)

Starts PostgreSQL 18 (`127.0.0.1:5432`) and RustFS (`127.0.0.1:9000` S3, `127.0.0.1:9001` console):

```bash
cd infra
docker compose up -d
docker compose ps
```

In local development, `backend/.env` leaves `S3_PUBLIC_ENDPOINT_URL` unset (or `auto` for LAN testing) so presigned URLs resolve to `http://127.0.0.1:9000` or the LAN host instead of an internal Docker hostname.

---

## 2. Production VPS + HTTPS Deployment (`docker-compose.prod.yml`)

### Prerequisites
- DNS A/AAAA records pointing at your VPS public IP (or `<ip>.sslip.io` for test deployments):
  - `api.your-domain.com` -> FastAPI control plane (`/api/*`, `/ws/*`, `/health`)
  - `s3.your-domain.com` -> RustFS presigned upload/download endpoint
  - `mesh.your-domain.com` -> Headscale coordination server (when using `--profile mesh`)
- Inbound firewall / cloud Security Group ports:
  - `80/tcp` — Let's Encrypt HTTP-01 ACME & HTTP→HTTPS redirect
  - `443/tcp` — HTTPS API, S3 presigned transfers, Headscale control, and **DERP relay fallback**
  - `443/udp` — Optional HTTP/3 (QUIC)
  - `3478/udp` — **STUN** for direct WireGuard NAT traversal (recommended when running `--profile mesh`)

### Setup Steps
1. Copy the example config files (never commit real `.env` or secret keys):
   ```bash
   cd infra
   cp .env.example .env
   cp Caddyfile.example Caddyfile
   cp headscale/config.yaml.example headscale/config.yaml
   chmod 600 .env
   ```
   Fill in strong generated secrets inside `infra/.env` (for example `openssl rand -hex 48` for `JWT_SECRET_KEY`). Note that `CORS_ORIGIN_REGEX` and `TRUSTED_PROXY_CIDRS` are single-quoted in `infra/.env.example` so both Docker Compose and bash `source .env` parse them cleanly.

2. Build and start the stack (`backend/Dockerfile` automatically runs `alembic upgrade head` before starting Uvicorn):
   ```bash
   docker compose --env-file .env -f docker-compose.prod.yml --profile mesh up -d --build
   docker compose -f docker-compose.prod.yml ps
   ```
   Omit `--profile mesh` if you are only running single-GPU HTTPS jobs or an external tailnet.

3. After `headscale` starts (when using `--profile mesh`), create your Headscale user, generate `HEADSCALE_API_KEY`, mint a `BACKEND_MESH_AUTH_KEY` for `backend-mesh`, place both in `infra/.env`, and recreate `backend` / `backend-mesh`.

4. Verify TLS and health (certificate verification stays enabled):
   ```bash
   curl -fsS https://api.your-domain.com/health
   curl -fsS https://s3.your-domain.com/health
   ```

---

## 3. Reverse Proxy & S3 Endpoint Hardening

- **`TRUSTED_PROXY_CIDRS`**: FastAPI only trusts `X-Forwarded-Host` and `X-Forwarded-Proto` from IP addresses inside `TRUSTED_PROXY_CIDRS` (default: loopback and RFC1918 private bridges such as Docker's `172.16.0.0/12` where Caddy runs). Direct untrusted clients cannot spoof forwarded headers.
- **`S3_PUBLIC_ENDPOINT_URL`**: Always set this to the public HTTPS domain in production (e.g. `https://s3.your-domain.com`). FastAPI uses `http://rustfs:9000` strictly internally and refuses to emit internal service hostnames (`rustfs`, `minio`, `postgres`, `backend`, `testserver`) in `auto` presign mode.
- **Database isolation**: PostgreSQL (`5432`) and RustFS (`9000`) stay isolated on the `aether-internal` Docker bridge and are never published publicly.

---

## 4. STUN (UDP 3478) vs DERP Relay (TCP 443) Fallback

- Headscale uses **STUN on `3478/udp`** to discover peer public endpoints and establish direct encrypted WireGuard tunnels between GPU machines.
- If `3478/udp` is blocked by a cloud Security Group or strict campus/corporate NAT, peers **automatically fall back to DERP relay over `443/tcp`**. Control-plane connections and peer connectivity stay functional, but bulk multi-node DDP traffic routed through a DERP relay has higher latency and lower throughput than direct WireGuard links.
- For best multi-node DDP throughput:
  - Open inbound `3478/udp` on your Headscale host's firewall / AWS Security Group (`0.0.0.0/0`).
  - Ensure peers can reach Rank 0 on TCP rendezvous ports **`29500-29699`** over their mesh interface (`tailscale0`) or LAN.
  - On the same Wi-Fi/LAN without Headscale, allow TCP ports `8000` (API), `9000` (RustFS), and `29500-29699` (DDP) and avoid client-isolated guest networks.
