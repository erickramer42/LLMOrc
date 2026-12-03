FROM node:24.5.0-slim AS dashboard
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.13.18-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LLMORCH_RECORDS_DIR=/data/records \
    LLMORCH_INDEX_DIR=/data/indexes \
    LLMORCH_TOKENS_FILE=/data/mcp_tokens.json

RUN apt-get update && apt-get install -y --no-install-recommends git     && rm -rf /var/lib/apt/lists/*     && useradd --create-home --uid 10001 llmorch && mkdir -p /data && chown llmorch /data
WORKDIR /app
COPY requirements.txt requirements-mcp.txt requirements-otel.txt requirements-web.txt ./
RUN pip install --no-cache-dir -r requirements-otel.txt -r requirements-web.txt
COPY --chown=llmorch . .
COPY --from=dashboard --chown=llmorch /web/dist web/dist

USER llmorch
VOLUME ["/data"]
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4)"]
CMD ["python", "-m", "mcp_server", "--http", "--host", "0.0.0.0", "--insecure-http"]
