# syntax=docker/dockerfile:1.7
FROM python:3.13-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app/ai-service
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin appuser

FROM base AS dependencies
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY ai-service/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --upgrade pip \
    && pip install -r /tmp/requirements.txt

FROM base AS migration
ENV PATH="/opt/venv/bin:$PATH" \
    AI_EVENT_SCHEMA_DIR=/app/contracts/events
COPY --from=dependencies /opt/venv /opt/venv
COPY --chown=appuser:appuser contracts/events /app/contracts/events
COPY --chown=appuser:appuser ai-service/alembic.ini /app/ai-service/alembic.ini
COPY --chown=appuser:appuser ai-service/app /app/ai-service/app
USER appuser
CMD ["python", "-m", "app.migrate", "upgrade"]

FROM base AS runtime
ENV PATH="/opt/venv/bin:$PATH" \
    AI_EVENT_SCHEMA_DIR=/app/contracts/events
COPY --from=dependencies /opt/venv /opt/venv
COPY --chown=appuser:appuser contracts/events /app/contracts/events
COPY --chown=appuser:appuser ai-service/alembic.ini /app/ai-service/alembic.ini
COPY --chown=appuser:appuser ai-service/app /app/ai-service/app
COPY --chown=appuser:appuser ai-service/models /app/ai-service/models
USER appuser
CMD ["python", "-m", "app"]
