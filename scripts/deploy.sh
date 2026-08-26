#!/usr/bin/env bash
# Deploy the bot to the VPS from this machine.
#
# On the server: checkout/pull main, wipe compose volumes, rebuild and start.
# WARNING: ``docker compose down -v`` deletes Postgres/Redis volumes
# (cities, bias, positions). City discovery must repopulate on boot.
#
# Usage:
#   ./scripts/deploy.sh
#   DEPLOY_HOST=root@1.2.3.4 DEPLOY_PATH=/root/projects/polymarket-bot ./scripts/deploy.sh

set -euo pipefail

DEPLOY_HOST="${DEPLOY_HOST:-root@13.140.180.180}"
DEPLOY_PATH="${DEPLOY_PATH:-/root/projects/polymarket-bot}"
DEPLOY_BRANCH="${DEPLOY_BRANCH:-main}"

echo "==> Deploying ${DEPLOY_BRANCH} to ${DEPLOY_HOST}:${DEPLOY_PATH}"

ssh -o StrictHostKeyChecking=accept-new "${DEPLOY_HOST}" bash -s -- \
  "${DEPLOY_PATH}" "${DEPLOY_BRANCH}" <<'REMOTE'
set -euo pipefail
DEPLOY_PATH="$1"
DEPLOY_BRANCH="$2"

cd "${DEPLOY_PATH}"

echo "==> git fetch + checkout ${DEPLOY_BRANCH}"
git fetch origin
git checkout "${DEPLOY_BRANCH}"
git pull --ff-only origin "${DEPLOY_BRANCH}"
echo "    HEAD=$(git rev-parse --short HEAD) $(git log -1 --pretty=%s)"

echo "==> docker compose down -v (wipes volumes)"
docker compose down -v

echo "==> docker compose up --build -d"
docker compose up --build -d

echo "==> waiting for containers"
sleep 8
docker compose ps

echo "==> deploy finished"
REMOTE

echo "==> done"
