# syntax=docker/dockerfile:1
#
# Build from the addon directory:
#   docker build -t ha-meu-vw-addon addon
#
# Home Assistant Supervisor passes BUILD_FROM from build.yaml; standalone builds
# fall back to the same Python slim image.

ARG BUILD_FROM=python:3.13-slim-bookworm
FROM ${BUILD_FROM}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    HA_MEU_VW_DATA_DIR=/data \
    HA_MEU_VW_WEB_HOST=0.0.0.0 \
    HA_MEU_VW_WEB_PORT=8099

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY app/ha_meu_vw_addon /app/ha_meu_vw_addon
COPY app/vwlib /app/vwlib

# Supervisor bind-mounts /data; create it for standalone docker runs.
RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8099

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8099/healthz', timeout=3)" || exit 1

CMD ["python", "-m", "ha_meu_vw_addon"]
