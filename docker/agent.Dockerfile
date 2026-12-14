# syntax=docker/dockerfile:1
# linux/arm64, the Runtime's architecture. On an x86-64 host the build runs under QEMU
# emulation: `make arm64` once per boot.

# Base images: literal tag@sha256 (not ARGs) so Dependabot can bump them.
FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

FROM python:3.13.18-slim-bookworm@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON_PREFERENCE=only-system \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY config ./config
# The agent runs as a user that is not root and has no write access to its own code.
RUN uv sync --frozen --no-dev \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin agent
USER 10001

# The Runtime calls POST /invocations and GET /ping on this port.
EXPOSE 8080
# opentelemetry-instrument (aws-opentelemetry-distro) configures the export of spans before the
# agent starts; what is exported is decided by the Runtime's environment variables (stack.py).
CMD ["/app/.venv/bin/opentelemetry-instrument", "/app/.venv/bin/python", "-m", "team_assistant.app"]
