# Debian/glibc base (NOT Alpine/musl!) required for google-antigravity native localharness wheel
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    APP_ENV=production \
    OFFLINE_MODE=true \
    EXECUTION_MODE=MOCK \
    STORAGE_MODE=JSON \
    AGENT_MODE=AUTO

WORKDIR /srv/backend

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY fixtures /srv/fixtures
COPY backend /srv/backend

EXPOSE 8080

CMD ["sh", "-c", "uvicorn app.api:app --host 0.0.0.0 --port ${PORT:-8080}"]
