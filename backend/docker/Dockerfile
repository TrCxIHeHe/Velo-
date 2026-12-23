# Multi-stage build: keeps the final image small by not shipping build
# tools (gcc etc.) that some Python packages need only during `pip install`.
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Which requirements set to install: base (default; development compose) or
# prod (production compose: base + gunicorn). Only requirements/ is copied;
# no source, .env or secret ever enters the builder stage.
ARG REQUIREMENTS=base

WORKDIR /build
COPY requirements/ ./requirements/
RUN pip install --no-cache-dir --user -r requirements/${REQUIREMENTS}.txt

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# curl   — used by the HEALTHCHECK below
# libzbar0 — runtime shared lib required by pyzbar (app/dock_vision/service.py)
#            for QR decoding; pyzbar dlopens this at import time, so it must
#            be present in this final runtime stage, not just the builder.
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libzbar0 \
    && rm -rf /var/lib/apt/lists/*

# Create a non-root user. Never run the app as root in a container —
# if the process is ever compromised, root-in-container is much closer to
# root-on-host than a dedicated low-privilege user is.
RUN useradd --create-home --shell /bin/bash appuser
WORKDIR /app

COPY --from=builder /root/.local /home/appuser/.local
ENV PATH=/home/appuser/.local/bin:$PATH

COPY app/ ./app/
COPY alembic.ini ./
COPY alembic/ ./alembic/

RUN chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# --proxy-headers: required once Nginx/Cloudflare sits in front (see the
# architecture doc's Flutter -> Cloudflare -> Nginx -> FastAPI flow) so
# uvicorn trusts X-Forwarded-* headers instead of logging every request
# as coming from the Nginx container's internal IP.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]