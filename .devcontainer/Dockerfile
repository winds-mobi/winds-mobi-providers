FROM python:3.13.13-slim-trixie

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /bin/

RUN apt-get update && \
    apt-get --yes --no-install-recommends install \
        build-essential \
        curl \
        git \
        pkg-config \
        libpq5 \
        libpq-dev \
        libmariadb3 \
        libmariadb-dev && \
    rm -rf /var/lib/apt/lists/*

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /workspaces/winds-mobi-providers
