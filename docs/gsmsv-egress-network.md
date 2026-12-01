# GSMSV outbound network

GSMSV production attaches `web` and `worker` to a dedicated `github_egress`
bridge network. Its MTU is 1400, which keeps public GitHub HTTPS traffic below
the confirmed path MTU. The default bridge remains the internal PostgreSQL
network; PostgreSQL is not attached to `github_egress`.

Before recreating web or worker, run the root-only secret preflight without
printing the key:

```bash
/opt/inryeok-bot/app/deploy/prepare_github_app_secret.sh \
  /opt/inryeok-bot/secrets/github-app.pem
```

It requires `root:inryeok-worker`, mode `0640`, and group GID `10001`. It
changes host file metadata only, never key contents.
The worker-recovery deploy script runs this preflight before container
recreation. The queue must first be paused and drained; see
`docs/worker-recovery.md`.
