# Production container for NovaCart Order & Refund Operations ADK Agent
FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /app

# Create unprivileged runtime user
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

COPY pyproject.toml README.md ./
COPY order_ops_agent ./order_ops_agent
COPY evals ./evals

RUN pip install --upgrade pip && pip install .

RUN mkdir -p /app/data && chown -R appuser:appgroup /app

USER appuser

EXPOSE 8080

# Serves the ADK FastAPI API server with OpenTelemetry & persistent session storage
CMD ["sh", "-c", "adk api_server --host 0.0.0.0 --port ${PORT} ."]
