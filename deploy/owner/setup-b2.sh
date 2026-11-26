#!/usr/bin/env bash
# Owner step: connect Doc Keeper's nightly backup to its own Backblaze B2 bucket (ADR-009).
# Run in WSL as yourself (no sudo):   bash /mnt/c/doc_keeper/deploy/owner/setup-b2.sh
#
# Before running, in the Backblaze web console:
#   1. Create a PRIVATE bucket (default name below), Default Encryption on.
#      Lifecycle: "Keep prior versions for this number of days: 30" so a bad night can be undone.
#   2. App Keys -> Add a New Application Key: access to THIS bucket only, Read and Write.
#      Copy the keyID and applicationKey (the key is shown once).
#
# What it does: stores the key in rclone's config (mode 600, never printed), points Keeper at
# rclone:b2-doc-keeper:<bucket>/restic, runs the first backup (which creates the encrypted
# repository with the same restic password as the local one) and restarts Keeper.
# Re-running is safe: it replaces the remote's key and keeps everything else.
set -euo pipefail

REMOTE=b2-doc-keeper
ENV_FILE="$HOME/.doc-keeper.env"
REPO_DIR=/mnt/c/doc_keeper

command -v rclone >/dev/null || { echo "rclone is missing: sudo apt install rclone"; exit 1; }

read -r -p "Bucket name [my-doc-keeper]: " bucket
bucket="${bucket:-my-doc-keeper}"
read -r -p "keyID: " key_id
read -r -s -p "applicationKey (hidden): " app_key
echo
[ -n "$key_id" ] && [ -n "$app_key" ] || { echo "keyID and applicationKey are both needed"; exit 1; }

rclone config delete "$REMOTE" >/dev/null 2>&1 || true
rclone config create "$REMOTE" b2 account "$key_id" key "$app_key" hard_delete false >/dev/null
chmod 600 "$HOME/.config/rclone/rclone.conf"
unset app_key

echo "Checking the key can reach the bucket..."
if ! rclone lsf "$REMOTE:$bucket" --max-depth 1 >/dev/null; then
  echo "Could not list $bucket with that key. Check the bucket name and that the key is for it."
  exit 1
fi

repo="rclone:$REMOTE:$bucket/restic"
touch "$ENV_FILE" && chmod 600 "$ENV_FILE"
grep -v '^DK_RESTIC_B2_REPO=' "$ENV_FILE" >"$ENV_FILE.new" || true
echo "DK_RESTIC_B2_REPO=$repo" >>"$ENV_FILE.new"
chmod 600 "$ENV_FILE.new" && mv "$ENV_FILE.new" "$ENV_FILE"

echo "Running a backup now (first upload to B2 may take a while)..."
cd "$REPO_DIR"
# shellcheck source=/dev/null
source deploy/env.sh
uv run dk backup now
uv run dk backup verify --repo "Backblaze B2"
bash deploy/keeper.sh restart >/dev/null
echo
echo "Done. Nightly backups now go to this PC and to B2 ($repo)."
echo "Keep the restic password (~/.config/doc-keeper/restic-password) in your password manager:"
echo "without it neither copy can be read."
