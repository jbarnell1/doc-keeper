#!/usr/bin/env bash
# Move WSL Ubuntu from Docker Desktop to Docker Engine so the Paperless vault starts at boot
# without anyone logging in (ADR-008, open question Q-4).
#
# Before running:
#   1. Docker Desktop > Settings > Resources > WSL integration: untick "Ubuntu", Apply & restart.
#      (Docker Desktop keeps working for Windows-side tools such as BuoyAI.)
#   2. In WSL:  sudo bash /mnt/c/doc_keeper/deploy/owner/install-docker-engine.sh
#
# What it does: installs docker-ce + compose plugin from Docker's official apt repository,
# enables the service under systemd, adds you to the docker group, and starts the vault again.
# The vault's data lives in plain folders, so nothing is copied or migrated.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "run with sudo" >&2; exit 1
fi
OWNER="${SUDO_USER:?run with sudo from your own account}"

if [ -L /usr/bin/docker ] && readlink /usr/bin/docker | grep -q docker-desktop; then
  echo "Docker Desktop's WSL integration is still on for this distro (step 1 above)." >&2
  exit 1
fi

. /etc/os-release
apt-get update -q
apt-get install -y -q ca-certificates curl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" > /etc/apt/sources.list.d/docker.list
apt-get update -q
apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

systemctl enable --now containerd docker
usermod -aG docker "$OWNER"

echo "Docker Engine $(docker version --format '{{.Server.Version}}') is running under systemd."
echo "Starting the vault on the new engine..."
sudo -u "$OWNER" -H bash -lc '/mnt/c/doc_keeper/deploy/paperless/pl.sh up'
echo "Done. After the next reboot, check: wsl -d Ubuntu -e docker ps"
