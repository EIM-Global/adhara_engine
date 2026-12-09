#!/usr/bin/env bash
# Build-time installer for the Adhara Engine marketplace image (AWS AMI / GCE image).
#
# Run as root by Packer on a fresh Ubuntu 24.04 LTS instance, with the source
# tree unpacked at $SRC (default /tmp/adhara-src). It:
#   1. patches the OS (marketplace scans reject known CVEs),
#   2. installs Docker Engine + Compose,
#   3. installs the engine at /opt/adhara-engine and builds/pulls every image,
#      so first boot needs no downloads,
#   4. installs the systemd units that configure the engine on first boot.
#
# It writes NO secrets: every password, key and the setup code is generated on
# the buyer's instance by firstboot.sh.
set -euo pipefail

SRC="${SRC:-/tmp/adhara-src}"
DEST=/opt/adhara-engine
INSTALL_STORAGE_PLUGIN="${INSTALL_STORAGE_PLUGIN:-true}"
export DEBIAN_FRONTEND=noninteractive

log() { echo "[adhara-install] $*"; }

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
[ -f "$SRC/docker-compose.yml" ] || { echo "no source tree at $SRC" >&2; exit 1; }

# cloud-init on a fresh instance may still hold the apt lock
cloud-init status --wait >/dev/null 2>&1 || true

log "Patching the OS"
apt-get update -q
apt-get -y -q -o Dpkg::Options::=--force-confold full-upgrade
apt-get install -y -q ca-certificates curl gnupg jq make openssl fuse3 unattended-upgrades

log "Installing Docker"
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg
chmod a+r /etc/apt/keyrings/docker.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update -q
apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

# Rotate container logs so a busy site can't fill the disk.
cat > /etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "20m", "max-file": "5" }
}
EOF
systemctl restart docker

# Security updates keep installing after launch.
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF

# SSH: keys only, no root password login (marketplace policy).
cat > /etc/ssh/sshd_config.d/60-adhara.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
PermitEmptyPasswords no
EOF

log "Installing the engine at $DEST"
rm -rf "$DEST"
mkdir -p "$DEST"
cp -a "$SRC/." "$DEST/"
rm -rf "$DEST/.git" "$DEST/.env" "$DEST/ui/node_modules"
find "$DEST" -name __pycache__ -type d -prune -exec rm -rf {} +
install -m 0755 "$DEST/marketplace/common/firstboot.sh" /usr/local/sbin/adhara-firstboot
install -m 0755 "$DEST/marketplace/common/adhara-info.sh" /usr/local/bin/adhara-info
install -m 0644 "$DEST/marketplace/common/adhara-engine.service" /etc/systemd/system/
install -m 0755 "$DEST/marketplace/common/motd.sh" /etc/update-motd.d/90-adhara-engine
mkdir -p /var/lib/adhara

log "Building and pulling images (no secrets: placeholder env only for compose)"
BUILD_ENV=$(mktemp)
cat > "$BUILD_ENV" <<'EOF'
POSTGRES_PASSWORD=build-placeholder
ENGINE_SECRET_KEY=build-placeholder
MINIO_ACCESS_KEY=build-placeholder
MINIO_SECRET_KEY=build-placeholder
GRAFANA_PASSWORD=build-placeholder
ZITADEL_MASTERKEY=build-placeholder-build-placeholder
ZITADEL_DB_PASSWORD=build-placeholder
EOF
(cd "$DEST" && docker compose --env-file "$BUILD_ENV" build --pull \
  && docker compose --env-file "$BUILD_ENV" pull --ignore-buildable)
rm -f "$BUILD_ENV"
# Base images site builds commonly start from: first builds are faster.
for img in python:3.12-slim node:20-alpine nginx:alpine alpine:3.20; do
  docker pull -q "$img" || true
done

if [ "$INSTALL_STORAGE_PLUGIN" = "true" ]; then
  log "Installing the rclone volume plugin (S3 / GCS bucket mounts)"
  "$DEST/scripts/install-storage-plugin.sh" || log "WARNING: storage plugin not installed; buckets still work in env mode"
fi

systemctl daemon-reload
systemctl enable adhara-engine.service

# Record what was built, for support and the listing's version notes.
{
  echo "ADHARA_IMAGE_BUILT_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "ADHARA_SOURCE_VERSION=${ADHARA_SOURCE_VERSION:-unknown}"
  echo "DOCKER_VERSION=$(docker version --format '{{.Server.Version}}')"
} > "$DEST/IMAGE_VERSION"

log "Done. Run cleanup.sh last, right before the image is captured."
