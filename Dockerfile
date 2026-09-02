# syntax=docker/dockerfile:1
# Pulse fork: container image for the remote (Cloud Run) MCP deployment.
# Upstream is stdio-only and ships no Dockerfile; this serves the streamable
# HTTP transport (analytics_mcp/http_server.py).
FROM python:3.12-slim

# uv for reproducible, lockfile-pinned installs (matches the local workflow).
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Install dependencies from the lockfile first, for layer caching.
COPY pyproject.toml uv.lock README.md ./
COPY analytics_mcp ./analytics_mcp
RUN uv sync --frozen --no-dev

# Cloud Run sets PORT (default 8080); the server also binds 0.0.0.0.
ENV PORT=8080
EXPOSE 8080

# Runtime config is injected at deploy time:
#   MCP_AUTH_TOKEN         (required) shared bearer token — fail-closed if unset
#   GA_ALLOWED_PROPERTY_ID (required) single-property lock, e.g. 123456789
CMD ["uv", "run", "--no-dev", "analytics-mcp-http"]
