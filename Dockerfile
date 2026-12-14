# FabRouter hosted MCP server: streamable HTTP at /mcp, files at /files/<id>/<name>, health at /healthz
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglu1-mesa libxrender1 libxext6 libsm6 \
 && apt-get clean && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 fabrouter
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
RUN pip install --no-cache-dir .

USER fabrouter
ENV FABROUTER_HOST=0.0.0.0 \
    PORT=8000 \
    FABROUTER_FILES_DIR=/tmp/fabrouter-files \
    FABROUTER_DEMAND_LOG=/home/fabrouter/demand.jsonl \
    FABROUTER_FILE_TTL_HOURS=24
EXPOSE 8000
CMD ["fabrouter", "--http"]
