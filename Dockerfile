FROM ghcr.io/astral-sh/uv:0.12.24 AS uv
FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/opt/venv DATONGLING_DATA_DIR=/app/data
COPY pyproject.toml uv.lock .python-version config.example.toml ./
COPY datongling/ datongling/
RUN uv sync --frozen --no-dev
VOLUME ["/app/data"]
EXPOSE 18765
CMD ["/opt/venv/bin/python", "-m", "datongling", "serve"]
