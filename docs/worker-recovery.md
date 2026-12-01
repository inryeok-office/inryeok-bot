# Worker runtime recovery

Public `/health/live` and `/health/ready` cover ingress and database access.
They do not prove that reviews can run. The host watchdog checks the worker
container and executor service independently. A paused queue is healthy for
maintenance but does not claim jobs.
When processing is enabled, a stale pending queue also causes a failed
watchdog result even if the container is running.

## Boot and restart contract

- `/etc/tmpfiles.d/inryeok-bot-runtime.conf` creates `/run/inryeok-bot` as
  `inryeok-executor:inryeok-worker 0750` during early boot. Install it before
  enabling the worker service.
- The executor owns `/run/inryeok-bot/executor.sock` at group mode `0660` and
  preserves the directory across restarts. Never replace the directory while
  the worker has it mounted.
- `inryeok-bot-worker.service` starts Compose after Docker and requests the
  executor. The worker probes executor `GET /health` before each claim. A
  delayed or restarted executor cannot cause a new claim while unavailable.
- Docker retries a crashed worker at most five times. Persistent failure stays
  visible as an exited/unhealthy container and a failed host watchdog.
- The host watchdog runs DB inspection from **web**, not worker. It reports old
  PENDING jobs but never fails, retries, or discards them by age. While
  processing is paused it does not recover stale jobs or deliveries.

## Safe deployment

1. Record hostname, clean checkout SHA, Alembic revision, Compose and systemd
   states, processing version, and queue counts. Inspect every PENDING job
   against current PR state and head before a resume decision.
2. With authorized root access, create a PostgreSQL backup using
   `scripts/backup_postgres.sh` and verify it using
   `scripts/verify_backup_restore.sh` before changing production policy or
   files. Keep the verified backup path and previous source SHA for rollback.
3. Pause via the audited `python scripts/manage_queue.py pause` command in web
   or the admin operations page. Verify `processing_paused=true`, RUNNING=0,
   and PROCESSING delivery=0. Wait for in-flight work instead of terminating it.
4. With a clean checkout at the reviewed commit and authorized root access,
   run `scripts/deploy_worker_recovery.sh --apply EXPECTED_SHA`. It locks the
   deployment, checks the paused queue, verifies GitHub key metadata, creates
   and restore-tests another current PostgreSQL backup, saves previous units,
   installs tmpfiles and units, builds the application image, synchronizes the
   separately installed executor, and recreates web and worker. It leaves
   processing paused. Backup paths are printed on success.
5. Verify worker running/healthy with a stable restart count, executor active
   and socket accessible, watchdog success, web and PostgreSQL healthy, public
   GET health, and unchanged queue counts and attempts. Read only bounded,
   redacted log metadata.
6. Resolve the backlog separately. Do not resume merely because the worker is
   healthy. Resume only after a reviewed disposition and authorization for
   production review execution.

The deploy script does not fetch or merge code, migrate, resume, retry Jobs,
or invoke the model. A protected-branch merge and root execution are separate
authorized operations. The root-only key preflight may correct file metadata;
it never reads or prints key contents.

## Rollback

Record the previous production SHA before replacing the checkout. The deploy
script saves the previous units and tmpfiles definition under the printed
`unit_backup` path and verifies a SQL backup in the official backup directory.
Keep processing paused. Restore the previous clean source revision and saved
units, reload systemd, build the previous web image, resynchronize the executor
from that source, and recreate web/worker in that order. Disable the new worker
unit if it did not previously exist. Confirm service health and unchanged queue
state before considering a resume. There is no schema migration in this change;
the SQL backup is retained for data recovery, not routinely restored. The old
Egg Hosting server is not an assumed rollback target.

## Troubleshooting

- OCI `open /run/inryeok-bot: no such file or directory`: check the installed
  tmpfiles definition and directory before worker start. Do not substitute a
  Docker-created root-owned directory.
- Worker running but unhealthy: check executor systemd state, socket metadata,
  then `python -m app.jobs.health` in worker. The probe performs an executor GET
  and a database `SELECT 1`.
- Executor restart disconnects worker: compare host and mounted directory
  inode and confirm `RuntimeDirectoryPreserve=yes`. With processing paused,
  recreate only worker if a historical mount is stale.
- Watchdog failed: inspect its exit status and bounded host output. It can run
  with worker down because DB inspection uses web. Old pending jobs are
  diagnostic evidence, not permission to alter historical records.
