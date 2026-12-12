# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# PriceScout – schlankes Multi-Arch-Image (amd64/arm64)
# ---------------------------------------------------------------------------
ARG PYTHON_VERSION=3.13

FROM python:${PYTHON_VERSION}-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
RUN pip wheel --wheel-dir /wheels -r requirements.txt

FROM python:${PYTHON_VERSION}-slim
ARG WITH_OCR=true
LABEL org.opencontainers.image.title="PriceScout" \
      org.opencontainers.image.description="Selbst gehostete Preis- und Alternativensuche (SearXNG + Headless-Browser)" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data \
    PORT=47821 \
    WORKERS=1 \
    FORWARDED_ALLOW_IPS=127.0.0.1 \
    MALLOC_ARENA_MAX=2

# Tesseract (klassische OCR, kein KI-Modell) – per Build-Arg abschaltbar
RUN if [ "$WITH_OCR" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-deu tesseract-ocr-eng \
      && rm -rf /var/lib/apt/lists/*; \
    fi

COPY --from=builder /wheels /wheels
RUN pip install --no-index --find-links=/wheels /wheels/* && rm -rf /wheels

WORKDIR /app
COPY app ./app
COPY searxng ./searxng
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh \
 && python -m compileall -q app \
 && mkdir -p /data

VOLUME ["/data"]
EXPOSE 47821

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"47821\")}/healthz', timeout=4)" || exit 1

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers ${WORKERS} --loop uvloop --http httptools --no-server-header --no-access-log --proxy-headers --forwarded-allow-ips=${FORWARDED_ALLOW_IPS} --timeout-graceful-shutdown 10"]
