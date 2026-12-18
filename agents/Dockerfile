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
RUN groupadd --system agent && useradd --system --gid agent --home /srv agent
COPY --from=deps /install /usr/local
COPY --chown=agent:agent aiep_agents ./aiep_agents
ENV PYTHONPATH=/srv
USER agent
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8080/health')"
CMD ["python", "-m", "aiep_agents.supervisor"]
