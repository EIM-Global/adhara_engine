#!/usr/bin/env bash
# Configure and start Adhara Engine on a marketplace instance. Runs on every boot
# (adhara-engine.service); safe to run again.
#
# First boot:
#   - generates every secret (database password, engine key, …) into .env,
#   - sets the one-time SETUP CODE the buyer uses to create the first admin:
#       AWS:     the EC2 instance ID (as AWS Marketplace recommends)
#       GCP:     the "adhara-setup-code" instance metadata value set by the
#                deployment (shown on its deployment page); generated if absent
#       other:   random
#     The code is also kept in /root/adhara-setup-code; only its SHA-256 goes
#     to the engine.
# Every boot:
#   - updates the public IP / default sslip.io domain (a stopped and started
#     instance can get a new IP),
#   - starts the containers and applies database migrations.
#
# Optional settings, read from /etc/adhara/config (KEY=value lines, e.g. written
# by EC2 user data) or GCP instance metadata attributes (lower-case, dashes):
#   PLATFORM_DOMAIN / platform-domain   domain sites are served under
#   ACME_EMAIL      / acme-email        Let's Encrypt contact email
#   STORAGE_HOST_ROOTS / storage-host-roots
set -euo pipefail

# (paths overridable for testing only)
DIR=${ADHARA_DIR:-/opt/adhara-engine}
ENV_FILE=$DIR/.env
STATE=${ADHARA_STATE_DIR:-/var/lib/adhara}
CODE_FILE=${ADHARA_CODE_FILE:-/root/adhara-setup-code}
mkdir -p "$STATE"
umask 077

log() { echo "[adhara] $*"; logger -t adhara-engine "$*" 2>/dev/null || true; }

# ── Cloud detection (IMDSv2 on AWS, metadata server on GCP) ───────

AWS_TOKEN=""
aws_md() {
  curl -fsS --max-time 3 -H "X-aws-ec2-metadata-token: $AWS_TOKEN" \
    "http://169.254.169.254/latest/meta-data/$1" 2>/dev/null || true
}
gcp_md() {
  curl -fsS --max-time 3 -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/$1" 2>/dev/null || true
}

CLOUD=other
if AWS_TOKEN=$(curl -fsS --max-time 3 -X PUT "http://169.254.169.254/latest/api/token" \
      -H "X-aws-ec2-metadata-token-ttl-seconds: 300" 2>/dev/null) && [ -n "$AWS_TOKEN" ]; then
  CLOUD=aws
elif [ "$(curl -fsS --max-time 3 -H 'Metadata-Flavor: Google' -o /dev/null -w '%{http_code}' \
      http://metadata.google.internal/computeMetadata/v1/instance/id 2>/dev/null)" = "200" ]; then
  CLOUD=gcp
fi

# Optional user settings
declare -A OPT=()
if [ -f /etc/adhara/config ]; then
  while IFS='=' read -r k v; do
    if [[ "$k" =~ ^[A-Z_]+$ ]]; then OPT[$k]="$v"; fi
  done < <(grep -E '^[A-Z_]+=' /etc/adhara/config || true)
fi
if [ "$CLOUD" = gcp ]; then
  for k in PLATFORM_DOMAIN ACME_EMAIL STORAGE_HOST_ROOTS; do
    attr=$(echo "$k" | tr 'A-Z_' 'a-z-')
    v=$(gcp_md "instance/attributes/$attr")
    if [ -n "$v" ]; then OPT[$k]="$v"; fi
  done
fi

# ── Addresses ────────────────────────────────────────────────────

case "$CLOUD" in
  aws)
    PUBLIC_IP=$(aws_md public-ipv4)
    PRIVATE_IP=$(aws_md local-ipv4)
    ;;
  gcp)
    PUBLIC_IP=$(gcp_md instance/network-interfaces/0/access-configs/0/external-ip)
    PRIVATE_IP=$(gcp_md instance/network-interfaces/0/ip)
    ;;
  *)
    PUBLIC_IP=$(curl -fsS --max-time 3 https://checkip.amazonaws.com 2>/dev/null | tr -d '[:space:]' || true)
    PRIVATE_IP=$(hostname -I | awk '{print $1}')
    ;;
esac
HOST_IP="${PUBLIC_IP:-$PRIVATE_IP}"

set_env() {  # set_env KEY VALUE — replace or append in .env
  local k=$1 v=$2
  if grep -q "^$k=" "$ENV_FILE"; then
    sed -i "s|^$k=.*|$k=${v//|/\\|}|" "$ENV_FILE"
  else
    echo "$k=$v" >> "$ENV_FILE"
  fi
}
get_env() { grep "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- || true; }
rand() { openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c "${1:-32}"; }

# ── First boot: secrets and setup code ───────────────────────────

if [ ! -s "$ENV_FILE" ]; then
  log "First boot on $CLOUD: generating secrets"
  case "$CLOUD" in
    aws)
      CODE=$(aws_md instance-id)
      HINT="your EC2 instance ID (EC2 console → Instances, e.g. i-0abc…)"
      ;;
    gcp)
      CODE=$(gcp_md instance/attributes/adhara-setup-code)
      HINT="shown on the deployment page in the Google Cloud console"
      if [ -z "$CODE" ]; then
        CODE=$(rand 24)
        HINT="run 'sudo cat $CODE_FILE' on the VM"
      fi
      ;;
    *)
      CODE=$(rand 24)
      HINT="run 'sudo cat $CODE_FILE' on the server"
      ;;
  esac
  [ -n "$CODE" ] || { CODE=$(rand 24); HINT="run 'sudo cat $CODE_FILE' on the server"; }
  printf '%s\n' "$CODE" > "$CODE_FILE"
  chmod 600 "$CODE_FILE"

  cat > "$ENV_FILE" <<EOF
# Generated on first boot by marketplace/common/firstboot.sh — keep private.
ENGINE_SECRET_KEY=$(openssl rand -base64 48 | tr -d '\n')
POSTGRES_PASSWORD=$(rand 32)
MINIO_ACCESS_KEY=$(openssl rand -hex 12)
MINIO_SECRET_KEY=$(rand 32)
GRAFANA_PASSWORD=$(rand 24)
ZITADEL_MASTERKEY=$(rand 32)
ZITADEL_DB_PASSWORD=$(rand 32)
SETUP_CODE_SHA256=$(printf '%s' "$CODE" | sha256sum | cut -d' ' -f1)
SETUP_CODE_HINT=$HINT
ADHARA_CLOUD=$CLOUD
EOF
  chmod 600 "$ENV_FILE"
  unset CODE
fi

# ── Every boot: addresses and optional settings ──────────────────

set_env ADHARA_HOST "$HOST_IP"
if [ -n "$PUBLIC_IP" ]; then set_env ENGINE_PUBLIC_IP "$PUBLIC_IP"; fi
CURRENT_DOMAIN=$(get_env PLATFORM_DOMAIN)
if [ -n "${OPT[PLATFORM_DOMAIN]:-}" ]; then
  set_env PLATFORM_DOMAIN "${OPT[PLATFORM_DOMAIN]}"
elif [ -n "$PUBLIC_IP" ] && { [ -z "$CURRENT_DOMAIN" ] || [[ "$CURRENT_DOMAIN" == *.sslip.io ]]; }; then
  # Zero-config wildcard DNS: site.workspace.tenant.<ip>.sslip.io resolves to the IP.
  set_env PLATFORM_DOMAIN "$PUBLIC_IP.sslip.io"
fi
for k in ACME_EMAIL STORAGE_HOST_ROOTS; do
  if [ -n "${OPT[$k]:-}" ]; then set_env "$k" "${OPT[$k]}"; fi
done

# ── Start ────────────────────────────────────────────────────────

cd "$DIR"
log "Starting containers"
docker compose up -d --remove-orphans
for _ in $(seq 1 60); do
  docker compose exec -T db pg_isready -U engine -d adhara_engine >/dev/null 2>&1 && break
  sleep 2
done
log "Applying database migrations"
for i in 1 2 3 4 5; do
  docker compose exec -T api alembic upgrade head && break
  [ "$i" = 5 ] && { log "migrations failed"; exit 1; }
  sleep 5
done
for _ in $(seq 1 60); do
  curl -fsS --max-time 3 http://127.0.0.1:8000/health >/dev/null 2>&1 && break
  sleep 2
done

URL="http://$HOST_IP"
echo "$URL" > "$STATE/url"
touch "$STATE/ready"
if [ "$CLOUD" = gcp ]; then
  # Visible with: gcloud compute instances get-guest-attributes VM --query-path=adhara/
  curl -fsS --max-time 3 -X PUT --data "$URL" -H "Metadata-Flavor: Google" \
    http://metadata.google.internal/computeMetadata/v1/instance/guest-attributes/adhara/url >/dev/null 2>&1 || true
  curl -fsS --max-time 3 -X PUT --data "ready" -H "Metadata-Flavor: Google" \
    http://metadata.google.internal/computeMetadata/v1/instance/guest-attributes/adhara/status >/dev/null 2>&1 || true
fi
log "Adhara Engine is ready at $URL"
