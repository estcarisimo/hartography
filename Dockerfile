FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv

FROM mcr.microsoft.com/playwright/python:v1.66.0-resolute@sha256:73e83cde05efdacc086fca2b01b9b046ee52ad957c900e10586336d30a1d7cfd

COPY --from=uv /uv /usr/local/bin/uv

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY security/seccomp-chromium.json /usr/share/hartography/seccomp-chromium.json
RUN uv sync --locked --no-dev --no-editable \
    && mkdir /out \
    && chown pwuser:pwuser /out \
    && mkdir -m 1777 /cache

ENV HARTOGRAPHY_CACHE_DIR=/cache
LABEL org.opencontainers.image.source=https://github.com/estcarisimo/hartography

ENV HOME=/tmp
USER pwuser
WORKDIR /out
ENTRYPOINT ["hartography"]
CMD ["--help"]
