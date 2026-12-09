#!/usr/bin/env bash
# Build-time check: boot the engine exactly as a buyer's first boot would,
# verify it works, then stop. cleanup.sh wipes everything it created.
# Fails the image build on any problem.
set -euo pipefail
DIR=/opt/adhara-engine
fail() { echo "[smoke-test] FAIL: $*" >&2; (cd "$DIR" && docker compose ps -a && docker compose logs --tail 50) >&2 || true; exit 1; }

/usr/local/sbin/adhara-firstboot || fail "first boot script failed"
cd "$DIR"

[ -s .env ] || fail "no .env generated"
grep -q '^SETUP_CODE_SHA256=[0-9a-f]\{64\}$' .env || fail "no setup code hash"
grep -q 'build-placeholder' .env && fail "placeholder secret in .env"
[ -s "${ADHARA_CODE_FILE:-/root/adhara-setup-code}" ] || fail "no setup code file"

curl -fsS --max-time 5 http://127.0.0.1:8000/health >/dev/null || fail "API not healthy"
[ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/)" = 200 ] || fail "UI not served on port 80"
curl -fsS http://127.0.0.1/api/v1/setup/claim | grep -q '"available":true' || fail "setup claim not available"

for svc in api worker ui traefik db redis docker-socket-proxy; do
  state=$(docker compose ps --format '{{.Service}} {{.State}}' | awk -v s="$svc" '$1==s{print $2}')
  [ "$state" = running ] || fail "$svc is '${state:-missing}'"
done
# Traefik must be able to read containers (routing for deployed sites)
sleep 3
if docker compose logs traefik 2>&1 | grep -q '"providerName":"docker".*"level":"error"\|"level":"error".*"providerName":"docker"'; then
  fail "Traefik cannot talk to Docker"
fi

docker compose stop >/dev/null
echo "[smoke-test] OK"
