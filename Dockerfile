# One image recipe for every Python service. Build one service per image:
#   docker build --build-arg PACKAGE=rr-api -t rr-api .
# The CMD is set per service (compose `command:` / Cloud Run `args`).
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
ARG PACKAGE
# Dependencies first (cached unless the lockfile or a pyproject changes).
COPY pyproject.toml uv.lock ./
COPY packages/common/pyproject.toml packages/common/
COPY packages/domain/pyproject.toml packages/domain/
COPY packages/db/pyproject.toml packages/db/
COPY packages/telemetry/pyproject.toml packages/telemetry/
COPY apps/api/pyproject.toml apps/api/
COPY apps/worker/pyproject.toml apps/worker/
COPY apps/executor/pyproject.toml apps/executor/
COPY eval/pyproject.toml eval/
COPY services/checkout/pyproject.toml services/checkout/
COPY services/payments-stub/pyproject.toml services/payments-stub/
COPY sim/pyproject.toml sim/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package "$PACKAGE"
COPY packages packages
COPY apps/api apps/api
COPY apps/worker apps/worker
COPY apps/executor apps/executor
COPY eval eval
COPY services services
COPY sim sim
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package "$PACKAGE"

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 app && mkdir -p /var/lib/rr && chown app /var/lib/rr
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY alembic.ini ./
COPY migrations migrations
COPY prompts prompts
COPY runbooks runbooks
COPY fixtures fixtures
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PORT=8080
USER app
EXPOSE 8080
