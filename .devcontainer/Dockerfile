FROM python:3.13.13-slim-trixie

RUN apt-get update && \
    apt-get --yes --no-install-recommends install \
        build-essential \
        git \
        curl \
        pkg-config \
        libpq5 \
        libpq-dev \
        libmariadb3 \
        libmariadb-dev && \
    rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /bin/

WORKDIR /workspaces/winds-mobi-providers
