#!/bin/sh
# Passes when Keeper and Paperless both answer inside the stack and Keeper can reach the GPU.
cd "$(dirname "$0")" &&
docker compose exec -T keeper curl -fsS -m 5 http://127.0.0.1:8021/healthz >/dev/null </dev/null &&
docker compose exec -T keeper curl -s -m 5 -o /dev/null -w '%{http_code}' http://paperless-ts:8000/api/ </dev/null |
  grep -qE '^(200|302|401|403)$' &&
docker compose exec -T keeper sh -c 'curl -fsS -m 5 "$DK_GPU_STATUS_URL"' </dev/null >/dev/null
