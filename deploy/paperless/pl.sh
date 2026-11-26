#!/usr/bin/env bash
# Control the Paperless vault (run inside WSL). Usage:
#   pl.sh init                 create folders + secret key (once), then start
#   pl.sh up|down|ps|logs|pull start, stop, status, follow logs, fetch the pinned images
#   pl.sh users <owner-login>  create the owner (tailnet SSO, no password) and the keeper
#                              service user; store keeper's API token in ~/.doc-keeper.env
#   pl.sh manage <args...>     run a Paperless management command
# Secrets are written to files with mode 600 and never printed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export DK_PAPERLESS_ROOT="${DK_PAPERLESS_ROOT:-$HOME/doc-keeper-data/paperless}"
export DK_PAPERLESS_EXPORT="${DK_PAPERLESS_EXPORT:-/mnt/c/doc_keeper_data/paperless-export}"
export DK_PAPERLESS_SECRETS="${DK_PAPERLESS_SECRETS:-$HOME/.config/doc-keeper/paperless.secrets.env}"
KEEPER_ENV="${KEEPER_ENV:-$HOME/.doc-keeper.env}"

# In production (lab) the vault is part of the docs stack (ADR-046): DK_PAPERLESS_COMPOSE names it.
compose() { docker compose -f "${DK_PAPERLESS_COMPOSE:-$HERE/docker-compose.yml}" "$@"; }

set_env_var() {  # set_env_var FILE KEY VALUE (replace or append, keep mode 600)
  local file="$1" key="$2" value="$3"
  touch "$file" && chmod 600 "$file"
  grep -v "^${key}=" "$file" > "$file.tmp" || true
  printf '%s=%s\n' "$key" "$value" >> "$file.tmp"
  mv "$file.tmp" "$file" && chmod 600 "$file"
}

wait_healthy() {
  local cid
  for _ in $(seq 1 90); do
    cid="$(compose ps -q webserver)"
    if [ -n "$cid" ] && [ "$(docker inspect -f '{{.State.Health.Status}}' "$cid" 2>/dev/null)" = "healthy" ]; then
      echo "paperless is healthy"; return 0
    fi
    sleep 4
  done
  echo "paperless did not become healthy; see: pl.sh logs" >&2; return 1
}

cmd_init() {
  mkdir -p "$DK_PAPERLESS_ROOT"/{data,media,consume,valkey} "$DK_PAPERLESS_EXPORT" \
           "$(dirname "$DK_PAPERLESS_SECRETS")"
  if [ ! -s "$DK_PAPERLESS_SECRETS" ]; then
    umask 077
    printf 'PAPERLESS_SECRET_KEY=%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(64))')" \
      > "$DK_PAPERLESS_SECRETS"
    echo "created $DK_PAPERLESS_SECRETS"
  fi
  cmd_up
}

cmd_up() { compose up -d && wait_healthy; }

cmd_users() {
  local owner="${1:?owner login required, e.g. you@example.com}"
  # Superusers bypass per-object permissions, so documents uploaded by keeper are visible to
  # the owner. The owner gets an unusable password: sign-in is only via the tailnet header.
  local token
  token="$(compose exec -T -e DK_OWNER="$owner" webserver python3 manage.py shell -c '
import os
from django.contrib.auth.models import User
from rest_framework.authtoken.models import Token
owner, _ = User.objects.get_or_create(username=os.environ["DK_OWNER"])
owner.is_superuser = owner.is_staff = True
if owner.has_usable_password():
    owner.set_unusable_password()
owner.save()
keeper, _ = User.objects.get_or_create(username="keeper")
keeper.is_superuser = keeper.is_staff = True
keeper.set_unusable_password()
keeper.save()
print(Token.objects.get_or_create(user=keeper)[0].key)
' | tail -n 1 | tr -d '\r')"
  if [[ ! "$token" =~ ^[0-9a-f]{40}$ ]]; then
    echo "could not read the keeper token" >&2; return 1
  fi
  set_env_var "$KEEPER_ENV" DK_PAPERLESS_TOKEN "$token"
  echo "owner '$owner' and service user 'keeper' ready; token stored in $KEEPER_ENV"
}

case "${1:-}" in
  init) cmd_init ;;
  up) cmd_up ;;
  down) compose down ;;
  ps) compose ps ;;
  logs) compose logs -f --tail 100 ;;
  pull) compose pull ;;
  users) shift; cmd_users "$@" ;;
  manage) shift; compose exec -T webserver python3 manage.py "$@" ;;
  *) sed -n '2,9p' "$0"; exit 2 ;;
esac
