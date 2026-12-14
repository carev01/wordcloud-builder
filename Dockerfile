FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

# Dependencies first, so code changes don't rebuild them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY cwc ./cwc
COPY web ./web
COPY config ./config
# Editable install (uv's default): `cwc init-db` finds alembic.ini and config/ next to cwc/.
RUN uv sync --frozen --no-dev

# MPLCONFIGDIR: matplotlib needs a writable cache directory, and the container runs as nobody.
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 MPLCONFIGDIR=/tmp/matplotlib
# DATABASE_URL and FIRECRAWL_URL come from the environment (Helm values in the cluster).
USER nobody
ENTRYPOINT ["cwc"]
