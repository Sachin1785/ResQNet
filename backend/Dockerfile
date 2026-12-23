FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
RUN apt-get update && apt-get install -y --no-install-recommends build-essential portaudio19-dev curl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN useradd -m resqnet && mkdir -p /data/uploads && chown -R resqnet /data /app
USER resqnet
ENV DATABASE_PATH=/data/crisis_management.db IOT_DATABASE_PATH=/data/iot_sensors.db UPLOAD_FOLDER=/data/uploads
EXPOSE 5000
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fs http://localhost:5000/health || exit 1
CMD ["uv", "run", "--no-sync", "gunicorn", "-k", "geventwebsocket.gunicorn.workers.GeventWebSocketWorker", "-w", "1", "-b", "0.0.0.0:5000", "wsgi:app"]
