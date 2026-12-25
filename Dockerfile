# syntax=docker/dockerfile:1
# Same Python minor as the Windows installation; receive patched 3.12 releases.
FROM python:3.12-slim-bookworm AS builder
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential libpq-dev pkg-config \
    && rm -rf /var/lib/apt/lists/*
COPY requirements-container.txt ./requirements.txt
COPY scripts/check_container_requirements.py ./check_container_requirements.py
RUN python check_container_requirements.py requirements.txt \
    && python -m venv /opt/venv \
    && /opt/venv/bin/python -m pip install --no-cache-dir -r requirements.txt \
    && /opt/venv/bin/python -m pip check

FROM python:3.12-slim-bookworm AS runtime
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 HOME=/home/cybershield
WORKDIR /srv/cybershield
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 cybershield \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin cybershield \
    && mkdir -p data infrastructure/observability/runtime/logs \
    && chown -R 10001:10001 data infrastructure/observability/runtime/logs
COPY --from=builder /opt/venv /opt/venv
COPY app ./app
COPY scripts ./scripts
COPY alembic ./alembic
COPY alembic.ini ./alembic.ini
RUN python -m compileall -q app && python -m pip check
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3).close()"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
