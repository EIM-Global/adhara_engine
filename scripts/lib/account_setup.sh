# shellcheck shell=bash
# Shared by the deploy scripts: after the engine is up, offer to run
# `adhara-engine setup` on THIS machine so the CLI, Claude Code skills and
# the MCP server are connected to the new engine with a scoped AI token.
#
# Usage: offer_account_setup <engine-url> <admin-token> <manual-hint>
#   engine-url   e.g. http://203.0.113.7 or https://engine.example.com
#   admin-token  the engine's ADHARA_ENGINE_TOKEN (may be empty)
#   manual-hint  the command to show if the user says no / setup fails
# Expects the caller's info/ok/warn/ask_yn helpers and color variables.

_repo_root() { cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd; }

ensure_cli() {
  command -v adhara-engine &>/dev/null && return 0
  local root; root="$(_repo_root)"
  info "Installing the adhara-engine CLI from ${root}/cli ..."
  if command -v uv &>/dev/null; then
    uv tool install --force --from "${root}/cli" adhara-engine-cli >/dev/null || return 1
  elif command -v pipx &>/dev/null; then
    pipx install --force "${root}/cli" >/dev/null || return 1
  else
    python3 -m pip install --user --quiet "${root}/cli" || return 1
  fi
  # uv/pipx/pip --user all install into ~/.local/bin
  export PATH="$HOME/.local/bin:$PATH"
  command -v adhara-engine &>/dev/null
}

wait_for_engine() {
  local url="$1"
  for _ in $(seq 1 60); do
    if curl -fsS -m 5 -k "${url}/health" >/dev/null 2>&1; then return 0; fi
    sleep 5
  done
  return 1
}

offer_account_setup() {
  local url="$1" token="$2" hint="$3"
  echo ""
  echo -e "${BOLD}Account setup for AI tools${RESET}"
  echo -e "  Creates a tenant, a workspace and a scoped AI token, saves a CLI profile,"
  echo -e "  installs the Claude Code skills and registers the MCP server on this machine."
  echo ""
  echo -e "  ${DIM}(Or do it in the browser: sign in at ${url} and open Setup — ${url}/setup)${RESET}"
  echo ""
  if ! ask_yn "Run 'adhara-engine setup' now?" "y"; then
    echo -e "  ${DIM}Later, run: ${hint}${RESET}"
    return 0
  fi
  if ! ensure_cli; then
    warn "Couldn't install the CLI. Install it with: pip install ./cli — then run: ${hint}"
    return 0
  fi
  info "Waiting for ${url}/health ..."
  if ! wait_for_engine "$url"; then
    warn "The engine isn't answering yet (a TLS certificate can take a few minutes)."
    echo -e "  ${DIM}Run later: ${hint}${RESET}"
    return 0
  fi
  if [ -n "$token" ]; then
    ADHARA_ADMIN_TOKEN="$token" adhara-engine setup --url "$url" \
      || warn "Setup did not finish. Re-run: ${hint}"
  else
    warn "Couldn't read the admin token from the server."
    adhara-engine setup --url "$url" || warn "Setup did not finish. Re-run: ${hint}"
  fi
}
