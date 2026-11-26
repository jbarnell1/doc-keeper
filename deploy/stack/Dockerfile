# Keeper container (ADR-046): web, with the worker and MCP server as its children (ADR-010).
# Built on lab from a copy of the repo (deploy/stack/deploy.sh). Base images come from
# Docker Hub only: pulls from ghcr.io timed out on the media PC.
FROM docker:29-cli AS docker-cli
FROM restic/restic:0.19.1 AS restic
FROM rclone/rclone:1.71 AS rclone

FROM python:3.12-slim
# docker + compose: pl.sh runs the vault's export and integrity check (docker compose exec).
# restic + rclone: the nightly backup to this PC and to B2 (ADR-005, ADR-035).
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker-cli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
COPY --from=restic /usr/bin/restic /usr/local/bin/restic
COPY --from=rclone /usr/local/bin/rclone /usr/local/bin/rclone
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir uv==0.11.18

WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy PATH=/opt/venv/bin:$PATH
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev

# Loopback only inside the sidecar's network: tailscale serve is the one way in (ADR-011, ADR-046).
CMD ["sh", "-c", "python -m doc_keeper.cli migrate && exec uvicorn doc_keeper.web.app:create_app --factory --host 127.0.0.1 --port 8021 --root-path /docs --proxy-headers --forwarded-allow-ips 127.0.0.1 --log-level warning"]
