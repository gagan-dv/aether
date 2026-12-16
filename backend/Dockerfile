# Multi-stage production image for the Aether FastAPI control plane
# Build from repository root: docker build -f backend/Dockerfile -t aether-backend .
FROM python:3.12-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

COPY backend/pyproject.toml ./
COPY backend/app ./app

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir .


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH="/app" \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd --gid 10001 aether \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin aether

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=10001:10001 shared ./shared
COPY --chown=10001:10001 backend/alembic.ini ./
COPY --chown=10001:10001 backend/alembic ./alembic
COPY --chown=10001:10001 backend/app ./app
COPY --chown=10001:10001 backend/pyproject.toml ./

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=4 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]

CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"]
