#!/usr/bin/env bash
# Local Docker Compose deploy (run on the machine that hosts the stack).
#
# Pulls the target git branch, restarts the compose stack with a rebuild.
# Optionally wipes named volumes (Postgres / Redis data).
#
# Usage (on the host, from any cwd):
#   ./scripts/deploy.sh              # update + rebuild, keep volumes
#   ./scripts/deploy.sh --wipe       # same, but ``docker compose down -v``
#   ./scripts/deploy.sh -b main      # branch to deploy (default: main)
#
# Env overrides:
#   DEPLOY_BRANCH=main
#   COMPOSE_FILE=docker-compose.yml  # optional extra compose file(s)

set -euo pipefail

usage() {
  cat <<'EOF'
Usage: deploy.sh [options]

  -b, --branch NAME   Git branch to checkout/pull (default: main)
      --wipe          docker compose down -v (deletes volumes)
      --no-pull       Skip git fetch/checkout/pull
  -h, --help          Show this help

Run this script on the deployment host (e.g. after SSH). It does not
SSH to a remote machine.

WARNING: --wipe deletes Postgres/Redis volumes (cities, bias, positions).
City discovery must repopulate on the next boot.
EOF
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

BRANCH="${DEPLOY_BRANCH:-main}"
WIPE=0
DO_PULL=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    -b | --branch)
      BRANCH="${2:?--branch requires a name}"
      shift 2
      ;;
    --wipe)
      WIPE=1
      shift
      ;;
    --no-pull)
      DO_PULL=0
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

DEPLOY_SCRIPT="${SCRIPT_DIR}/deploy.sh"
SCRIPT_HASH_BEFORE=""
if [[ -f "${DEPLOY_SCRIPT}" ]]; then
  SCRIPT_HASH_BEFORE=$(sha256sum "${DEPLOY_SCRIPT}" | awk '{print $1}')
fi

echo "==> repo ${REPO_ROOT}"
echo "==> branch ${BRANCH}  wipe=${WIPE}  pull=${DO_PULL}"

if [[ "${DO_PULL}" -eq 1 ]]; then
  echo "==> git fetch + checkout ${BRANCH}"
  git fetch origin
  git checkout "${BRANCH}"
  git pull --ff-only origin "${BRANCH}"
fi

if [[ -n "${SCRIPT_HASH_BEFORE}" && "${DEPLOY_SELF_REEXEC:-}" != 1 ]]; then
  SCRIPT_HASH_AFTER=$(sha256sum "${DEPLOY_SCRIPT}" | awk '{print $1}')
  if [[ "${SCRIPT_HASH_BEFORE}" != "${SCRIPT_HASH_AFTER}" ]]; then
    echo "==> deploy.sh updated by pull; re-running with new script"
    export DEPLOY_SELF_REEXEC=1
    exec "${DEPLOY_SCRIPT}" "$@"
  fi
fi

echo "    HEAD=$(git rev-parse --short HEAD) $(git log -1 --pretty=%s)"

if [[ "${WIPE}" -eq 1 ]]; then
  echo "==> docker compose down -v (wipes volumes)"
  docker compose down -v
else
  echo "==> docker compose down (volumes kept)"
  docker compose down
fi

echo "==> docker system prune -f (dangling images, stopped containers, build cache)"
docker system prune -f

echo "==> docker compose up --build -d"
docker compose up --build -d

echo "==> waiting for containers"
sleep 5
docker compose ps

echo "==> deploy finished"
