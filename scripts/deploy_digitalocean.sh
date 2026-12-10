#!/usr/bin/env bash
set -euo pipefail

# ── Adhara Engine — DigitalOcean Deployment Wizard ───────────────────
# Fully automated deployment to a DigitalOcean Droplet running Ubuntu 24.04.
# Creates the SSH key, cloud firewall, Droplet and reserved IP (and DNS
# records when the domain is managed in DigitalOcean), installs Docker,
# clones the repo, and starts the engine.
#
# Prerequisites:
#   - doctl installed and authenticated:  doctl auth init
#     (https://docs.digitalocean.com/reference/doctl/how-to/install/)
#   - ssh, scp and ssh-keygen on your PATH
#
# Usage:
#   bash scripts/deploy_digitalocean.sh
#   DIGITALOCEAN_CONTEXT=work bash scripts/deploy_digitalocean.sh   # a named doctl auth context
#
# The script walks you through all options interactively.
# The Droplet is tagged adhara-deployment:<name>; the firewall applies to that
# tag. scripts/destroy_digitalocean.sh finds everything again from the tag.
# Re-running with the same name reuses existing resources instead of duplicating them.
#
# Already have an Ubuntu server (on DigitalOcean or anywhere)? Run
# scripts/deploy_ubuntu.sh on it instead.

# ── Colors & Helpers ─────────────────────────────────────────────────

BOLD="\033[1m"
DIM="\033[2m"
BLUE="\033[34m"
GREEN="\033[32m"
YELLOW="\033[33m"
RED="\033[31m"
CYAN="\033[36m"
RESET="\033[0m"

info()  { echo -e "${BLUE}▸${RESET} $1"; }
ok()    { echo -e "${GREEN}✔${RESET} $1"; }
warn()  { echo -e "${YELLOW}⚠${RESET} $1"; }
err()   { echo -e "${RED}✘${RESET} $1"; }
step()  { echo -e "\n${BOLD}${CYAN}── Step $1: $2 ${RESET}"; echo ""; }
banner() {
  echo ""
  echo -e "${BOLD}══════════════════════════════════════════════════════════════════${RESET}"
  echo -e "${BOLD}  Adhara Engine — DigitalOcean Deployment Wizard${RESET}"
  echo -e "${BOLD}══════════════════════════════════════════════════════════════════${RESET}"
  echo ""
}

ask() {
  local prompt="$1"
  local default="${2:-}"
  local answer
  if [ -n "$default" ]; then
    echo -en "${BOLD}${prompt}${RESET} ${DIM}[${default}]${RESET}: " >&2
    read -r answer
    echo "${answer:-$default}"
  else
    echo -en "${BOLD}${prompt}${RESET}: " >&2
    read -r answer
    echo "$answer"
  fi
}

ask_yn() {
  local prompt="$1"
  local default="${2:-y}"
  local answer
  if [ "$default" = "y" ]; then
    echo -en "${BOLD}${prompt}${RESET} ${DIM}[Y/n]${RESET}: " >&2
  else
    echo -en "${BOLD}${prompt}${RESET} ${DIM}[y/N]${RESET}: " >&2
  fi
  read -r answer
  answer="${answer:-$default}"
  [[ "$answer" =~ ^[Yy] ]]
}

ask_choice() {
  local prompt="$1"
  shift
  local options=("$@")
  local choice
  echo -e "${BOLD}${prompt}${RESET}" >&2
  for i in "${!options[@]}"; do
    echo -e "  ${CYAN}$((i+1)))${RESET} ${options[$i]}" >&2
  done
  while true; do
    echo -en "${BOLD}Choice${RESET} ${DIM}[1]${RESET}: " >&2
    read -r choice
    choice="${choice:-1}"
    if [[ "$choice" =~ ^[0-9]+$ ]] && [ "$choice" -ge 1 ] && [ "$choice" -le "${#options[@]}" ]; then
      break
    fi
    echo -e "${RED}Enter a number between 1 and ${#options[@]}${RESET}" >&2
  done
  echo "${options[$((choice-1))]}"
}


# doctl with the optional named auth context.
dctl() {
  if [ -n "${DIGITALOCEAN_CONTEXT:-}" ]; then
    doctl --context "$DIGITALOCEAN_CONTEXT" "$@"
  else
    doctl "$@"
  fi
}

# ── Preflight Checks ────────────────────────────────────────────────

banner

info "Checking prerequisites..."

if ! command -v doctl &>/dev/null; then
  err "doctl not found. Install it: https://docs.digitalocean.com/reference/doctl/how-to/install/"
  exit 1
fi
ok "doctl found ($(doctl version 2>/dev/null | head -1))"

for bin in ssh scp ssh-keygen; do
  if ! command -v "$bin" &>/dev/null; then
    err "${bin} not found. Install an OpenSSH client."
    exit 1
  fi
done
ok "ssh / scp / ssh-keygen found"

if ! DO_ACCOUNT=$(dctl account get --format Email,Status --no-header 2>/dev/null); then
  err "doctl is not authenticated. Run: doctl auth init   (with a token from cloud.digitalocean.com/account/api/tokens)"
  exit 1
fi
read -r DO_EMAIL DO_STATUS <<< "$DO_ACCOUNT"
ok "DigitalOcean account: ${DO_EMAIL} (${DO_STATUS})"
[ -n "${DIGITALOCEAN_CONTEXT:-}" ] && ok "doctl context: ${DIGITALOCEAN_CONTEXT}"
if [ "$DO_STATUS" != "active" ]; then
  warn "Account status is '${DO_STATUS}'. Droplet creation may be refused until it is active."
fi

echo ""

# ── Step 1: Droplet Configuration ───────────────────────────────────

step 1 "Droplet Configuration"

VM_NAME=$(ask "Deployment / Droplet name" "adhara-engine")
if ! [[ "$VM_NAME" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]]; then
  err "Name must be lowercase letters, digits and hyphens (max 63 chars)."
  exit 1
fi

echo ""
REGION_CHOICE=$(ask_choice "Select a region:" \
  "nyc3 (New York)" \
  "sfo3 (San Francisco)" \
  "tor1 (Toronto)" \
  "ams3 (Amsterdam)" \
  "lon1 (London)" \
  "fra1 (Frankfurt)" \
  "sgp1 (Singapore)" \
  "syd1 (Sydney)" \
  "Enter custom region")

if [[ "$REGION_CHOICE" == "Enter custom region" ]]; then
  DO_REGION=$(ask "Region slug (see: doctl compute region list)")
else
  DO_REGION=$(echo "$REGION_CHOICE" | cut -d' ' -f1)
fi

echo ""
SIZE_CHOICE=$(ask_choice "Select Droplet size (list prices; disk is included in the size):" \
  "s-4vcpu-8gb   — 4 vCPU, 8 GB RAM, 160 GB SSD  (~\$48/mo,  5-15 sites)" \
  "s-8vcpu-16gb  — 8 vCPU, 16 GB RAM, 320 GB SSD (~\$96/mo,  15-50 sites)" \
  "g-4vcpu-16gb  — 4 dedicated vCPU, 16 GB RAM   (~\$126/mo, steady high CPU)" \
  "s-2vcpu-4gb   — 2 vCPU, 4 GB RAM, 80 GB SSD   (~\$24/mo,  token auth, a few sites)" \
  "Enter custom size slug")

if [[ "$SIZE_CHOICE" == "Enter custom size slug" ]]; then
  VM_SIZE=$(ask "Size slug (see: doctl compute size list)")
else
  VM_SIZE=$(echo "$SIZE_CHOICE" | awk '{print $1}')
fi

ENABLE_BACKUPS=false
if ask_yn "Enable weekly Droplet backups (+20% of the Droplet price)" "n"; then
  ENABLE_BACKUPS=true
fi

# ── Step 2: SSH Access ──────────────────────────────────────────────

step 2 "SSH Access"

KEY_CHOICE=$(ask_choice "SSH key:" \
  "Create a new key (saved to ~/.ssh/ and added to your DigitalOcean account)" \
  "Use a key already in your DigitalOcean account")

if [[ "$KEY_CHOICE" == Create* ]]; then
  KEY_MODE="create"
  KEY_NAME=$(ask "Key name" "${VM_NAME}-key")
  KEY_FILE=$(ask "Save private key to" "${HOME}/.ssh/${KEY_NAME}")
else
  KEY_MODE="existing"
  echo ""
  info "SSH keys in your account:"
  dctl compute ssh-key list --format Name,FingerPrint --no-header | sed 's/^/    /' >&2
  KEY_NAME=$(ask "Name of the key to use")
  KEY_FILE=$(ask "Path to its private key" "${HOME}/.ssh/id_ed25519")
fi
KEY_FILE="${KEY_FILE/#\~/$HOME}"

echo ""
MY_IP=$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null | tr -d '[:space:]' || true)
if [[ "$MY_IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  info "Your public IP appears to be ${MY_IP}"
  SSH_CIDR=$(ask "Allow SSH (port 22) from CIDR" "${MY_IP}/32")
else
  warn "Could not detect your public IP."
  SSH_CIDR=$(ask "Allow SSH (port 22) from CIDR (e.g. 203.0.113.4/32)")
fi
if [ "$SSH_CIDR" = "0.0.0.0/0" ]; then
  warn "SSH will be open to the whole internet. Consider restricting it later."
fi

# ── Step 3: Authentication Mode ─────────────────────────────────────

step 3 "Authentication"

echo -e "Adhara Engine supports three authentication modes:"
echo ""
AUTH_CHOICE=$(ask_choice "Select authentication mode:" \
  "Token only   — Simple API tokens, no SSO (lightest, ~500MB)" \
  "Logto SSO    — Lightweight OIDC with admin console (~650MB)" \
  "Zitadel SSO  — Enterprise OIDC with multi-tenancy (~1.3GB)")

case "$AUTH_CHOICE" in
  Token*)    AUTH_MODE="token";   MAKE_TARGET="init";         AUTH_PROFILE="";        PROFILE_DESC="core (token auth)" ;;
  Logto*)    AUTH_MODE="logto";   MAKE_TARGET="init-auth";    AUTH_PROFILE="auth";    PROFILE_DESC="core + Logto SSO" ;;
  Zitadel*)  AUTH_MODE="zitadel"; MAKE_TARGET="init-zitadel"; AUTH_PROFILE="zitadel"; PROFILE_DESC="core + Zitadel SSO" ;;
esac

# ── Step 4: Optional Services ───────────────────────────────────────

step 4 "Optional Services"

ENABLE_REGISTRY=false
ENABLE_OBS=false
ENABLE_STORAGE=false

if ask_yn "Enable Docker Registry (private image hosting, +30MB)" "y"; then
  ENABLE_REGISTRY=true
fi

if ask_yn "Enable Observability (Grafana + Loki + Alloy, +400MB)" "n"; then
  ENABLE_OBS=true
fi

if ask_yn "Enable MinIO storage (S3-compatible object storage, +100MB)" "n"; then
  ENABLE_STORAGE=true
fi

# ── Step 5: Domain & HTTPS ──────────────────────────────────────────

step 5 "Domain & HTTPS (optional)"

DOMAIN=""
ACME_EMAIL=""
DNS_ZONE=""

if ask_yn "Configure a domain with auto-SSL (Let's Encrypt)" "n"; then
  DOMAIN=$(ask "Domain (e.g., engine.yourdomain.com)")
  DOMAIN="${DOMAIN%.}"
  ACME_EMAIL=$(ask "Email for Let's Encrypt notifications")

  # Look for a DigitalOcean-managed DNS zone containing this domain (longest match wins).
  info "Looking for a matching DigitalOcean DNS zone..."
  ZONES=$(dctl compute domain list --format Domain --no-header 2>/dev/null || true)
  while read -r zname; do
    [ -z "${zname:-}" ] && continue
    if [ "$DOMAIN" = "$zname" ] || [[ "$DOMAIN" == *".${zname}" ]]; then
      [ "${#zname}" -gt "${#DNS_ZONE}" ] && DNS_ZONE="$zname"
    fi
  done <<< "$ZONES"

  if [ -n "$DNS_ZONE" ]; then
    ok "Found DNS zone ${DNS_ZONE} in DigitalOcean"
    if ! ask_yn "Create/update A records ${DOMAIN} and *.${DOMAIN} → reserved IP automatically" "y"; then
      DNS_ZONE=""
    fi
  else
    info "${DOMAIN} is not in a DigitalOcean-managed zone."
  fi

  if [ -z "$DNS_ZONE" ]; then
    echo ""
    warn "Point A records for ${DOMAIN} and *.${DOMAIN} at the reserved IP before HTTPS will work."
    warn "The script will show you the IP once it is allocated."
  fi
fi

# ── Step 6: Repository Access ───────────────────────────────────────

step 6 "Repository Access"

REPO_URL=$(ask "Git clone URL" "git@github.com:EIM-Global/adhara_engine.git")
REPO_BRANCH=$(ask "Branch to deploy" "main")

# ── Confirmation ─────────────────────────────────────────────────────

echo ""
echo -e "${BOLD}══════════════════════════════════════════════════════════════════${RESET}"
echo -e "${BOLD}  Deployment Summary${RESET}"
echo -e "${BOLD}══════════════════════════════════════════════════════════════════${RESET}"
echo ""
echo -e "  ${BOLD}DO Account:${RESET}     ${DO_EMAIL}"
echo -e "  ${BOLD}Region:${RESET}         ${DO_REGION}"
echo -e "  ${BOLD}Droplet Name:${RESET}   ${VM_NAME}"
echo -e "  ${BOLD}Droplet Size:${RESET}   ${VM_SIZE}"
echo -e "  ${BOLD}Backups:${RESET}        ${ENABLE_BACKUPS}"
echo -e "  ${BOLD}OS:${RESET}             Ubuntu 24.04 LTS (user 'deploy', root SSH login disabled)"
echo -e "  ${BOLD}SSH Key:${RESET}        ${KEY_NAME} (${KEY_MODE}) → ${KEY_FILE}"
echo -e "  ${BOLD}SSH Allowed:${RESET}    ${SSH_CIDR}"
echo -e "  ${BOLD}Auth Mode:${RESET}      ${AUTH_MODE} (${PROFILE_DESC})"
echo -e "  ${BOLD}Registry:${RESET}       ${ENABLE_REGISTRY}"
echo -e "  ${BOLD}Observability:${RESET}  ${ENABLE_OBS}"
echo -e "  ${BOLD}Storage:${RESET}        ${ENABLE_STORAGE}"
if [ -n "$DOMAIN" ]; then
  echo -e "  ${BOLD}Domain:${RESET}         ${DOMAIN}"
  echo -e "  ${BOLD}ACME Email:${RESET}     ${ACME_EMAIL}"
  if [ -n "$DNS_ZONE" ]; then
    echo -e "  ${BOLD}DNS:${RESET}            auto A records in DigitalOcean zone ${DNS_ZONE}"
  else
    echo -e "  ${BOLD}DNS:${RESET}            (manual)"
  fi
else
  echo -e "  ${BOLD}Domain:${RESET}         (none — HTTP only, sites on <ip>.sslip.io)"
fi
echo -e "  ${BOLD}Repo:${RESET}           ${REPO_URL} (${REPO_BRANCH})"
echo ""
echo -e "  ${DIM}Resources created: tag, cloud firewall, SSH key (if new), Droplet, reserved IP.${RESET}"
echo -e "  ${DIM}Remove them all with scripts/destroy_digitalocean.sh --name ${VM_NAME}${RESET}"
echo ""

if ! ask_yn "Proceed with deployment?" "y"; then
  echo "Aborted."
  exit 0
fi

TAG="adhara-deployment:${VM_NAME}"

# ── Step 7: Tag & Cloud Firewall ────────────────────────────────────

step 7 "Tag & Cloud Firewall"

# The firewall targets the tag, so it must exist first. Creating an existing tag is a no-op.
dctl compute tag create "$TAG" >/dev/null
ok "Tag ${TAG}"

FW_NAME="${VM_NAME}-fw"
INBOUND="protocol:tcp,ports:22,address:${SSH_CIDR}"
INBOUND+=" protocol:tcp,ports:80,address:0.0.0.0/0,address:::/0"
INBOUND+=" protocol:tcp,ports:443,address:0.0.0.0/0,address:::/0"
INBOUND+=" protocol:icmp,address:0.0.0.0/0,address:::/0"
OUTBOUND="protocol:tcp,ports:all,address:0.0.0.0/0,address:::/0"
OUTBOUND+=" protocol:udp,ports:all,address:0.0.0.0/0,address:::/0"
OUTBOUND+=" protocol:icmp,address:0.0.0.0/0,address:::/0"

FW_ID=$(dctl compute firewall list --format ID,Name --no-header | awk -v n="$FW_NAME" '$2 == n {print $1; exit}')
if [ -z "$FW_ID" ]; then
  info "Creating cloud firewall ${FW_NAME}..."
  FW_ID=$(dctl compute firewall create --name "$FW_NAME" \
    --inbound-rules "$INBOUND" --outbound-rules "$OUTBOUND" \
    --tag-names "$TAG" --format ID --no-header)
  ok "Firewall created: ${FW_ID} (SSH from ${SSH_CIDR}; HTTP/HTTPS from anywhere)"
else
  info "Updating cloud firewall ${FW_NAME}..."
  dctl compute firewall update "$FW_ID" --name "$FW_NAME" \
    --inbound-rules "$INBOUND" --outbound-rules "$OUTBOUND" \
    --tag-names "$TAG" >/dev/null
  ok "Firewall up to date: ${FW_ID}"
fi

# ── Step 8: SSH Key ─────────────────────────────────────────────────

step 8 "SSH Key"

# key_field NAME COLUMN — a column (ID or FingerPrint) of the account key with this name.
key_field() {
  dctl compute ssh-key list --format "Name,$2" --no-header | awk -v n="$1" '$1 == n {print $2; exit}'
}

KEY_CREATED_ID=""
KEY_FP=$(key_field "$KEY_NAME" FingerPrint)

if [ "$KEY_MODE" = "create" ] && [ -z "$KEY_FP" ]; then
  if [ ! -f "$KEY_FILE" ]; then
    info "Generating ed25519 key ${KEY_FILE}..."
    mkdir -p "$(dirname "$KEY_FILE")"
    ssh-keygen -t ed25519 -C "adhara-engine ${VM_NAME}" -f "$KEY_FILE" -N "" -q
  else
    info "Using existing local key ${KEY_FILE}"
  fi
  [ -f "${KEY_FILE}.pub" ] || ssh-keygen -y -f "$KEY_FILE" > "${KEY_FILE}.pub"
  info "Adding the public key to your DigitalOcean account..."
  read -r KEY_CREATED_ID KEY_FP <<< "$(dctl compute ssh-key import "$KEY_NAME" \
    --public-key-file "${KEY_FILE}.pub" --format ID,FingerPrint --no-header)"
  ok "SSH key added: ${KEY_NAME} (${KEY_FP})"
else
  if [ -z "$KEY_FP" ]; then
    err "SSH key '${KEY_NAME}' not found in your DigitalOcean account."
    exit 1
  fi
  if [ ! -f "$KEY_FILE" ]; then
    err "Private key ${KEY_FILE} not found. Point to the private half of '${KEY_NAME}'."
    exit 1
  fi
  ok "Using SSH key ${KEY_NAME} (${KEY_FP})"
fi

# ── Step 9: Create Droplet ──────────────────────────────────────────

step 9 "Creating Droplet"

WORK_DIR=$(mktemp -d)
trap 'rm -rf "$WORK_DIR"' EXIT

DROPLET_ID=""
DROPLET_STATUS=""
read -r DROPLET_ID DROPLET_STATUS <<< "$(dctl compute droplet list --tag-name "$TAG" \
  --format ID,Status --no-header | head -1)" || true

if [ -n "$DROPLET_ID" ]; then
  warn "Droplet for '${VM_NAME}' already exists: ${DROPLET_ID} (${DROPLET_STATUS})"
  if ! ask_yn "Use the existing Droplet and skip creation?" "y"; then
    err "Aborting. Run scripts/destroy_digitalocean.sh first or choose a different name."
    exit 1
  fi
  if [ "$DROPLET_STATUS" = "off" ]; then
    info "Powering on the Droplet..."
    dctl compute droplet-action power-on "$DROPLET_ID" --wait >/dev/null
  fi
else
  # First boot: a sudo-capable 'deploy' user with root's SSH keys, then no root SSH login.
  cat > "${WORK_DIR}/user-data.sh" <<'USER_DATA'
#!/bin/bash
set -euo pipefail
id deploy &>/dev/null || useradd --create-home --shell /bin/bash --groups sudo deploy
echo 'deploy ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/90-adhara-deploy
chmod 440 /etc/sudoers.d/90-adhara-deploy
install -d -m 700 -o deploy -g deploy /home/deploy/.ssh
install -m 600 -o deploy -g deploy /root/.ssh/authorized_keys /home/deploy/.ssh/authorized_keys
printf 'PermitRootLogin no\nPasswordAuthentication no\n' > /etc/ssh/sshd_config.d/10-adhara.conf
systemctl reload ssh || systemctl reload sshd || true
USER_DATA

  CREATE_ARGS=(--region "$DO_REGION" --size "$VM_SIZE" --image ubuntu-24-04-x64
    --ssh-keys "$KEY_FP" --tag-names "$TAG" --enable-monitoring --enable-ipv6
    --user-data-file "${WORK_DIR}/user-data.sh" --wait --format ID --no-header)
  [ "$ENABLE_BACKUPS" = true ] && CREATE_ARGS+=(--enable-backups)

  info "Creating ${VM_SIZE} Droplet in ${DO_REGION} (about a minute)..."
  DROPLET_ID=$(dctl compute droplet create "$VM_NAME" "${CREATE_ARGS[@]}")
  ok "Droplet created: ${DROPLET_ID}"
fi

# Remember an SSH key this script added, so destroy_digitalocean.sh can remove it too.
if [ -n "$KEY_CREATED_ID" ]; then
  dctl compute tag create "adhara-sshkey:${KEY_CREATED_ID}" >/dev/null
  dctl compute droplet tag "$DROPLET_ID" --tag-name "adhara-sshkey:${KEY_CREATED_ID}" >/dev/null
fi

# ── Step 10: Reserved IP ────────────────────────────────────────────

step 10 "Reserved IP"

VM_IP=$(dctl compute reserved-ip list --format IP,DropletID --no-header \
  | awk -v d="$DROPLET_ID" '$2 == d {print $1; exit}')
if [ -z "$VM_IP" ]; then
  info "Reserving a static IP and assigning it to the Droplet..."
  VM_IP=$(dctl compute reserved-ip create --droplet-id "$DROPLET_ID" --format IP --no-header)
  ok "Reserved IP: ${VM_IP}"
else
  ok "Reusing reserved IP: ${VM_IP}"
fi

# ── Step 11: DNS ────────────────────────────────────────────────────

if [ -n "$DOMAIN" ]; then
  step 11 "DNS"
  if [ -n "$DNS_ZONE" ]; then
    if [ "$DOMAIN" = "$DNS_ZONE" ]; then
      REC_NAME="@"; WILD_NAME="*"
    else
      REC_NAME="${DOMAIN%."$DNS_ZONE"}"; WILD_NAME="*.${REC_NAME}"
    fi
    RECORDS=$(dctl compute domain records list "$DNS_ZONE" --format ID,Type,Name --no-header)
    # upsert_a NAME — create or update the A record NAME in the zone.
    upsert_a() {
      local rid
      rid=$(awk -v n="$1" '$2 == "A" && $3 == n {print $1; exit}' <<< "$RECORDS")
      if [ -n "$rid" ]; then
        dctl compute domain records update "$DNS_ZONE" --record-id "$rid" \
          --record-data "$VM_IP" --record-ttl 300 >/dev/null
      else
        dctl compute domain records create "$DNS_ZONE" --record-type A --record-name "$1" \
          --record-data "$VM_IP" --record-ttl 300 >/dev/null
      fi
      ok "A ${1}.${DNS_ZONE} → ${VM_IP}"
    }
    upsert_a "$REC_NAME"
    upsert_a "$WILD_NAME"
    info "DigitalOcean DNS propagation usually takes a minute or two."
  else
    warn "Create A records for ${DOMAIN} and *.${DOMAIN} → ${VM_IP} at your DNS provider now."
    warn "Let's Encrypt will fail until they resolve."
  fi
fi

# ── Step 12: Wait for SSH ───────────────────────────────────────────

step 12 "Waiting for SSH"

KNOWN_HOSTS="${HOME}/.ssh/known_hosts"
# A reserved IP may have pointed at an earlier Droplet — drop any stale host key.
ssh-keygen -R "$VM_IP" -f "$KNOWN_HOSTS" &>/dev/null || true

SSH_OPTS=(-i "$KEY_FILE" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=30 -o ConnectTimeout=10)
SSH_TARGET="deploy@${VM_IP}"

# The 'deploy' user only exists once first-boot user data has run.
for i in $(seq 1 40); do
  if ssh "${SSH_OPTS[@]}" -o BatchMode=yes "$SSH_TARGET" true &>/dev/null; then
    ok "SSH is up"
    break
  fi
  if [ "$i" -eq 40 ]; then
    err "SSH as 'deploy' did not become reachable after ~5 minutes."
    err "Check that ${SSH_CIDR} includes your current IP, then re-run this script."
    err "The Droplet console (cloud.digitalocean.com → Droplets → ${VM_NAME} → Console) shows boot problems."
    exit 1
  fi
  echo -ne "  ${DIM}waiting... (${i}/40)${RESET}\r"
  sleep 8
done

info "Waiting for cloud-init to finish (avoids apt lock conflicts)..."
ssh "${SSH_OPTS[@]}" "$SSH_TARGET" "cloud-init status --wait >/dev/null 2>&1 || true"
ok "Droplet ready"

# ── Step 13: Provision the Droplet ──────────────────────────────────

step 13 "Provisioning Droplet (Docker, Git, Make, clone repo)"

cat > "${WORK_DIR}/provision.sh" <<'REMOTE_SCRIPT'
#!/usr/bin/env bash
set -euo pipefail
# Inputs (env): REPO_URL, REPO_BRANCH

echo "── Installing Docker ──"
if command -v docker &>/dev/null; then
  echo "Docker already installed: $(docker --version)"
else
  curl -fsSL https://get.docker.com | sudo sh
  echo "Docker installed: $(docker --version)"
fi

if ! id -nG "$USER" | grep -qw docker; then
  sudo usermod -aG docker "$USER"
  echo "Added $USER to docker group (takes effect on next login)"
fi

echo "── Installing Make, Git and OpenSSL ──"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq make git openssl > /dev/null

echo "── Cloning repository ──"
mkdir -p ~/projects
cd ~/projects

if [ -d "adhara_engine/.git" ]; then
  echo "Repository already exists, pulling latest..."
  cd adhara_engine
  git fetch origin "$REPO_BRANCH"
  git checkout "$REPO_BRANCH"
  git pull --ff-only origin "$REPO_BRANCH"
else
  if [[ "$REPO_URL" == git@* ]]; then
    mkdir -p ~/.ssh && chmod 700 ~/.ssh
    ssh-keyscan -t ed25519 github.com >> ~/.ssh/known_hosts 2>/dev/null
    if [ ! -f ~/.ssh/id_ed25519 ]; then
      ssh-keygen -t ed25519 -C "deploy@$(hostname)" -f ~/.ssh/id_ed25519 -N "" -q
    fi
    until git ls-remote "$REPO_URL" &>/dev/null; do
      echo ""
      echo "═══════════════════════════════════════════════════════════════"
      echo "  ADD THIS DEPLOY KEY TO GITHUB (read-only is fine):"
      echo "═══════════════════════════════════════════════════════════════"
      echo ""
      cat ~/.ssh/id_ed25519.pub
      echo ""
      echo "═══════════════════════════════════════════════════════════════"
      echo "  GitHub repo → Settings → Deploy keys → Add deploy key"
      echo "═══════════════════════════════════════════════════════════════"
      echo ""
      read -rp "Press Enter after adding the deploy key (Ctrl-C to abort)..."
    done
  fi
  git clone --branch "$REPO_BRANCH" "$REPO_URL" adhara_engine
fi

echo "── Repository ready ──"
REMOTE_SCRIPT

cat > "${WORK_DIR}/start.sh" <<'REMOTE_SCRIPT'
#!/usr/bin/env bash
set -euo pipefail
# Inputs (env): ADHARA_HOST_VALUE, PUBLIC_IP, DOMAIN, ACME_EMAIL, MAKE_TARGET,
#               PROFILE_DESC, EXTRA_PROFILES, AUTH_PROFILE

cd ~/projects/adhara_engine

if ! docker info &>/dev/null; then
  echo "✘ Docker is not usable by $USER. Log in again or run: sudo usermod -aG docker $USER"
  exit 1
fi

# set_env KEY VALUE — replace an existing (or commented-out) KEY=, else append.
set_env() {
  local key="$1" value="$2"
  if grep -qE "^#?[[:space:]]*${key}=" .env; then
    sed -i -E "s|^#?[[:space:]]*${key}=.*|${key}=${value}|" .env
  else
    echo "${key}=${value}" >> .env
  fi
}

if [ ! -f .env ]; then
  echo "── Creating .env with secure random secrets ──"
  make .env
fi

set_env ADHARA_HOST "$ADHARA_HOST_VALUE"
if [ -n "$DOMAIN" ]; then
  set_env ADHARA_DOMAIN "$DOMAIN"
  set_env ACME_EMAIL "$ACME_EMAIL"
fi

# Site hostnames: {site}.{workspace}.{tenant}.PLATFORM_DOMAIN.
# With a domain this needs a wildcard DNS record (*.DOMAIN -> Droplet IP);
# without one, sslip.io resolves *.IP.sslip.io to the IP with no DNS setup.
if [ -n "$DOMAIN" ]; then
  set_env PLATFORM_DOMAIN "$DOMAIN"
  if [ -n "$ACME_EMAIL" ]; then set_env SITES_HTTPS true; else set_env SITES_HTTPS false; fi
else
  set_env PLATFORM_DOMAIN "${PUBLIC_IP}.sslip.io"
  set_env SITES_HTTPS false
fi
set_env ENGINE_PUBLIC_IP "$PUBLIC_IP"

echo "── Starting Adhara Engine (${PROFILE_DESC}) ──"
make "$MAKE_TARGET"

if [ -n "$EXTRA_PROFILES" ]; then
  echo "── Starting optional services ──"
  PROFILE_ARGS=()
  [ -n "$AUTH_PROFILE" ] && PROFILE_ARGS+=(--profile "$AUTH_PROFILE")
  for p in $EXTRA_PROFILES; do PROFILE_ARGS+=(--profile "$p"); done
  docker compose "${PROFILE_ARGS[@]}" up -d
fi

echo "── Creating API token ──"
make token
REMOTE_SCRIPT

info "Uploading scripts..."
scp "${SSH_OPTS[@]}" -q "${WORK_DIR}/provision.sh" "${WORK_DIR}/start.sh" "${SSH_TARGET}:/tmp/"

info "Running provisioning on the Droplet..."
# -t gives the remote script a TTY so it can pause for the GitHub deploy key.
ssh -t "${SSH_OPTS[@]}" "$SSH_TARGET" \
  "REPO_URL=$(printf '%q' "$REPO_URL") REPO_BRANCH=$(printf '%q' "$REPO_BRANCH") bash /tmp/provision.sh"
ok "Droplet provisioned"

# ── Step 14: Configure & Start Engine ───────────────────────────────

step 14 "Configuring and Starting Adhara Engine"

EXTRA_PROFILES=""
[ "$ENABLE_REGISTRY" = true ] && EXTRA_PROFILES+=" registry"
[ "$ENABLE_OBS" = true ]      && EXTRA_PROFILES+=" observability"
[ "$ENABLE_STORAGE" = true ]  && EXTRA_PROFILES+=" storage"

ADHARA_HOST_VALUE="${DOMAIN:-$VM_IP}"

# A fresh SSH session picks up the docker group membership added above.
ssh -t "${SSH_OPTS[@]}" "$SSH_TARGET" \
  "ADHARA_HOST_VALUE=$(printf '%q' "$ADHARA_HOST_VALUE") \
   PUBLIC_IP=$(printf '%q' "$VM_IP") \
   DOMAIN=$(printf '%q' "$DOMAIN") \
   ACME_EMAIL=$(printf '%q' "$ACME_EMAIL") \
   MAKE_TARGET=$(printf '%q' "$MAKE_TARGET") \
   PROFILE_DESC=$(printf '%q' "$PROFILE_DESC") \
   EXTRA_PROFILES=$(printf '%q' "${EXTRA_PROFILES# }") \
   AUTH_PROFILE=$(printf '%q' "$AUTH_PROFILE") \
   bash /tmp/start.sh && rm -f /tmp/provision.sh /tmp/start.sh"

# ── Done ─────────────────────────────────────────────────────────────

SSH_CMD="ssh -i ${KEY_FILE} ${SSH_TARGET}"

echo ""
echo -e "${BOLD}${GREEN}══════════════════════════════════════════════════════════════════${RESET}"
echo -e "${BOLD}${GREEN}  Deployment Complete!${RESET}"
echo -e "${BOLD}${GREEN}══════════════════════════════════════════════════════════════════${RESET}"
echo ""
echo -e "  ${BOLD}Droplet:${RESET}     ${VM_NAME} (${DROPLET_ID}, ${VM_SIZE}, ${DO_REGION})"
echo -e "  ${BOLD}Reserved IP:${RESET} ${VM_IP}"
if [ -n "$DOMAIN" ]; then
  echo -e "  ${BOLD}Dashboard:${RESET}   https://${DOMAIN}"
  echo -e "  ${BOLD}API:${RESET}         https://${DOMAIN}/api"
else
  echo -e "  ${BOLD}Dashboard:${RESET}   http://${VM_IP}"
  echo -e "  ${BOLD}API:${RESET}         http://${VM_IP}/api"
fi
echo -e "  ${BOLD}Auth:${RESET}        ${AUTH_MODE}"
echo -e "  ${BOLD}SSH:${RESET}         ${SSH_CMD}"
echo ""
echo -e "  Log in with the API token printed above"
echo -e "  ${DIM}(also saved as ADHARA_ENGINE_TOKEN in ~/projects/adhara_engine/.env on the Droplet).${RESET}"
echo ""

if [ "$AUTH_MODE" = "logto" ]; then
  echo -e "  ${BOLD}Logto Admin:${RESET} http://localhost:3002 via SSH tunnel:"
  echo -e "    ${DIM}${SSH_CMD} -L 3002:localhost:3002${RESET}"
  echo -e "  Next: create an application in Logto, set VITE_OIDC_CLIENT_ID in ui/.env,"
  echo -e "  then run: docker compose up -d --build ui"
  echo ""
elif [ "$AUTH_MODE" = "zitadel" ]; then
  echo -e "  ${BOLD}Zitadel:${RESET}     http://${ADHARA_HOST_VALUE}/ui/console/"
  echo -e "  Next: on the Droplet, run 'bash scripts/setup-zitadel.sh' to configure OIDC."
  echo -e "  ${DIM}First boot takes 3-5 minutes — check with: docker compose logs zitadel --tail 10${RESET}"
  echo ""
fi

echo -e "  ${DIM}Admin services (Grafana, MinIO console, etc.) via SSH tunnel:${RESET}"
echo -e "  ${DIM}${SSH_CMD} -L 3003:localhost:3003 -L 9001:localhost:9001${RESET}"
echo ""
echo -e "  ${DIM}Tear everything down with:${RESET}"
echo -e "  ${DIM}bash scripts/destroy_digitalocean.sh --name ${VM_NAME}${RESET}"
echo ""

# ── Account setup (CLI profile, AI token, Claude skills + MCP) ──────

if [ -n "$DOMAIN" ] && [ -n "$ACME_EMAIL" ]; then ENGINE_URL="https://${DOMAIN}"
elif [ -n "$DOMAIN" ]; then ENGINE_URL="http://${DOMAIN}"
else ENGINE_URL="http://${VM_IP}"; fi
ADMIN_TOKEN="$(ssh "${SSH_OPTS[@]}" "$SSH_TARGET" \
  "grep -m1 '^ADHARA_ENGINE_TOKEN=' ~/projects/adhara_engine/.env" 2>/dev/null | cut -d= -f2- || true)"
# shellcheck source=lib/account_setup.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/account_setup.sh"
offer_account_setup "$ENGINE_URL" "$ADMIN_TOKEN" \
  "adhara-engine setup --url ${ENGINE_URL} --ssh ${SSH_TARGET} --ssh-key ${KEY_FILE}"
