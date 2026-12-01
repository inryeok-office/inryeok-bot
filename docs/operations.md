# Operations

The GitHub App works after installation with the global review defaults.
Repository settings in the admin dashboard override only fields that are set.
Unset overrides inherit the global value.

Profiles are conservative, balanced (the default), and thorough. They change the
review prompt and validation policy without lowering the confidence floor.
Model choices are limited to the server-side `CODEX_MODEL_ALLOWLIST`.
An empty value uses the Codex CLI default model.

Use a fixed HTTPS `PUBLIC_BASE_URL` for production.
Cloudflare Quick Tunnels are for development testing only.
Administrators sign in with GitHub and must have repository admin permission.

Production ingress uses host Nginx with Certbot. Compose Caddy is disabled by
default and retained only under the `legacy-caddy` profile for rollback; its
data/config volumes must be preserved.

The Codex executor is installed in a separate virtualenv and is not rebuilt by
the web/worker image build. After changing `app/codex` or the review schema,
run `sudo scripts/sync_executor_runtime.sh` before restarting web/worker. The
command installs only the local package, restarts the executor unit, verifies it
is active, and prints source/package hashes without exposing source or secrets.
It does not recreate containers. Use `docs/worker-recovery.md` for the ordered,
queue-paused deployment and rollback procedure.

## Database backup and restore

Create a Git-ignored `backups` directory in the Compose project.
Then run `scripts/backup_postgres.ps1`.
The script writes a partial file first and renames it only after `pg_dump` succeeds.

```powershell
./scripts/backup_postgres.ps1
```

To restore, stop web and worker first.
Then pipe a reviewed backup into `psql` in the same container.
Restoration changes data and must be performed deliberately by an operator.
