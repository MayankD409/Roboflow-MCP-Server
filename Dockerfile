# syntax=docker/dockerfile:1.7

# Multi-stage build. Stage 1 installs the app and its dependencies into a
# virtualenv with uv; stage 2 copies only that virtualenv onto a
# distroless-python image, so the runtime layer has no build tools.
#
# The virtualenv must be built against the interpreter the runtime has.
# gcr.io/distroless/python3-debian12 ships Debian 12's python3 (3.11) at
# /usr/bin, so the builder uses Debian 12's python3 too. A venv built on
# another Python (say python:3.12-slim) points at an interpreter that
# doesn't exist at runtime, and its compiled wheels target the wrong ABI:
# the container cannot start.

# ---------- builder ----------
FROM debian:12-slim AS builder

RUN apt-get update \
    && apt-get install --yes --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

# Pinned; keep it at or above the uv version that writes uv.lock.
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON=/usr/bin/python3 \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
COPY src ./src

# Install the project as a regular package (not editable) so the runtime
# stage needs only the venv, not the source tree.
RUN uv sync --locked --no-dev --no-editable

# ---------- runtime ----------
# Distroless-python keeps the runtime image minimal — no shell, no package
# manager, no CVE surface from unused binaries.
FROM gcr.io/distroless/python3-debian12:nonroot AS runtime

LABEL org.opencontainers.image.title="mcp-server-roboflow" \
      org.opencontainers.image.description="Hardened MCP server for the Roboflow API." \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/MayankD409/Roboflow-MCP-Server"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    VIRTUAL_ENV=/app/.venv

# Root-owned and read-only for the nonroot user that runs the server.
COPY --from=builder /app/.venv /app/.venv

WORKDIR /app
USER nonroot

# The default entrypoint runs the MCP server on stdio. Operators wire this
# into their MCP client exactly like `uvx mcp-server-roboflow` on a normal
# host — just with `docker run -i` as the command.
ENTRYPOINT ["/app/.venv/bin/mcp-server-roboflow"]
