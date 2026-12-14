# FabRouter hosted MCP server: streamable HTTP at /mcp, files at /files/<id>/<name>, health at /healthz
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglu1-mesa libxrender1 libxext6 libsm6 \
 && apt-get clean && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 fabrouter
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
# Install, then drop CadQuery extras FabRouter never imports (numba/llvmlite, scipy, matplotlib, trame:
# ~0.5 GB), and fail the build if any template stops working without them.
RUN pip install --no-cache-dir . \
 && python -c "import glob, shutil, site; sp = site.getsitepackages()[0]; [shutil.rmtree(p) for pat in ('numba', 'numba-*', 'llvmlite*', 'scipy', 'scipy-*', 'scipy.libs', 'matplotlib', 'matplotlib-*', 'trame*') for p in glob.glob(f'{sp}/{pat}')]" \
 && find / -xdev -name __pycache__ -type d -prune -exec rm -r {} + \
 && python -c "import tempfile; from fabrouter import server; assert all(server.design_part(n, None, tempfile.mkdtemp())['check']['ok'] for n in server.TEMPLATES)" \
 && find / -xdev -name __pycache__ -type d -prune -exec rm -r {} +

USER fabrouter
ENV FABROUTER_HOST=0.0.0.0 \
    PORT=8000 \
    FABROUTER_FILES_DIR=/tmp/fabrouter-files \
    FABROUTER_DEMAND_LOG=/home/fabrouter/demand.jsonl \
    FABROUTER_FILE_TTL_HOURS=24
EXPOSE 8000
CMD ["fabrouter", "--http"]
