# syntax=docker/dockerfile:1

# HermClaw — Multi-stage Docker Build
# Supports: Linux amd64/arm64

# ── Stage 1: Build ──────────────────────────────────────────────
FROM python:3.12-slim AS builder

WORKDIR /build
COPY pyproject.toml README.md ./
COPY hermclaw/ hermclaw/

RUN pip install --no-cache-dir --prefix=/install .

# ── Stage 2: Runtime ────────────────────────────────────────────
FROM python:3.12-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg git curl ca-certificates && \
    rm -rf /var/lib/apt/lists/*

COPY --from=builder /install /usr/local

# Create non-root user
RUN useradd -m -s /bin/bash hermclaw
USER hermclaw
WORKDIR /home/hermclaw

# Create default directories
RUN mkdir -p .hermclaw/profiles/default/skills .hermclaw/profiles/default/workspace .hermclaw/logs

ENV HERMCLAW_HOME=/home/hermclaw/.hermclaw
EXPOSE 18789 18790

CMD ["hermclaw", "serve"]
