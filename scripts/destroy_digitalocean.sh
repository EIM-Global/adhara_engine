#!/usr/bin/env bash
set -euo pipefail

# ── Adhara Engine — DigitalOcean Teardown ────────────────────────────
# Destroys everything deploy_digitalocean.sh created for a deployment,
# found from the Droplet tag adhara-deployment:<name>: the Droplet, its
# reserved IP, the cloud firewall, DigitalOcean DNS A records that point at
# the Droplet, the SSH key the deploy script added, and the tags.
# Requires DOUBLE CONFIRMATION before any destructive action.
#
# Prerequisites:
#   - doctl installed and authenticated (same account used to deploy)
#
# Usage:
#   bash scripts/destroy_digitalocean.sh
#   bash scripts/destroy_digitalocean.sh --name adhara-engine
#   DIGITALOCEAN_CONTEXT=work bash scripts/destroy_digitalocean.sh --name adhara-engine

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

dctl() {
  if [ -n "${DIGITALOCEAN_CONTEXT:-}" ]; then
    doctl --context "$DIGITALOCEAN_CONTEXT" "$@"
  else
    doctl "$@"
  fi
}

# ── Parse CLI args (optional) ────────────────────────────────────────

VM_NAME=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --name|--vm-name) VM_NAME="$2"; shift 2 ;;
    *)                err "Unknown arg: $1"; exit 1 ;;
  esac
done

# ── Banner ───────────────────────────────────────────────────────────

echo ""
echo -e "${BOLD}${RED}══════════════════════════════════════════════════════════════════${RESET}"
echo -e "${BOLD}${RED}  Adhara Engine — DigitalOcean Teardown (DESTRUCTIVE)${RESET}"
echo -e "${BOLD}${RED}══════════════════════════════════════════════════════════════════${RESET}"
echo ""

# ── Preflight ────────────────────────────────────────────────────────

if ! command -v doctl &>/dev/null; then
  err "doctl not found."
  exit 1
fi

if ! DO_EMAIL=$(dctl account get --format Email --no-header 2>/dev/null); then
  err "doctl is not authenticated. Run: doctl auth init"
  exit 1
fi
info "DigitalOcean account: ${DO_EMAIL}"

# ── Identify deployment ──────────────────────────────────────────────

if [ -z "$VM_NAME" ]; then
  echo -en "${BOLD}Deployment name to destroy${RESET} ${DIM}[adhara-engine]${RESET}: "
  read -r VM_NAME
  VM_NAME="${VM_NAME:-adhara-engine}"
fi

TAG="adhara-deployment:${VM_NAME}"
FW_NAME="${VM_NAME}-fw"

# ── Discover what exists ─────────────────────────────────────────────

echo ""
info "Scanning for resources of deployment '${VM_NAME}' (tag ${TAG})..."
echo ""

DROPLETS=$(dctl compute droplet list --tag-name "$TAG" \
  --format ID,Name,Status,PublicIPv4,Region --no-header 2>/dev/null || true)
DROPLET_IDS=$(awk '{print $1}' <<< "$DROPLETS" | xargs)
DROPLET_IPS=$(awk '{print $4}' <<< "$DROPLETS" | xargs)

# SSH keys the deploy script added are recorded as adhara-sshkey:<id> tags.
SSH_KEY_IDS=""
SSH_KEY_TAGS=""
for d in $DROPLET_IDS; do
  for t in $(dctl compute droplet get "$d" --format Tags --no-header | grep -oE 'adhara-sshkey:[0-9]+' || true); do
    SSH_KEY_TAGS+=" $t"
    SSH_KEY_IDS+=" ${t#adhara-sshkey:}"
  done
done
SSH_KEY_IDS=$(xargs -n1 <<< "$SSH_KEY_IDS" | sort -u | xargs)
SSH_KEY_TAGS=$(xargs -n1 <<< "$SSH_KEY_TAGS" | sort -u | xargs)
KEY_LIST=$(dctl compute ssh-key list --format ID,Name --no-header 2>/dev/null || true)

RESERVED_IPS=""
if [ -n "$DROPLET_IDS" ]; then
  RESERVED_IPS=$(dctl compute reserved-ip list --format IP,DropletID --no-header \
    | awk -v ids=" $DROPLET_IDS " 'index(ids, " " $2 " ") {print $1}' | xargs)
fi

FW_ID=$(dctl compute firewall list --format ID,Name --no-header | awk -v n="$FW_NAME" '$2 == n {print $1; exit}')

# DNS: A records in DigitalOcean-managed zones that point at this deployment's IPs.
DNS_RECORDS=()   # "zone record-id name ip"
OUR_IPS=" ${RESERVED_IPS} ${DROPLET_IPS} "
if [ -n "${OUR_IPS// /}" ]; then
  for zone in $(dctl compute domain list --format Domain --no-header 2>/dev/null || true); do
    while read -r rid rtype rname rdata; do
      [ "${rtype:-}" = "A" ] || continue
      [[ "$OUR_IPS" == *" ${rdata} "* ]] && DNS_RECORDS+=("${zone} ${rid} ${rname} ${rdata}")
    done < <(dctl compute domain records list "$zone" --format ID,Type,Name,Data --no-header 2>/dev/null || true)
  done
fi

TAG_EXISTS=false
dctl compute tag get "$TAG" &>/dev/null && TAG_EXISTS=true

# ── Show what will be destroyed ──────────────────────────────────────

echo -e "${BOLD}${RED}The following resources will be PERMANENTLY DELETED:${RESET}"
echo ""

FOUND=false
if [ -n "$DROPLETS" ]; then
  FOUND=true
  while read -r did dname dstatus dip dregion; do
    echo -e "  ${RED}▸${RESET} Droplet:      ${BOLD}${dname}${RESET} (${did}, ${dstatus}, ${dregion}, ${dip}) and its disk and backups"
  done <<< "$DROPLETS"
fi
for ip in $RESERVED_IPS; do
  FOUND=true
  echo -e "  ${RED}▸${RESET} Reserved IP:  ${ip}"
done
if [ -n "$FW_ID" ]; then
  FOUND=true
  echo -e "  ${RED}▸${RESET} Firewall:     ${FW_NAME} (${FW_ID})"
fi
for r in "${DNS_RECORDS[@]}"; do
  read -r zone rid rname rdata <<< "$r"
  echo -e "  ${RED}▸${RESET} DNS record:   A ${rname} in ${zone} → ${rdata}"
done
for k in $SSH_KEY_IDS; do
  kname=$(awk -v id="$k" '$1 == id {print $2}' <<< "$KEY_LIST")
  [ -z "$kname" ] && continue
  FOUND=true
  echo -e "  ${RED}▸${RESET} SSH key:      ${kname} (${k}) ${DIM}(account side only — your local key file is kept)${RESET}"
done
if [ "$TAG_EXISTS" = true ]; then
  FOUND=true
  echo -e "  ${RED}▸${RESET} Tag:          ${TAG}"
fi

if [ "$FOUND" = false ]; then
  echo -e "  ${DIM}No Adhara Engine resources for '${VM_NAME}' in this account. Nothing to destroy.${RESET}"
  echo ""
  exit 0
fi

if [ -z "$DROPLET_IDS" ]; then
  echo ""
  warn "No Droplet found, so reserved IPs and DNS records can't be matched to this deployment."
  warn "Check Networking → Reserved IPs and Domains in the control panel for leftovers."
fi

echo ""
warn "This action is IRREVERSIBLE. All data on the Droplet will be permanently lost."
warn "This includes databases, deployed sites, uploaded images, configuration and Droplet backups."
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

# ── DNS records ──────────────────────────────────────────────────────

for r in "${DNS_RECORDS[@]}"; do
  read -r zone rid rname rdata <<< "$r"
  dctl compute domain records delete "$zone" "$rid" --force
  ok "DNS record deleted: A ${rname} in ${zone}"
done

# ── Reserved IPs (unassign first, then release) ─────────────────────

for ip in $RESERVED_IPS; do
  info "Releasing reserved IP ${ip}..."
  dctl compute reserved-ip-action unassign "$ip" >/dev/null 2>&1 || true
  for i in $(seq 1 12); do
    if out=$(dctl compute reserved-ip delete "$ip" --force 2>&1); then
      ok "Reserved IP released: ${ip}"
      break
    fi
    if [ "$i" -eq 12 ]; then
      err "Could not release ${ip}: ${out}"
      break
    fi
    sleep 5   # unassign is asynchronous
  done
done

# ── Droplets ─────────────────────────────────────────────────────────

for d in $DROPLET_IDS; do
  info "Deleting Droplet ${d}..."
  dctl compute droplet delete "$d" --force
  ok "Droplet deleted: ${d}"
done

# ── Firewall ─────────────────────────────────────────────────────────

if [ -n "$FW_ID" ]; then
  info "Deleting firewall ${FW_NAME}..."
  dctl compute firewall delete "$FW_ID" --force
  ok "Firewall deleted: ${FW_NAME}"
fi

# ── SSH keys added by the deploy script ─────────────────────────────

DELETED_KEY_NAMES=""
for k in $SSH_KEY_IDS; do
  kname=$(awk -v id="$k" '$1 == id {print $2}' <<< "$KEY_LIST")
  [ -z "$kname" ] && continue
  dctl compute ssh-key delete "$k" --force
  DELETED_KEY_NAMES+=" ${kname}"
  ok "SSH key deleted from account: ${kname}"
done

# ── Tags ─────────────────────────────────────────────────────────────

for t in $TAG $SSH_KEY_TAGS; do
  dctl compute tag delete "$t" --force >/dev/null 2>&1 && ok "Tag deleted: ${t}" || true
done

# ── Done ─────────────────────────────────────────────────────────────

echo ""
echo -e "${BOLD}${GREEN}══════════════════════════════════════════════════════════════════${RESET}"
echo -e "${BOLD}${GREEN}  Teardown Complete${RESET}"
echo -e "${BOLD}${GREEN}══════════════════════════════════════════════════════════════════${RESET}"
echo ""
if [ -n "$DELETED_KEY_NAMES" ]; then
  echo -e "  ${DIM}Local private key(s) were kept. Remove them if no longer needed, e.g.:${RESET}"
  for k in $DELETED_KEY_NAMES; do echo -e "    ${DIM}rm ~/.ssh/${k} ~/.ssh/${k}.pub${RESET}"; done
fi
echo -e "  ${DIM}DNS records at providers other than DigitalOcean must be removed manually.${RESET}"
echo ""
