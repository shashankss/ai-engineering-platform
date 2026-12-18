# syntax=docker/dockerfile:1
# Build: docker compose builds this with an extra context `contracts` (../contracts).
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv

FROM base AS deps
COPY --from=contracts . /tmp/contracts
COPY pyproject.toml ./
RUN python -c "import tomllib; print('\n'.join(d for d in tomllib.load(open('pyproject.toml','rb'))['project']['dependencies'] if not d.startswith('aiep-contracts')))" > /tmp/req.txt \
    && pip install --prefix=/install /tmp/contracts -r /tmp/req.txt

FROM base AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
# Same uid as the sandbox user, so files the gateway writes are writable in the sandbox and vice versa.
RUN groupadd --system --gid 10001 tools && useradd --system --uid 10001 --gid tools --home /tmp tools \
    && mkdir -p /workspaces /gitdirs && chown tools:tools /workspaces /gitdirs
COPY --from=deps /install /usr/local
COPY --chown=tools:tools aiep_mcp ./aiep_mcp
ENV PYTHONPATH=/srv HOME=/tmp
USER tools
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8080/health')"
CMD ["python", "-m", "aiep_mcp"]
