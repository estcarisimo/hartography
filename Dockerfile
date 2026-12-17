FROM ghcr.io/astral-sh/uv:0.11.32@sha256:df4cae8f3a96d175e2e5f992e597550000edbe78fdc2594d5cd8de1a217f504c AS uv

FROM mcr.microsoft.com/playwright/python:v1.66.0-resolute@sha256:73e83cde05efdacc086fca2b01b9b046ee52ad957c900e10586336d30a1d7cfd

COPY --from=uv /uv /usr/local/bin/uv

ENV HARTOGRAPHY_CACHE_DIR=/cache \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable \
    && mkdir /out /cache \
    && chown pwuser:pwuser /out \
    && chmod 1777 /cache

USER pwuser
WORKDIR /out
ENTRYPOINT ["hartography"]
CMD ["--help"]
