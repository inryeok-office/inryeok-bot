#!/usr/bin/env bash
set -Eeuo pipefail

# Install the reviewed source already checked out on the host. This script
# never fetches code, changes Job rows, or resumes processing.
if [[ "${1:-}" != --apply || -z "${2:-}" || "${EUID}" -ne 0 ]]; then
  echo 'usage (root): deploy_worker_recovery.sh --apply EXPECTED_SHA' >&2
  exit 2
fi
expected_sha="$2"
app_root=/opt/inryeok-bot/app
cd "$app_root"
exec 9>/run/lock/inryeok-bot-deploy.lock
flock -n 9 || { echo 'another deployment is running' >&2; exit 1; }

actual_sha="$(git rev-parse HEAD)"
[[ "$actual_sha" == "$expected_sha" ]] || { echo 'deployed source SHA mismatch' >&2; exit 1; }
[[ -z "$(git status --porcelain=v1)" ]] || { echo 'deployed source is dirty' >&2; exit 1; }
docker compose config --quiet

queue_state="$(docker compose exec -T postgres psql -U reviewbot -d reviewbot -X -A -t -F '|' -c "
SELECT processing_paused,
       (SELECT count(*) FROM review_jobs WHERE status='RUNNING'),
       (SELECT count(*) FROM webhook_deliveries WHERE status='PROCESSING')
FROM global_review_settings WHERE id=1;")"
[[ "$queue_state" == 't|0|0' ]] || {
  echo 'processing must be paused with no RUNNING jobs or PROCESSING deliveries' >&2
  exit 1
}

# The existing root-only preflight enforces the key's owner, group, and mode.
"$app_root/deploy/prepare_github_app_secret.sh" /opt/inryeok-bot/secrets/github-app.pem
backup="$(BACKUP_DIR=/var/backups/inryeok-bot "$app_root/scripts/backup_postgres.sh")"
POSTGRES_IMAGE=inryeok-postgres:17.7-gosu1.19 \
  "$app_root/scripts/verify_backup_restore.sh" "$backup" >/dev/null
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
unit_backup="/var/backups/inryeok-bot/recovery-units-$stamp"
install -d -m 0700 "$unit_backup"
printf '%s\n' "$actual_sha" >"$unit_backup/source-sha"
for name in inryeok-codex-executor.service inryeok-bot-watchdog.service inryeok-bot-worker.service; do
  if [[ -f "/etc/systemd/system/$name" ]]; then
    cp -a "/etc/systemd/system/$name" "$unit_backup/$name"
  fi
done
if [[ -f /etc/tmpfiles.d/inryeok-bot-runtime.conf ]]; then
  cp -a /etc/tmpfiles.d/inryeok-bot-runtime.conf "$unit_backup/"
fi
chmod -R go-rwx "$unit_backup"

install -m 0644 deploy/inryeok-bot-runtime.conf /etc/tmpfiles.d/
systemd-tmpfiles --create /etc/tmpfiles.d/inryeok-bot-runtime.conf
for name in inryeok-codex-executor.service inryeok-bot-watchdog.service inryeok-bot-worker.service; do
  install -m 0644 "deploy/$name" /etc/systemd/system/
done
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/inryeok-codex-executor.service \
  /etc/systemd/system/inryeok-bot-worker.service \
  /etc/systemd/system/inryeok-bot-watchdog.service
systemctl enable inryeok-bot-worker.service

# Build first. Stop only the worker while the queue is paused, then refresh
# the executor package and web/worker image in their documented order.
docker compose build web
if systemctl is-active --quiet inryeok-bot-worker.service; then
  systemctl stop inryeok-bot-worker.service
fi
docker compose stop worker
INRYEOK_DEPLOY_LOCK_HELD=1 "$app_root/scripts/sync_executor_runtime.sh"
docker compose up -d --no-deps --force-recreate --wait web
systemctl restart inryeok-bot-worker.service
docker compose exec -T worker python -m app.jobs.health
worker_container="$(docker compose ps -q worker)"
[[ -n "$worker_container" ]] || { echo 'worker container missing' >&2; exit 1; }
for _ in $(seq 1 30); do
  health="$(docker inspect --format '{{.State.Health.Status}}' "$worker_container")"
  [[ "$health" == healthy ]] && break
  sleep 2
done
[[ "$health" == healthy ]] || { echo 'worker did not become healthy' >&2; exit 1; }
directory_metadata="$(stat -c '%U:%G:%a' /run/inryeok-bot)"
socket_metadata="$(stat -c '%U:%G:%a' /run/inryeok-bot/executor.sock)"
[[ "$directory_metadata" == 'inryeok-executor:inryeok-worker:750' ]] || {
  echo 'executor runtime directory metadata mismatch' >&2; exit 1;
}
[[ "$socket_metadata" == 'inryeok-executor:inryeok-worker:660' ]] || {
  echo 'executor socket metadata mismatch' >&2; exit 1;
}
systemctl start inryeok-bot-watchdog.service

queue_after="$(docker compose exec -T postgres psql -U reviewbot -d reviewbot -X -A -t -F '|' -c "
SELECT processing_paused,
       (SELECT count(*) FROM review_jobs WHERE status='RUNNING'),
       (SELECT count(*) FROM webhook_deliveries WHERE status='PROCESSING')
FROM global_review_settings WHERE id=1;")"
[[ "$queue_after" == 't|0|0' ]] || { echo 'queue changed during deployment' >&2; exit 1; }
echo "deployment verified sha=$actual_sha backup=$backup unit_backup=$unit_backup queue_paused=true"
