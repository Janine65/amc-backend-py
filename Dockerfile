# --- Stage 1: Build dependencies ---
FROM python:3.13-slim-bookworm AS builder
WORKDIR /usr/src/app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/opt/venv/bin:$PATH

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
        build-essential \
    && rm -rf /var/lib/apt/lists/*

# Use a virtual environment so we can copy it cleanly into the runtime stage
RUN python -m venv /opt/venv

COPY requirements.txt .
RUN python -m pip install --upgrade "pip>=26.2" \
    && python -m pip install -r requirements.txt

# --- Stage 2: Runtime ---
FROM python:3.13-slim-bookworm AS runtime
WORKDIR /usr/src/app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    APP_ENV=production

# Runtime libs needed by reportlab / Pillow / qrbill
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libfreetype6 libjpeg62-turbo \
        fonts-dejavu fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv
COPY . .

RUN groupadd --system --gid 10001 app \
    && useradd --uid 10001 --gid app --no-create-home \
        --home-dir /nonexistent --shell /usr/sbin/nologin app \
    && mkdir -p /usr/src/app/documents /usr/src/app/public/uploads \
        /usr/src/app/public/exports /usr/src/app/logs \
    && chown -R app:app /usr/src/app/documents /usr/src/app/public/uploads \
        /usr/src/app/public/exports /usr/src/app/logs

USER app:app

EXPOSE 3001

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:3001/health', timeout=3).close()"]

# Migrationen vor dem Serverstart anwenden
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 3001"]
