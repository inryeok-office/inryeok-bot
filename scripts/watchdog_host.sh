#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo 'watchdog host check requires root' >&2
  exit 2
fi

cd /opt/inryeok-bot/app
exec 8>/run/lock/inryeok-bot-deploy.lock
flock -s -n 8 || { echo 'watchdog skipped: deployment in progress'; exit 0; }
exec 9>/run/lock/inryeok-bot-watchdog.lock
flock -n 9 || { echo 'watchdog already running'; exit 0; }

# The web service has the same application and database access as the worker,
# but stays available when the worker is down. It never runs a review model.
docker compose exec -T web python scripts/watchdog.py --apply

container="$(docker compose ps -q worker)"
if [[ -z "$container" ]]; then
  echo 'watchdog worker=missing'
  exit 1
fi
status="$(docker inspect --format '{{.State.Status}}' "$container")"
health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$container")"
if [[ "$status" != running || "$health" != healthy ]]; then
  echo "watchdog worker_status=$status worker_health=$health"
  exit 1
fi
if ! systemctl is-active --quiet inryeok-codex-executor.service; then
  echo 'watchdog executor=inactive'
  exit 1
fi
echo 'watchdog worker=healthy executor=active'
