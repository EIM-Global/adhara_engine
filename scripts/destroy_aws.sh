#!/usr/bin/env bash
set -euo pipefail

# ── Adhara Engine — AWS Teardown ─────────────────────────────────────
# Destroys all AWS resources created by deploy_aws.sh, found by the
# tag adhara:deployment=<name>. Requires DOUBLE CONFIRMATION before any
# destructive action.
#
# Prerequisites:
#   - AWS CLI v2 installed and authenticated
#   - Same account/region used during deployment
#
# Usage:
#   bash scripts/destroy_aws.sh
#   bash scripts/destroy_aws.sh --name adhara-engine --region us-east-1

# ── Colors & Helpers ─────────────────────────────────────────────────

BOLD="\033[1m"
DIM="\033[2m"
BLUE="\033[34m"
GREEN="\033[32m"
YELLOW="\033[33m"
RED="\033[31m"
RESET="\033[0m"

info()  { echo -e "${BLUE}▸${RESET} $1"; }
ok()    { echo -e "${GREEN}✔${RESET} $1"; }
warn()  { echo -e "${YELLOW}⚠${RESET} $1"; }
err()   { echo -e "${RED}✘${RESET} $1"; }

none_to_empty() { [ "$1" = "None" ] && echo "" || echo "$1"; }

# ── Parse CLI args (optional) ────────────────────────────────────────

VM_NAME=""
REGION_ARG=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --name|--vm-name) VM_NAME="$2"; shift 2 ;;
    --region)         REGION_ARG="$2"; shift 2 ;;
    *)                err "Unknown arg: $1"; exit 1 ;;
  esac
done

# ── Banner ───────────────────────────────────────────────────────────

echo ""
echo -e "${BOLD}${RED}══════════════════════════════════════════════════════════════════${RESET}"
echo -e "${BOLD}${RED}  Adhara Engine — AWS Teardown (DESTRUCTIVE)${RESET}"
echo -e "${BOLD}${RED}══════════════════════════════════════════════════════════════════${RESET}"
echo ""

# ── Preflight ────────────────────────────────────────────────────────

if ! command -v aws &>/dev/null; then
  err "AWS CLI not found."
  exit 1
fi

if ! AWS_ACCOUNT=$(aws sts get-caller-identity --query Account --output text 2>/dev/null); then
  err "Not authenticated. Run: aws configure   (or: aws sso login --profile <profile>)"
  exit 1
fi
info "AWS account: ${AWS_ACCOUNT}"

# ── Identify deployment ──────────────────────────────────────────────

if [ -z "$VM_NAME" ]; then
  echo -en "${BOLD}Deployment name to destroy${RESET} ${DIM}[adhara-engine]${RESET}: "
  read -r VM_NAME
  VM_NAME="${VM_NAME:-adhara-engine}"
fi

DEFAULT_REGION="${REGION_ARG:-${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region 2>/dev/null || true)}}}"
DEFAULT_REGION="${DEFAULT_REGION:-us-east-1}"
if [ -z "$REGION_ARG" ]; then
  echo -en "${BOLD}Region${RESET} ${DIM}[${DEFAULT_REGION}]${RESET}: "
  read -r REGION_ARG
fi
export AWS_REGION="${REGION_ARG:-$DEFAULT_REGION}"
export AWS_DEFAULT_REGION="$AWS_REGION"
info "Region: ${AWS_REGION}"

TAG_KEY="adhara:deployment"
TAG_FILTER="Name=tag:${TAG_KEY},Values=${VM_NAME}"

# ── Discover what exists ─────────────────────────────────────────────

echo ""
info "Scanning for resources tagged ${TAG_KEY}=${VM_NAME}..."
echo ""

INSTANCE_IDS=$(aws ec2 describe-instances \
  --filters "$TAG_FILTER" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
  --query 'Reservations[].Instances[].InstanceId' --output text)
INSTANCE_IDS=$(none_to_empty "$INSTANCE_IDS")

INSTANCE_DETAILS=""
DNS_DOMAIN=""
DNS_ZONE=""
if [ -n "$INSTANCE_IDS" ]; then
  # shellcheck disable=SC2086
  INSTANCE_DETAILS=$(aws ec2 describe-instances --instance-ids $INSTANCE_IDS \
    --query 'Reservations[].Instances[].[InstanceId,InstanceType,State.Name]' --output text)
  # shellcheck disable=SC2086
  DNS_DOMAIN=$(none_to_empty "$(aws ec2 describe-instances --instance-ids $INSTANCE_IDS \
    --query "Reservations[0].Instances[0].Tags[?Key=='adhara:domain'].Value | [0]" --output text)")
  # shellcheck disable=SC2086
  DNS_ZONE=$(none_to_empty "$(aws ec2 describe-instances --instance-ids $INSTANCE_IDS \
    --query "Reservations[0].Instances[0].Tags[?Key=='adhara:hosted-zone-id'].Value | [0]" --output text)")
  [ "$DNS_ZONE" = "none" ] && DNS_ZONE=""
fi

EIP_DETAILS=$(aws ec2 describe-addresses --filters "$TAG_FILTER" \
  --query 'Addresses[].[AllocationId,PublicIp]' --output text)
EIP_DETAILS=$(none_to_empty "$EIP_DETAILS")

SG_IDS=$(none_to_empty "$(aws ec2 describe-security-groups --filters "$TAG_FILTER" \
  --query 'SecurityGroups[].GroupId' --output text)")

KEY_NAMES=$(none_to_empty "$(aws ec2 describe-key-pairs --filters "$TAG_FILTER" \
  --query 'KeyPairs[].KeyName' --output text 2>/dev/null || true)")

# Route 53 record: only delete it if it still points at one of our Elastic IPs.
DNS_RECORD_JSON=""
if [ -n "$DNS_DOMAIN" ] && [ -n "$DNS_ZONE" ] && [ -n "$EIP_DETAILS" ]; then
  RECORD_VALUE=$(none_to_empty "$(aws route53 list-resource-record-sets \
    --hosted-zone-id "$DNS_ZONE" \
    --query "ResourceRecordSets[?Name=='${DNS_DOMAIN}.' && Type=='A'].ResourceRecords[0].Value | [0]" \
    --output text 2>/dev/null || echo None)")
  RECORD_TTL=$(none_to_empty "$(aws route53 list-resource-record-sets \
    --hosted-zone-id "$DNS_ZONE" \
    --query "ResourceRecordSets[?Name=='${DNS_DOMAIN}.' && Type=='A'].TTL | [0]" \
    --output text 2>/dev/null || echo None)")
  if [ -n "$RECORD_VALUE" ] && grep -qw "$RECORD_VALUE" <<< "$EIP_DETAILS"; then
    DNS_RECORD_JSON="{\"Changes\":[{\"Action\":\"DELETE\",\"ResourceRecordSet\":{\"Name\":\"${DNS_DOMAIN}.\",\"Type\":\"A\",\"TTL\":${RECORD_TTL:-300},\"ResourceRecords\":[{\"Value\":\"${RECORD_VALUE}\"}]}}]}"
  fi
fi

# ── Show what will be destroyed ──────────────────────────────────────

echo -e "${BOLD}${RED}The following resources will be PERMANENTLY DELETED:${RESET}"
echo ""

FOUND=false
if [ -n "$INSTANCE_DETAILS" ]; then
  FOUND=true
  while read -r iid itype istate; do
    echo -e "  ${RED}▸${RESET} EC2 instance:   ${BOLD}${iid}${RESET} (${itype}, ${istate}) + its root volume"
  done <<< "$INSTANCE_DETAILS"
fi
if [ -n "$EIP_DETAILS" ]; then
  FOUND=true
  while read -r alloc ip; do
    echo -e "  ${RED}▸${RESET} Elastic IP:     ${ip} (${alloc})"
  done <<< "$EIP_DETAILS"
fi
for sg in $SG_IDS; do
  FOUND=true
  echo -e "  ${RED}▸${RESET} Security group: ${sg}"
done
for k in $KEY_NAMES; do
  FOUND=true
  echo -e "  ${RED}▸${RESET} Key pair:       ${k} ${DIM}(AWS side only — your local .pem is kept)${RESET}"
done
if [ -n "$DNS_RECORD_JSON" ]; then
  echo -e "  ${RED}▸${RESET} Route 53:       A record ${DNS_DOMAIN} in ${DNS_ZONE}"
fi

if [ "$FOUND" = false ]; then
  echo -e "  ${DIM}No Adhara Engine resources tagged ${TAG_KEY}=${VM_NAME} in ${AWS_REGION}. Nothing to destroy.${RESET}"
  echo ""
  exit 0
fi

echo ""
warn "This action is IRREVERSIBLE. All data on the instance will be permanently lost."
warn "This includes databases, deployed sites, uploaded images, and configuration."
echo ""

# ── Confirmation 1 ───────────────────────────────────────────────────

echo -en "${BOLD}${RED}Are you sure you want to destroy these resources? (yes/no)${RESET}: "
read -r CONFIRM1

if [ "$CONFIRM1" != "yes" ]; then
  echo ""
  info "Aborted. No resources were deleted."
  exit 0
fi

# ── Confirmation 2 ───────────────────────────────────────────────────

echo ""
echo -e "${BOLD}${RED}FINAL CONFIRMATION — type the deployment name to confirm: ${VM_NAME}${RESET}"
echo -en "${BOLD}${RED}Deployment name${RESET}: "
read -r CONFIRM2

if [ "$CONFIRM2" != "$VM_NAME" ]; then
  echo ""
  err "Name did not match. Aborted. No resources were deleted."
  exit 1
fi

echo ""

# ── Destroy DNS record ───────────────────────────────────────────────

if [ -n "$DNS_RECORD_JSON" ]; then
  info "Deleting Route 53 record ${DNS_DOMAIN}..."
  aws route53 change-resource-record-sets --hosted-zone-id "$DNS_ZONE" \
    --change-batch "$DNS_RECORD_JSON" >/dev/null
  ok "DNS record deleted: ${DNS_DOMAIN}"
fi

# ── Terminate instances ──────────────────────────────────────────────

if [ -n "$INSTANCE_IDS" ]; then
  info "Terminating instance(s): ${INSTANCE_IDS}..."
  # shellcheck disable=SC2086
  aws ec2 terminate-instances --instance-ids $INSTANCE_IDS >/dev/null
  info "Waiting for termination (usually 1-2 minutes)..."
  # shellcheck disable=SC2086
  aws ec2 wait instance-terminated --instance-ids $INSTANCE_IDS
  ok "Instance(s) terminated"
fi

# ── Release Elastic IPs ─────────────────────────────────────────────

if [ -n "$EIP_DETAILS" ]; then
  while read -r alloc ip; do
    ASSOC=$(none_to_empty "$(aws ec2 describe-addresses --allocation-ids "$alloc" \
      --query 'Addresses[0].AssociationId' --output text)")
    [ -n "$ASSOC" ] && aws ec2 disassociate-address --association-id "$ASSOC" || true
    info "Releasing Elastic IP ${ip}..."
    aws ec2 release-address --allocation-id "$alloc"
    ok "Elastic IP released: ${ip}"
  done <<< "$EIP_DETAILS"
fi

# ── Delete security groups ──────────────────────────────────────────

for sg in $SG_IDS; do
  info "Deleting security group ${sg}..."
  # Network interfaces can take a moment to detach after termination.
  for i in $(seq 1 12); do
    if out=$(aws ec2 delete-security-group --group-id "$sg" 2>&1); then
      ok "Security group deleted: ${sg}"
      break
    fi
    if [ "$i" -eq 12 ] || ! grep -q "DependencyViolation" <<< "$out"; then
      err "Could not delete ${sg}: ${out}"
      break
    fi
    sleep 10
  done
done

# ── Delete key pairs ─────────────────────────────────────────────────

for k in $KEY_NAMES; do
  info "Deleting key pair ${k}..."
  aws ec2 delete-key-pair --key-name "$k"
  ok "Key pair deleted: ${k}"
done

# ── Done ─────────────────────────────────────────────────────────────

echo ""
echo -e "${BOLD}${GREEN}══════════════════════════════════════════════════════════════════${RESET}"
echo -e "${BOLD}${GREEN}  Teardown Complete${RESET}"
echo -e "${BOLD}${GREEN}══════════════════════════════════════════════════════════════════${RESET}"
echo ""
if [ -n "$KEY_NAMES" ]; then
  echo -e "  ${DIM}Local private key(s) were kept. Remove them if no longer needed, e.g.:${RESET}"
  for k in $KEY_NAMES; do echo -e "    ${DIM}rm ~/.ssh/${k}.pem${RESET}"; done
fi
if [ -n "$DNS_DOMAIN" ] && [ -z "$DNS_RECORD_JSON" ]; then
  echo -e "  ${DIM}If DNS for ${DNS_DOMAIN} points at the old IP, remove that record manually.${RESET}"
fi
echo ""
