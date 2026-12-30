FROM python:3.12.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 echograph \
    && useradd --uid 10001 --gid 10001 --no-create-home echograph

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY echograph/ ./echograph/

USER 10001:10001
EXPOSE 8000
SHELL ["/bin/sh", "-ec"]
CMD port="${PORT-8000}"; \
    case "$port" in ""|*[!0-9]*|??????*) port=0 ;; esac; \
    if [ "$port" -eq 0 ] || [ "$port" -gt 65535 ]; then \
        echo 'Invalid PORT: expected an integer from 1 to 65535' >&2; exit 2; \
    fi; \
    exec python -m uvicorn echograph.hosted_main:create_app_from_env --factory \
        --host 0.0.0.0 --port "$port" --workers 1 --limit-concurrency 32 \
        --timeout-keep-alive 5 --timeout-graceful-shutdown 15 \
        --no-access-log --no-proxy-headers
