FROM ghcr.io/astral-sh/uv:0.13.12 AS uv
FROM python:3.13.12-slim-bookworm AS build
COPY --from=uv /uv /bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.13.12-slim-bookworm
RUN groupadd -g 10001 app && useradd -u 10001 -g app --no-create-home app \
    && install -d -o app -g app /app/.celery
WORKDIR /app
ENV PATH="/app/.venv/bin:${PATH}" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=build /app/.venv /app/.venv
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini docker-entrypoint.py ./
USER 10001:10001
ENTRYPOINT ["python", "/app/docker-entrypoint.py"]
CMD ["python", "-m", "app.main"]
