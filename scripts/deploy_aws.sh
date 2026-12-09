#!/usr/bin/env bash
set -euo pipefail

# ── Adhara Engine — AWS Deployment Wizard ────────────────────────────
# Fully automated deployment to an AWS EC2 instance.
# Creates the security group, key pair, instance and Elastic IP,
# installs Docker, clones the repo, and starts the engine.
#
# Prerequisites:
#   - AWS CLI v2 installed and authenticated (aws configure / aws sso login)
#   - A default VPC in the target region (every account has one unless deleted)
#   - ssh and scp on your PATH
#
# Usage:
#   bash scripts/deploy_aws.sh
#   AWS_PROFILE=prod bash scripts/deploy_aws.sh
#
# The script will walk you through all options interactively.
# Every resource it creates is tagged adhara:deployment=<name>, which is
# how scripts/destroy_aws.sh finds them again. Re-running with the same
# name reuses existing resources instead of duplicating them.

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
  echo -e "${BOLD}  Adhara Engine — AWS Deployment Wizard${RESET}"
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

# Treat "None"/empty output from `aws ... --output text` as empty.
none_to_empty() { [ "$1" = "None" ] && echo "" || echo "$1"; }

# ── Preflight Checks ────────────────────────────────────────────────

banner

info "Checking prerequisites..."

if ! command -v aws &>/dev/null; then
  err "AWS CLI not found. Install it: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
  exit 1
fi
ok "AWS CLI found ($(aws --version 2>&1 | awk '{print $1}'))"

for bin in ssh scp; do
  if ! command -v "$bin" &>/dev/null; then
    err "${bin} not found. Install an OpenSSH client."
    exit 1
  fi
done
ok "ssh / scp found"

if ! AWS_ACCOUNT=$(aws sts get-caller-identity --query Account --output text 2>/dev/null); then
  err "Not authenticated. Run: aws configure   (or: aws sso login --profile <profile>)"
  exit 1
fi
AWS_ARN=$(aws sts get-caller-identity --query Arn --output text)
ok "AWS account: ${AWS_ACCOUNT}"
ok "Authenticated as: ${AWS_ARN}"
[ -n "${AWS_PROFILE:-}" ] && ok "AWS profile: ${AWS_PROFILE}"

DEFAULT_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region 2>/dev/null || true)}}"
DEFAULT_REGION="${DEFAULT_REGION:-us-east-1}"

echo ""

# ── Step 1: Instance Configuration ──────────────────────────────────

step 1 "EC2 Instance Configuration"

VM_NAME=$(ask "Deployment / instance name" "adhara-engine")
if ! [[ "$VM_NAME" =~ ^[a-zA-Z0-9][a-zA-Z0-9-]{0,62}$ ]]; then
  err "Name must be letters, digits and hyphens (max 63 chars)."
  exit 1
fi

echo ""
REGION_CHOICE=$(ask_choice "Select a region:" \
  "${DEFAULT_REGION} (your CLI default)" \
  "us-east-1 (N. Virginia)" \
  "us-east-2 (Ohio)" \
  "us-west-2 (Oregon)" \
  "eu-west-1 (Ireland)" \
  "eu-central-1 (Frankfurt)" \
  "ap-southeast-1 (Singapore)" \
  "Enter custom region")

if [[ "$REGION_CHOICE" == "Enter custom region" ]]; then
  AWS_REGION=$(ask "Custom region")
else
  AWS_REGION=$(echo "$REGION_CHOICE" | cut -d' ' -f1)
fi
export AWS_REGION
export AWS_DEFAULT_REGION="$AWS_REGION"

echo ""
SIZE_CHOICE=$(ask_choice "Select instance size (on-demand, us-east-1 pricing):" \
  "t3.large    — 2 vCPU, 8 GB RAM  (~\$61/mo,  5-15 sites)" \
  "t3.xlarge   — 4 vCPU, 16 GB RAM (~\$121/mo, 15-50 sites)" \
  "t3.2xlarge  — 8 vCPU, 32 GB RAM (~\$243/mo, 50-100+ sites)" \
  "m7i.xlarge  — 4 vCPU, 16 GB RAM (~\$147/mo, steady high CPU)" \
  "Enter custom instance type")

if [[ "$SIZE_CHOICE" == "Enter custom instance type" ]]; then
  VM_TYPE=$(ask "Instance type (x86_64 only)")
else
  VM_TYPE=$(echo "$SIZE_CHOICE" | awk '{print $1}')
fi

DISK_SIZE=$(ask "Root volume size (GB, gp3)" "100")

# ── Step 2: SSH Access ──────────────────────────────────────────────

step 2 "SSH Access"

KEY_CHOICE=$(ask_choice "EC2 key pair:" \
  "Create a new key pair (saved to ~/.ssh/)" \
  "Use an existing key pair")

if [[ "$KEY_CHOICE" == Create* ]]; then
  KEY_MODE="create"
  KEY_NAME=$(ask "Key pair name" "${VM_NAME}-key")
  KEY_FILE=$(ask "Save private key to" "${HOME}/.ssh/${KEY_NAME}.pem")
else
  KEY_MODE="existing"
  KEY_NAME=$(ask "Existing key pair name (as shown in EC2 → Key Pairs)")
  KEY_FILE=$(ask "Path to its private key" "${HOME}/.ssh/${KEY_NAME}.pem")
fi
KEY_FILE="${KEY_FILE/#\~/$HOME}"

echo ""
MY_IP=$(curl -fsS --max-time 5 https://checkip.amazonaws.com 2>/dev/null | tr -d '[:space:]' || true)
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
HOSTED_ZONE_ID=""

if ask_yn "Configure a domain with auto-SSL (Let's Encrypt)" "n"; then
  DOMAIN=$(ask "Domain (e.g., engine.yourdomain.com)")
  DOMAIN="${DOMAIN%.}"
  ACME_EMAIL=$(ask "Email for Let's Encrypt notifications")

  # Look for a Route 53 hosted zone that contains this domain (longest match wins).
  info "Looking for a matching Route 53 hosted zone..."
  ZONES=$(aws route53 list-hosted-zones \
    --query 'HostedZones[?Config.PrivateZone==`false`].[Id,Name]' \
    --output text 2>/dev/null || true)
  BEST_LEN=0
  BEST_ZONE_NAME=""
  while read -r zid zname; do
    [ -z "${zid:-}" ] && continue
    zname="${zname%.}"
    if [ "$DOMAIN" = "$zname" ] || [[ "$DOMAIN" == *".${zname}" ]]; then
      if [ "${#zname}" -gt "$BEST_LEN" ]; then
        BEST_LEN=${#zname}
        HOSTED_ZONE_ID="${zid##*/}"
        BEST_ZONE_NAME="$zname"
      fi
    fi
  done <<< "$ZONES"

  if [ -n "$HOSTED_ZONE_ID" ]; then
    ok "Found hosted zone ${BEST_ZONE_NAME} (${HOSTED_ZONE_ID})"
    if ! ask_yn "Create/update the A record ${DOMAIN} → Elastic IP automatically" "y"; then
      HOSTED_ZONE_ID=""
    fi
  else
    info "No Route 53 zone found for ${DOMAIN}."
  fi

  if [ -z "$HOSTED_ZONE_ID" ]; then
    echo ""
    warn "Point an A record for ${DOMAIN} at the Elastic IP before HTTPS will work."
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
echo -e "  ${BOLD}AWS Account:${RESET}    ${AWS_ACCOUNT}"
echo -e "  ${BOLD}Region:${RESET}         ${AWS_REGION}"
echo -e "  ${BOLD}Instance Name:${RESET}  ${VM_NAME}"
echo -e "  ${BOLD}Instance Type:${RESET}  ${VM_TYPE}"
echo -e "  ${BOLD}Root Volume:${RESET}    ${DISK_SIZE} GB gp3 (encrypted)"
echo -e "  ${BOLD}OS:${RESET}             Ubuntu 24.04 LTS"
echo -e "  ${BOLD}Key Pair:${RESET}       ${KEY_NAME} (${KEY_MODE}) → ${KEY_FILE}"
echo -e "  ${BOLD}SSH Allowed:${RESET}    ${SSH_CIDR}"
echo -e "  ${BOLD}Auth Mode:${RESET}      ${AUTH_MODE} (${PROFILE_DESC})"
echo -e "  ${BOLD}Registry:${RESET}       ${ENABLE_REGISTRY}"
echo -e "  ${BOLD}Observability:${RESET}  ${ENABLE_OBS}"
echo -e "  ${BOLD}Storage:${RESET}        ${ENABLE_STORAGE}"
if [ -n "$DOMAIN" ]; then
  echo -e "  ${BOLD}Domain:${RESET}         ${DOMAIN}"
  echo -e "  ${BOLD}ACME Email:${RESET}     ${ACME_EMAIL}"
  if [ -n "$HOSTED_ZONE_ID" ]; then
    echo -e "  ${BOLD}Route 53:${RESET}       auto A record in ${HOSTED_ZONE_ID}"
  else
    echo -e "  ${BOLD}Route 53:${RESET}       (manual DNS)"
  fi
else
  echo -e "  ${BOLD}Domain:${RESET}         (none — HTTP only)"
fi
echo -e "  ${BOLD}Repo:${RESET}           ${REPO_URL} (${REPO_BRANCH})"
echo ""
echo -e "  ${DIM}Resources created: security group, key pair (if new), EC2 instance, Elastic IP.${RESET}"
echo -e "  ${DIM}All are tagged adhara:deployment=${VM_NAME}; remove them with scripts/destroy_aws.sh${RESET}"
echo ""

if ! ask_yn "Proceed with deployment?" "y"; then
  echo "Aborted."
  exit 0
fi

TAG_KEY="adhara:deployment"
tag_spec() {  # tag_spec RESOURCE_TYPE NAME
  echo "ResourceType=$1,Tags=[{Key=Name,Value=$2},{Key=${TAG_KEY},Value=${VM_NAME}}]"
}

# ── Step 7: Network & Security Group ────────────────────────────────

step 7 "Network & Security Group"

VPC_ID=$(none_to_empty "$(aws ec2 describe-vpcs \
  --filters Name=is-default,Values=true \
  --query 'Vpcs[0].VpcId' --output text)")
if [ -z "$VPC_ID" ]; then
  err "No default VPC in ${AWS_REGION}. Create one with: aws ec2 create-default-vpc --region ${AWS_REGION}"
  exit 1
fi
ok "Default VPC: ${VPC_ID}"

SG_NAME="${VM_NAME}-sg"
SG_ID=$(none_to_empty "$(aws ec2 describe-security-groups \
  --filters Name=vpc-id,Values="$VPC_ID" Name=group-name,Values="$SG_NAME" \
  --query 'SecurityGroups[0].GroupId' --output text)")

if [ -z "$SG_ID" ]; then
  info "Creating security group ${SG_NAME}..."
  SG_ID=$(aws ec2 create-security-group \
    --group-name "$SG_NAME" \
    --description "Adhara Engine (${VM_NAME}) - HTTP, HTTPS, SSH" \
    --vpc-id "$VPC_ID" \
    --tag-specifications "$(tag_spec security-group "$SG_NAME")" \
    --query GroupId --output text)
  ok "Security group created: ${SG_ID}"
else
  ok "Security group already exists: ${SG_ID}"
fi

# authorize PORT CIDR DESCRIPTION — idempotent ingress rule
authorize() {
  local port="$1" cidr="$2" desc="$3" out
  if out=$(aws ec2 authorize-security-group-ingress \
      --group-id "$SG_ID" \
      --ip-permissions "IpProtocol=tcp,FromPort=${port},ToPort=${port},IpRanges=[{CidrIp=${cidr},Description=\"${desc}\"}]" \
      2>&1); then
    ok "${desc} (tcp:${port}) — open to ${cidr}"
  elif grep -q "InvalidPermission.Duplicate" <<< "$out"; then
    ok "${desc} (tcp:${port}) — already open to ${cidr}"
  else
    err "$out"
    exit 1
  fi
}

authorize 80  "0.0.0.0/0"  "Adhara Engine HTTP"
authorize 443 "0.0.0.0/0"  "Adhara Engine HTTPS"
authorize 22  "$SSH_CIDR"  "Adhara Engine SSH"

# ── Step 8: Key Pair ────────────────────────────────────────────────

step 8 "Key Pair"

KEY_EXISTS_IN_AWS=false
if aws ec2 describe-key-pairs --key-names "$KEY_NAME" &>/dev/null; then
  KEY_EXISTS_IN_AWS=true
fi

if [ "$KEY_MODE" = "create" ] && [ "$KEY_EXISTS_IN_AWS" = false ]; then
  if [ -e "$KEY_FILE" ]; then
    err "${KEY_FILE} already exists locally but key pair '${KEY_NAME}' is not in AWS."
    err "Move that file aside or choose another key name."
    exit 1
  fi
  info "Creating key pair ${KEY_NAME}..."
  mkdir -p "$(dirname "$KEY_FILE")"
  ( umask 077
    aws ec2 create-key-pair \
      --key-name "$KEY_NAME" \
      --key-type ed25519 \
      --tag-specifications "$(tag_spec key-pair "$KEY_NAME")" \
      --query KeyMaterial --output text > "$KEY_FILE" )
  chmod 600 "$KEY_FILE"
  ok "Key pair created; private key saved to ${KEY_FILE}"
else
  if [ "$KEY_EXISTS_IN_AWS" = false ]; then
    err "Key pair '${KEY_NAME}' not found in ${AWS_REGION}."
    exit 1
  fi
  if [ ! -f "$KEY_FILE" ]; then
    err "Key pair '${KEY_NAME}' exists in AWS but its private key ${KEY_FILE} was not found."
    err "AWS only returns a private key once, at creation. Point to the right file or create a new key pair."
    exit 1
  fi
  ok "Using existing key pair ${KEY_NAME} (${KEY_FILE})"
fi

# ── Step 9: Launch Instance ─────────────────────────────────────────

step 9 "Launching EC2 Instance"

INSTANCE_ID=$(none_to_empty "$(aws ec2 describe-instances \
  --filters "Name=tag:${TAG_KEY},Values=${VM_NAME}" \
            "Name=instance-state-name,Values=pending,running,stopping,stopped" \
  --query 'Reservations[0].Instances[0].InstanceId' --output text)")

if [ -n "$INSTANCE_ID" ]; then
  STATE=$(aws ec2 describe-instances --instance-ids "$INSTANCE_ID" \
    --query 'Reservations[0].Instances[0].State.Name' --output text)
  warn "Instance for '${VM_NAME}' already exists: ${INSTANCE_ID} (${STATE})"
  if ! ask_yn "Use the existing instance and skip creation?" "y"; then
    err "Aborting. Run scripts/destroy_aws.sh first or choose a different name."
    exit 1
  fi
  if [ "$STATE" = "stopping" ]; then
    info "Waiting for the instance to finish stopping..."
    aws ec2 wait instance-stopped --instance-ids "$INSTANCE_ID"
    STATE="stopped"
  fi
  if [ "$STATE" = "stopped" ]; then
    info "Starting stopped instance..."
    aws ec2 start-instances --instance-ids "$INSTANCE_ID" >/dev/null
  fi
else
  info "Looking up the latest Ubuntu 24.04 LTS AMI..."
  AMI_ID=$(aws ssm get-parameter \
    --name /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
    --query Parameter.Value --output text)
  ok "AMI: ${AMI_ID}"

  info "Launching ${VM_TYPE} instance..."
  INSTANCE_ID=$(aws ec2 run-instances \
    --image-id "$AMI_ID" \
    --instance-type "$VM_TYPE" \
    --key-name "$KEY_NAME" \
    --security-group-ids "$SG_ID" \
    --block-device-mappings "DeviceName=/dev/sda1,Ebs={VolumeSize=${DISK_SIZE},VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}" \
    --metadata-options "HttpTokens=required,HttpEndpoint=enabled" \
    --tag-specifications \
      "$(tag_spec instance "$VM_NAME")" \
      "$(tag_spec volume "${VM_NAME}-root")" \
    --query 'Instances[0].InstanceId' --output text)
  ok "Instance launched: ${INSTANCE_ID}"
fi

info "Waiting for the instance to reach 'running'..."
aws ec2 wait instance-running --instance-ids "$INSTANCE_ID"
ok "Instance running"

# Remember DNS settings on the instance so destroy_aws.sh can clean up the record.
if [ -n "$DOMAIN" ]; then
  aws ec2 create-tags --resources "$INSTANCE_ID" --tags \
    "Key=adhara:domain,Value=${DOMAIN}" \
    "Key=adhara:hosted-zone-id,Value=${HOSTED_ZONE_ID:-none}" >/dev/null
fi

# ── Step 10: Elastic IP ─────────────────────────────────────────────

step 10 "Elastic IP"

read -r ALLOC_ID EIP_INSTANCE <<< "$(aws ec2 describe-addresses \
  --filters "Name=tag:${TAG_KEY},Values=${VM_NAME}" \
  --query 'Addresses[0].[AllocationId,InstanceId]' --output text 2>/dev/null || echo "None None")"
ALLOC_ID=$(none_to_empty "${ALLOC_ID:-None}")
EIP_INSTANCE=$(none_to_empty "${EIP_INSTANCE:-None}")

if [ -z "$ALLOC_ID" ]; then
  info "Allocating Elastic IP..."
  ALLOC_ID=$(aws ec2 allocate-address \
    --domain vpc \
    --tag-specifications "$(tag_spec elastic-ip "${VM_NAME}-eip")" \
    --query AllocationId --output text)
  ok "Elastic IP allocated: ${ALLOC_ID}"
else
  ok "Reusing Elastic IP: ${ALLOC_ID}"
fi

if [ "$EIP_INSTANCE" != "$INSTANCE_ID" ]; then
  aws ec2 associate-address --instance-id "$INSTANCE_ID" --allocation-id "$ALLOC_ID" >/dev/null
  ok "Elastic IP associated with ${INSTANCE_ID}"
fi

VM_IP=$(aws ec2 describe-addresses --allocation-ids "$ALLOC_ID" \
  --query 'Addresses[0].PublicIp' --output text)
ok "Public IP: ${VM_IP}"

# ── Step 11: DNS ────────────────────────────────────────────────────

if [ -n "$DOMAIN" ]; then
  step 11 "DNS"
  if [ -n "$HOSTED_ZONE_ID" ]; then
    info "Upserting A record ${DOMAIN} → ${VM_IP}..."
    CHANGE_ID=$(aws route53 change-resource-record-sets \
      --hosted-zone-id "$HOSTED_ZONE_ID" \
      --change-batch "{\"Comment\":\"Adhara Engine ${VM_NAME}\",\"Changes\":[{\"Action\":\"UPSERT\",\"ResourceRecordSet\":{\"Name\":\"${DOMAIN}.\",\"Type\":\"A\",\"TTL\":300,\"ResourceRecords\":[{\"Value\":\"${VM_IP}\"}]}}]}" \
      --query ChangeInfo.Id --output text)
    aws route53 wait resource-record-sets-changed --id "$CHANGE_ID"
    ok "DNS record live in Route 53 (propagation may take a few minutes)"
  else
    warn "Create an A record for ${DOMAIN} → ${VM_IP} at your DNS provider now."
    warn "Let's Encrypt will fail until it resolves."
  fi
fi

# ── Step 12: Wait for SSH ───────────────────────────────────────────

step 12 "Waiting for SSH"

KNOWN_HOSTS="${HOME}/.ssh/known_hosts"
# An Elastic IP may have been used by an earlier instance — drop any stale host key.
ssh-keygen -R "$VM_IP" -f "$KNOWN_HOSTS" &>/dev/null || true

SSH_OPTS=(-i "$KEY_FILE" -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=30 -o ConnectTimeout=10)
SSH_TARGET="ubuntu@${VM_IP}"

for i in $(seq 1 40); do
  if ssh "${SSH_OPTS[@]}" -o BatchMode=yes "$SSH_TARGET" true &>/dev/null; then
    ok "SSH is up"
    break
  fi
  if [ "$i" -eq 40 ]; then
    err "SSH did not become reachable after ~5 minutes."
    err "Check that ${SSH_CIDR} includes your current IP, then re-run this script."
    exit 1
  fi
  echo -ne "  ${DIM}waiting... (${i}/40)${RESET}\r"
  sleep 8
done

info "Waiting for cloud-init to finish (avoids apt lock conflicts)..."
ssh "${SSH_OPTS[@]}" "$SSH_TARGET" "cloud-init status --wait >/dev/null 2>&1 || true"
ok "Instance ready"

# ── Step 13: Provision the Instance ─────────────────────────────────

step 13 "Provisioning Instance (Docker, Git, Make, clone repo)"

WORK_DIR=$(mktemp -d)
trap 'rm -rf "$WORK_DIR"' EXIT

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
# With a domain this needs a wildcard DNS record (*.DOMAIN -> instance IP);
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

info "Running provisioning on the instance..."
# -t gives the remote script a TTY so it can pause for the GitHub deploy key.
ssh -t "${SSH_OPTS[@]}" "$SSH_TARGET" \
  "REPO_URL=$(printf '%q' "$REPO_URL") REPO_BRANCH=$(printf '%q' "$REPO_BRANCH") bash /tmp/provision.sh"
ok "Instance provisioned"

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
echo -e "  ${BOLD}Instance:${RESET}    ${VM_NAME} (${INSTANCE_ID}, ${VM_TYPE}, ${AWS_REGION})"
echo -e "  ${BOLD}Elastic IP:${RESET}  ${VM_IP}"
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
echo -e "  ${DIM}(also saved as ADHARA_ENGINE_TOKEN in ~/projects/adhara_engine/.env on the instance).${RESET}"
echo ""

if [ "$AUTH_MODE" = "logto" ]; then
  echo -e "  ${BOLD}Logto Admin:${RESET} http://localhost:3002 via SSH tunnel:"
  echo -e "    ${DIM}${SSH_CMD} -L 3002:localhost:3002${RESET}"
  echo -e "  Next: create an application in Logto, set VITE_OIDC_CLIENT_ID in ui/.env,"
  echo -e "  then run: docker compose up -d --build ui"
  echo ""
elif [ "$AUTH_MODE" = "zitadel" ]; then
  echo -e "  ${BOLD}Zitadel:${RESET}     http://${ADHARA_HOST_VALUE}/ui/console/"
  echo -e "  Next: on the instance, run 'bash scripts/setup-zitadel.sh' to configure OIDC."
  echo -e "  ${DIM}First boot takes 3-5 minutes — check with: docker compose logs zitadel --tail 10${RESET}"
  echo ""
fi

echo -e "  ${DIM}Admin services (Grafana, MinIO console, etc.) via SSH tunnel:${RESET}"
echo -e "  ${DIM}${SSH_CMD} -L 3003:localhost:3003 -L 9001:localhost:9001${RESET}"
echo ""
echo -e "  ${DIM}Tear everything down with:${RESET}"
echo -e "  ${DIM}bash scripts/destroy_aws.sh --name ${VM_NAME} --region ${AWS_REGION}${RESET}"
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
