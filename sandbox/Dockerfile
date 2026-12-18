# syntax=docker/dockerfile:1
# One image, two services: the sandbox runner (default CMD) and the egress proxy (python -m aiep_sandbox.proxy).
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv

FROM base AS deps
COPY pyproject.toml ./
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > /tmp/req.txt \
    && pip install --prefix=/install -r /tmp/req.txt

FROM base AS runtime
RUN groupadd --system app && useradd --system --gid app --home /srv app
COPY --from=deps /install /usr/local
COPY --chown=app:app aiep_sandbox ./aiep_sandbox
ENV PYTHONPATH=/srv
# The runner needs the Docker socket; compose adds the socket's group with group_add. The proxy needs nothing.
USER app
EXPOSE 8080 3128
CMD ["python", "-m", "aiep_sandbox"]
