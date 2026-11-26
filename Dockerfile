FROM ghcr.io/astral-sh/uv:0.13-python3.12-trixie-slim AS builder
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml uv sync --frozen --no-dev --no-install-project --no-editable
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-trixie
RUN useradd -m -u 1000 app && mkdir -p /data && chown app:app /data
COPY --from=builder --chown=app:app /app/.venv /app/.venv
USER app
ENV PATH=/app/.venv/bin:$PATH STEROID_DATA_DIR=/data
WORKDIR /app
EXPOSE 8088
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8088/healthz').status==200 else 1)"
CMD ["steroid", "serve"]
