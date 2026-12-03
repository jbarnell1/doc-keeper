#!/usr/bin/env bash
# Deploy Keeper's committed code to the docs stack (ADR-046). Run on the dev machine, in WSL or
# Git Bash (Git Bash for a Claude worktree, whose .git file holds a Windows path):
#   deploy/stack/deploy.sh [ref]     (default HEAD)
# Copies `git archive` of the ref into /srv/stacks/docs/src on lab (ADR-047), puts compose.yaml
# and check.sh next to it, rebuilds the Keeper image and restarts what changed. Data, secrets and
# .env in the stack folder are never touched.
#
# The target comes from DK_DEPLOY_HOST (user@host for SSH), set in the environment or in
# deploy/stack/deploy.local.sh next to this script (gitignored, sourced if present).
set -euo pipefail
ref="${1:-HEAD}"
cd "$(git rev-parse --show-toplevel)"
# shellcheck source=/dev/null
[ -f deploy/stack/deploy.local.sh ] && . deploy/stack/deploy.local.sh
if [ -z "${DK_DEPLOY_HOST:-}" ]; then
  echo "DK_DEPLOY_HOST is not set: export DK_DEPLOY_HOST=user@server, or put that line in" >&2
  echo "deploy/stack/deploy.local.sh (gitignored)." >&2
  exit 1
fi
# The dev machine's Windows user holds the key the server trusts. Prefer Git for Windows' OpenSSH
# (10.x): it negotiates the post-quantum hybrid key exchange (mlkem768x25519). Windows' own
# OpenSSH 9.5 cannot, so it is only the fallback. DK_SSH overrides both.
SSH=${DK_SSH:-}
for candidate in "/c/Program Files/Git/usr/bin/ssh.exe" "/mnt/c/Program Files/Git/usr/bin/ssh.exe" \
  /mnt/c/Windows/System32/OpenSSH/ssh.exe /c/Windows/System32/OpenSSH/ssh.exe; do
  [ -n "$SSH" ] && break
  [ -x "$candidate" ] && SSH=$candidate
done
[ -n "$SSH" ] || SSH=ssh
remote() {
  "$SSH" -o BatchMode=yes "$DK_DEPLOY_HOST" \
    "sudo /srv/stacks/_tools/remote-run.sh $(printf '%s' "$1" | base64 -w0)" \
    2> >(grep -v -i 'post-quantum\|store now\|upgraded' >&2)
}
echo "deploying $(git rev-parse --short "$ref") to lab"
git archive --format=tar "$ref" | remote "set -e
  mkdir -p /srv/stacks/docs && cd /srv/stacks/docs
  rm -rf src.new && mkdir src.new && tar -C src.new -xf -
  rm -rf src && mv src.new src
  cp src/deploy/stack/compose.yaml src/deploy/stack/check.sh . && chmod +x check.sh
  docker compose build -q keeper
  docker compose up -d --quiet-pull
  for i in \$(seq 1 30); do ./check.sh </dev/null && echo 'check passed' && exit 0; sleep 10; done
  echo 'check failed' >&2; exit 1"
