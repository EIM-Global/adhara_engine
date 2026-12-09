#!/usr/bin/env bash
# Install the rclone Docker volume plugin so Adhara Engine can mount S3 and
# Google Cloud Storage buckets into site containers as folders.
#
# Without it, buckets still work in "env" mode: the app gets the bucket's
# credentials as environment variables and talks to the bucket API itself.
#
# Usage (on the engine host, as root or with sudo):
#   scripts/install-storage-plugin.sh            # install / enable
#   scripts/install-storage-plugin.sh --remove   # disable and remove
#
# Settings (env vars):
#   RCLONE_PLUGIN_ALIAS   plugin name the engine uses (default: rclone; the
#                         engine's STORAGE_RCLONE_PLUGIN setting must match)
#   RCLONE_PLUGIN_IMAGE   default: rclone/docker-volume-rclone:<arch>
set -euo pipefail

ALIAS="${RCLONE_PLUGIN_ALIAS:-rclone}"
BASE=/var/lib/docker-plugins/rclone

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  command -v sudo >/dev/null || { echo "Run as root (or install sudo)." >&2; exit 1; }
  SUDO="sudo"
fi

if [ "${1:-}" = "--remove" ]; then
  if docker plugin inspect "$ALIAS" >/dev/null 2>&1; then
    docker plugin disable -f "$ALIAS" || true
    docker plugin rm -f "$ALIAS"
    echo "Removed the $ALIAS plugin. Sites with bucket mounts will fail to deploy until those mounts are removed or switched to env mode."
  else
    echo "The $ALIAS plugin is not installed."
  fi
  exit 0
fi

case "$(uname -m)" in
  x86_64|amd64) ARCH=amd64 ;;
  aarch64|arm64) ARCH=arm64 ;;
  armv7l) ARCH=arm-v7 ;;
  *) echo "Unsupported CPU architecture: $(uname -m)" >&2; exit 1 ;;
esac
IMAGE="${RCLONE_PLUGIN_IMAGE:-rclone/docker-volume-rclone:$ARCH}"

command -v docker >/dev/null || { echo "Docker is not installed." >&2; exit 1; }

# FUSE: the plugin mounts buckets through /dev/fuse.
if [ ! -e /dev/fuse ]; then
  echo "Installing FUSE..."
  if command -v apt-get >/dev/null; then
    $SUDO apt-get update -qq && $SUDO apt-get install -y -qq fuse3 || $SUDO apt-get install -y -qq fuse
  elif command -v dnf >/dev/null; then
    $SUDO dnf install -y -q fuse3 || $SUDO dnf install -y -q fuse
  elif command -v yum >/dev/null; then
    $SUDO yum install -y -q fuse
  elif command -v apk >/dev/null; then
    $SUDO apk add -q fuse3
  fi
  $SUDO modprobe fuse 2>/dev/null || true
fi
[ -e /dev/fuse ] || { echo "/dev/fuse is missing: enable FUSE on this host (on a VM or LXC container, allow the fuse device)." >&2; exit 1; }

# The plugin keeps its config and VFS cache here; it fails to start without them.
$SUDO mkdir -p "$BASE/config" "$BASE/cache"

if docker plugin inspect "$ALIAS" >/dev/null 2>&1; then
  if [ "$(docker plugin inspect -f '{{.Enabled}}' "$ALIAS")" != "true" ]; then
    docker plugin enable "$ALIAS"
  fi
  echo "The $ALIAS plugin is already installed and enabled."
else
  echo "Installing $IMAGE as '$ALIAS'..."
  if ! docker plugin install "$IMAGE" args="-v" --alias "$ALIAS" --grant-all-permissions; then
    # A failed first start leaves the plugin installed but disabled
    if docker plugin inspect "$ALIAS" >/dev/null 2>&1; then
      docker plugin enable "$ALIAS"
    else
      exit 1
    fi
  fi
fi

docker plugin ls --filter "capability=volumedriver"
echo
echo "Done. Bucket connections can now use mode 'mount' (check: adhara-engine storage capabilities)."
[ "$ALIAS" = "rclone" ] || echo "Set STORAGE_RCLONE_PLUGIN=$ALIAS for the engine api and worker."
