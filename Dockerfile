FROM node:20-bookworm-slim AS web
WORKDIR /web
RUN npm install --global pnpm@9.10.0
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV DATA_DIR=/app/data STATIC_DIR=/app/static PYTHONPATH=/app TZ=Asia/Shanghai
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng && \
    rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir uv==0.11.7
COPY backend/pyproject.toml backend/uv.lock ./
COPY backend/app/ app/
COPY backend/stock_shared/ stock_shared/
RUN uv sync --frozen --no-dev --no-editable && \
    useradd --create-home --uid 10001 appuser && mkdir -p /app/data && chown appuser:appuser /app/data
COPY --from=web /web/dist /app/static
COPY NOTICE LICENSE ./
USER appuser
EXPOSE 3018
CMD ["/app/.venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "3018"]

