FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:$PATH" \
    ECG_DATA_DIR=/var/lib/electric-castle-gw
RUN mkdir -p /var/lib/electric-castle-gw && chown 1001 /var/lib/electric-castle-gw
USER 1001
EXPOSE 8000 8001
# Mount the configuration at /etc/electric-castle-gw/gateway.toml.
# In a container set [admin] host = "0.0.0.0" and restrict port 8001 at the network level.
CMD ["electric-castle-gw", "--config", "/etc/electric-castle-gw/gateway.toml", "serve"]
