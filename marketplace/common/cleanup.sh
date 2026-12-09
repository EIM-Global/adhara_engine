#!/usr/bin/env bash
# Last step before the image is captured: remove everything specific to the
# build instance, so each buyer's instance starts clean and no keys, secrets or
# history ship in the image (AWS Marketplace AMI policy / Google image guidance).
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }

DIR=/opt/adhara-engine

# The engine must not have been configured on the build instance.
systemctl stop adhara-engine.service 2>/dev/null || true
if [ -n "$(docker ps -aq --filter label=com.docker.compose.project=adhara-engine)" ]; then
  (cd "$DIR" && docker compose down -v --remove-orphans) || true
fi
rm -f "$DIR/.env" /root/adhara-setup-code
rm -rf /var/lib/adhara/*
docker volume ls -q --filter label=com.docker.compose.project=adhara-engine | xargs -r docker volume rm
docker builder prune -af >/dev/null 2>&1 || true

# Build source and package caches
rm -rf /tmp/adhara-src /tmp/adhara-src.tar.gz
apt-get -y -q autoremove --purge
apt-get -y -q clean
rm -rf /var/lib/apt/lists/*

# SSH: no authorized keys (incl. the build's temporary key) and no host keys;
# cloud-init / ssh regenerate host keys on first boot.
find / -xdev -name authorized_keys -path '*/.ssh/*' -type f -print -delete 2>/dev/null || true
rm -f /etc/ssh/ssh_host_*

# Shell history, logs, cloud-init state, machine identity
find /root /home -maxdepth 2 -name '.*_history' -type f -delete 2>/dev/null || true
rm -rf /root/.cache /home/*/.cache
cloud-init clean --logs --seed 2>/dev/null || true
journalctl --rotate >/dev/null 2>&1 || true
journalctl --vacuum-time=1s >/dev/null 2>&1 || true
find /var/log -type f \( -name '*.gz' -o -name '*.[0-9]' -o -name '*.old' \) -delete
find /var/log -type f -exec truncate -s 0 {} +
truncate -s 0 /etc/machine-id
rm -f /var/lib/dbus/machine-id

# Root must not have a usable password (cloud images ship it locked).
passwd -l root >/dev/null

sync
echo "[adhara-cleanup] Image is clean. Capture it now (no reboot)."
history -c 2>/dev/null || true
