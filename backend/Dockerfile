# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app
WORKDIR /app

FROM base AS deps
# `contracts` is an extra build context (../contracts): the wire contracts shared with the agents.
COPY --from=contracts . /tmp/contracts
COPY pyproject.toml ./
# Install only the dependencies. Installing the project itself would put a stub `app` package in
# site-packages that shadows /app/app for console scripts such as `alembic` and `arq`.
RUN python -c "import tomllib; print('\n'.join(d for d in tomllib.load(open('pyproject.toml','rb'))['project']['dependencies'] if not d.startswith('aiep-contracts')))" > /tmp/req.txt \
    && pip install --prefix=/install /tmp/contracts -r /tmp/req.txt

FROM base AS runtime
RUN groupadd --system app && useradd --system --gid app --home /app app \
    && mkdir -p /data/artifacts && chown app:app /data/artifacts
COPY --from=deps /install /usr/local
COPY --chown=app:app app ./app
COPY --chown=app:app alembic ./alembic
COPY --chown=app:app alembic.ini ./
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/api/v1/health/live')"
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
