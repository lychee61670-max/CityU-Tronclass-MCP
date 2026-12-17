FROM python:3.12-slim AS builder

WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir build \
    && python -m build --wheel --outdir /wheels

FROM python:3.12-slim

ENV CITYU_TRONCLASS_MCP_HOME=/data \
    CITYU_TRONCLASS_MCP_DISABLE_KEYRING=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system cityu \
    && useradd --system --gid cityu --create-home cityu \
    && mkdir -p /data \
    && chown -R cityu:cityu /data

COPY --from=builder /wheels/*.whl /tmp/
RUN pip install --no-cache-dir /tmp/*.whl && rm -f /tmp/*.whl

USER cityu
WORKDIR /data
EXPOSE 8765

ENTRYPOINT ["cityu-tronclass-mcp"]
# docker-compose publishes this port only on 127.0.0.1; override CMD for remote TLS/reverse-proxy deployments.
CMD ["serve", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8765", "--allow-remote", "--insecure-http"]
