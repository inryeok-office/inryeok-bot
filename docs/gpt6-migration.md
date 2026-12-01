# GPT-6 catalog migration and review attribution

The PostgreSQL model catalog is authoritative. Public OpenAI model pages do
not establish access through the production executor account. The application
never selects an unverified catalog entry, and it does not change an enqueued
Job's model or effort snapshot when the global default changes.

## Candidate metadata

Register these IDs with the existing `scripts/manage_models.py add-candidate`
command (`--apply --actor ACTOR --reason REASON`). Each call requires a model
ID, display name, purpose, and description. Candidate rows are disabled until
the executor verification succeeds. Keep existing GPT-5.6 rows enabled.

| ID | Display name | Intended purpose | First effort to verify |
| --- | --- | --- | --- |
| `gpt-6.2-sol` | GPT-6.2 Sol | Default code review | medium |
| `gpt-6.2-astra` | GPT-6.2 Astra | Complex security and architecture review | high |
| `gpt-6.1-sol` | GPT-6.1 Sol | General review alternative | medium |
| `gpt-6.1-terra` | GPT-6.1 Terra | Usage efficient review | medium |
| `gpt-6-luna` | GPT-6 Luna | Small bounded tasks | medium |

`gpt-6-sol` is an approved fallback candidate only if the preferred Sol models
cannot be verified. Do not choose Astra as the global default automatically.
Verify the intended effort first: the first successful verification sets the
catalog's recommended/default effort. The only verification efforts supported
by this application are low, medium, and high. A failed combination remains
unavailable. Do not set `pro` mode or attempt higher efforts.

## Production sequence

1. Record the clean deployed SHA, executor and CLI versions, DB revision,
   processing state, PENDING/RUNNING jobs, current global model and explicit
   repository overrides. Preserve Job snapshots and historical catalog rows.
2. Create an official PostgreSQL backup and verify an isolated restore before
   changing production. Retain the previous source SHA and unit definitions.
   Follow `docs/worker-recovery.md` for the root-only deployment and rollback
   requirements. PR #1's worker recovery changes must remain in the deployed
   source.
3. Pause with the audited `scripts/manage_queue.py pause` command. Confirm no
   RUNNING Jobs or PROCESSING deliveries before replacing web, worker, or the
   separately installed executor. Do not release an unverified backlog.
4. Deploy the reviewed source and synchronize the executor package using the
   established root-only procedures. Confirm the schema hash and installed
   CLI version without printing auth files or model output.
5. Register candidates with `manage_models.py add-candidate`. Run one bounded
   `scripts/verify_codex_model.py` fixture per model/effort through the worker's
   executor socket, with an independently observed `--cli-version` and unique
   `--execution-id`. The fixture never calls GitHub. Inspect only its safe
   result and `manage_models.py list` metadata. Test low/high only where needed
   and supported; do not repeat terminal failed combinations automatically.
6. If GPT-6.2 Sol medium succeeds, set the audited global default via
   `manage_models.py set-default --model gpt-6.2-sol --effort medium --apply
   --actor ACTOR --reason REASON`. Otherwise test GPT-6.1 Sol, then GPT-6 Sol
   at medium. Preserve GPT-5.6 Sol medium if none succeeds. Never promote a
   candidate based only on public documentation or a fabricated record.
7. Check the global and inherited repository effective settings, explicit
   overrides, worker health, executor connectivity, and a non-publishing
   review payload fixture. Resume only after the queue disposition remains
   safe. No production test Review, comment, or reaction is required.

The footer is deterministic application presentation. `Reviewed with` requires
a successful ReviewPass whose explicit model matches a verified Job snapshot.
The executor does not provide independent provider-confirmed model identity;
other cases are labeled as recorded configurations, CLI default, or unknown.
Only successful passes contribute to multi-pass attribution. The line appears
before the unchanged hidden review marker and never in inline comments.

For rollback, use the audited `set-default` command to restore the previously
recorded `gpt-5.6-sol / medium` policy. This does not rewrite queued Job
snapshots or disable the GPT-6 candidates. Code rollback uses the preserved
source SHA and unit backup; the verified SQL backup is for data recovery, not
routine model-policy rollback.

Official references: [model selection](https://developers.openai.com/api/docs/guides/model-selection),
[reasoning effort and standard mode](https://developers.openai.com/api/docs/guides/reasoning),
and [GPT-6.2 Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol).
