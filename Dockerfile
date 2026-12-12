FROM ghcr.io/astral-sh/uv:0.11.20 AS uv-bin
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY --from=uv-bin /uv /uvx /bin/

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY sql ./sql
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 10001 appuser
USER appuser
ENV PATH="/opt/venv/bin:$PATH"
EXPOSE 8000
CMD ["uvicorn", "hybrid_rag.api:app", "--host", "0.0.0.0", "--port", "8000"]
