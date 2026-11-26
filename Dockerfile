FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY prompts ./prompts
COPY skills ./skills
COPY knowledge ./knowledge
COPY mcp_servers.json ./
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH" \
    DATA_DIR=/app/data \
    EMBEDDING_CACHE_DIR=/app/models \
    HOST=0.0.0.0 \
    PORT=8080

RUN personal-agent-ingest

CMD ["personal-agent-bot"]
