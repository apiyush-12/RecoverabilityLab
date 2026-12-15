# Troubleshooting

## Docker

### Docker Desktop refuses every engine operation

```
Error response from daemon: Sign in to continue using Docker Desktop.
Membership in the [org] organization is required.
```

Docker Desktop requires an authenticated session under some organisation
policies. Sign in through the Docker Desktop UI. Nothing in this project can
run without a working engine. This is the condition under which Phases 2, 3
and 4 were written, which is why every Docker-dependent behaviour is listed as
unverified in [TESTING.md](TESTING.md).

### A service never becomes healthy

```bash
docker compose ps
docker compose logs --tail=100 <service>
```

`storage-init` is expected to exit 0 after creating the buckets. It is a
one-shot job, not a long-running service.

### Port already in use

Every published port is configurable in `.env`: `BACKEND_HOST_PORT`,
`DEMO_APP_HOST_PORT`, `FRONTEND_HOST_PORT`, `POSTGRES_HOST_PORT`,
`SEAWEEDFS_S3_HOST_PORT`, `RESEARCH_APP_HOST_PORT`. Change the value and
`docker compose up -d` again.

### Docker Desktop does not start

Check that WSL 2 is installed and current (`wsl --status`, then
`wsl --update` from an administrator PowerShell), that virtualisation is
enabled in firmware, and that your organisation's sign-in requirement is met.
Restart Docker Desktop; if it still fails, use *Troubleshoot → Restart* in
Docker Desktop. Do not run the stack with a workaround that mounts the Docker
socket into a container; nothing in this project needs it.

### "Cannot connect to the Docker daemon" / engine unavailable

`docker version` shows no `Server` section. Docker Desktop is not running or
is still starting. Wait for "Engine running" and retry. Every `docker compose`
command needs the engine.

### An image fails to build

- `COPY shared: not found`: run `docker compose build` from the repository
  root; the backend and verifier images build from there to include `shared/`.
- Package download errors: retry; a corporate proxy may need Docker Desktop's
  proxy settings.
- `pnpm install --frozen-lockfile` fails in the frontend image: the lockfile
  no longer matches `package.json`. On the host run
  `corepack pnpm install` in `frontend/` and commit nothing else.
- Force a clean rebuild of one image: `docker compose build --no-cache backend`.

### A required environment variable is missing

`docker compose config --quiet` prints `variable is not set` warnings, or a
service exits at start. Copy any missing name from `.env.example` into `.env`.
[CONNECTIONS.md](CONNECTIONS.md) lists which service needs which variable and
which tokens must match between services.

## Infrastructure, backup and verification

### PostgreSQL connection errors

`GET /api/v1/system/status` shows `postgresql` unhealthy, or a backup fails at
`BACKING_UP_DATABASE` with a connection error: check `docker compose ps
postgres` (must be healthy) and that `POSTGRES_USER`/`POSTGRES_PASSWORD` in
`.env` are the values the volume was initialised with. PostgreSQL applies
them only when the volume is first created; changing them later needs the
same change inside the database, not a new volume.

### PostgreSQL client version mismatch

`pg_dump: server version mismatch` or `pg_restore` refusing the archive: the
`postgresql-client-16` packages in `backend/Dockerfile` and
`verifier/Dockerfile` must match the `postgres:16.x` image. Check with
`docker compose exec backend pg_dump --version` and
`docker compose exec verifier pg_restore --version`.

### SeaweedFS identity permissions

`AccessDenied` from a backup or verification: the scoped identities in
`infra/seaweedfs/s3_config.json.template` use per-bucket actions. Confirm the
keys in `.env` match the template's variables and recreate `seaweedfs`
(`docker compose up -d --force-recreate seaweedfs`). If your SeaweedFS build
rejects per-bucket actions, the documented fallback (widening the backup
identity) weakens a boundary; record it if you use it.

### Buckets missing / object-storage initialisation

`docker compose logs storage-init` should end with the created bucket list.
If it timed out waiting for the endpoint, raise `STORAGE_INIT_TIMEOUT` and run
`docker compose up -d storage-init` again; it is idempotent.

### Backup job fails

Open **Jobs and Logs**; the failing stage and sanitised error are recorded.
A backup interrupted by a restart is marked FAILED on purpose (its package is
incomplete). "pg_dump executable not found" means the backend image was built
without the client; rebuild it.

### Backup coordination errors

- "no internal coordination token is configured": set `INTERNAL_API_TOKEN`.
- "the application rejected the internal coordination token": backend and
  demo app hold different values; both read `INTERNAL_API_TOKEN`; restart both.
- "application writes are already paused": a previous lease is still active;
  it clears after `WRITE_PAUSE_LEASE_SECONDS`.

### Recovery worker failures

Verifications end `ERROR` with `INFRA_WORKER_UNAVAILABLE` or
`INFRA_RECOVERY_*`: the lab failed, not the backup (the backup becomes
INCONCLUSIVE). Check `docker compose ps verifier recovery-postgres
recovery-seaweedfs`, `docker compose logs verifier`, and that
`VERIFIER_INTERNAL_TOKEN` is identical for `backend` and `verifier`.
`GET /api/v1/verifications/environment` reports readiness.

### Manifest validation failures

A verification FAILED at `VALIDATING_MANIFEST` with `MANIFEST_INVALID`,
`UNSAFE_MANIFEST_PATH` or `CHECKSUM_MISMATCH` is a finding about that package:
it is missing, malformed, points outside its prefix, or its bytes no longer
match. Do not edit the package to make it pass; take a new backup. Scenario C
produces this deliberately.

### Model artifact integrity failure

Activation or prediction reports that the artifact "does not match the
checksum recorded at training time": the file under `ML_MODELS_DIR` changed
after training. Run `docker compose exec backend python -m app.ml.cli
verify-artifact --model-id ML-0001`. Retrain rather than editing the
recorded checksum; joblib executes code on load.

### A research dataset is missing

`train`, `tune` or `evaluate` says the dataset version is not registered or
its files are missing: export it with `research.cli export` (in the research
runner) and check `GET /api/v1/research/datasets`. Nothing substitutes a
missing dataset.

### The console says "Cannot reach http://localhost:8000"

The backend is not running, its port changed, or the frontend was built with a
different `VITE_API_BASE_URL` (baked in at build time). Check
`docker compose ps backend`, `Invoke-RestMethod http://localhost:8000/api/v1/health`,
and rebuild with `docker compose up --build -d frontend` after changing the
URL. The header shows `Control plane: unreachable` until it answers; pages
show error states rather than empty figures.

### CORS errors in the browser console

Add the origin you use to `CORS_ALLOW_ORIGINS` in `.env` and restart the
backend.

### The overview loads slowly

Infrastructure probes wait on each service. If a host cannot be resolved (for
example when the backend runs outside Docker), each probe takes several
seconds; other sections of the overview render independently.

## Research mode

### Every research endpoint returns HTTP 409

Research mode is off. That is the default. Set `RESEARCH_MODE_ENABLED=true`
in `.env` and recreate the backend:

```bash
docker compose up -d --force-recreate backend
```

### Research mutations return HTTP 503

Research mode is on but `RESEARCH_INTERNAL_TOKEN` is empty. The endpoints
refuse rather than run unauthenticated. Set a value and recreate the backend
and the runner.

### Research mutations return HTTP 401

The `X-Internal-Token` header is missing or does not match. The runner reads
its token from `RESEARCH_INTERNAL_TOKEN`; make sure the backend and the runner
were given the same value and both were recreated after the change.

### `research-postgres` or `research_app` is not running

They are behind a Compose profile:

```bash
docker compose --profile research up -d
```

### The runner refuses to touch a resource

```
OwnershipError: refusing to operate on bucket 'company-invoices'
```

This is the safety net working. The runner only ever operates on the
configured research database, research bucket and research application
registration, and the names must also *look* like research resources. Check
`RESEARCH_S3_BUCKET`, `RESEARCH_POSTGRES_DB` and `RESEARCH_APPLICATION_ID`.

Do not widen a credential or rename a production resource to get past this.
If the runner cannot reach something, the question is whether it should.

### A run will not start: "a research run is already running"

The recovery environment serves one verification at a time, so runs do not
overlap. Finish, cancel or resume the existing run:

```bash
docker compose exec research-runner python -m research.cli status
docker compose exec research-runner python -m research.cli resume --run-id RR-0001
```

### A run is stuck as INTERRUPTED

The control plane restarted while the run was executing. Scenarios caught
mid-flight are marked INTERRUPTED, never FAILED, because an interrupted
scenario says nothing about the backup it was testing. Resume it:

```bash
docker compose exec research-runner python -m research.cli resume --run-id RR-0001
```

## Dataset generation

### "no scenario produced a usable training row"

Every candidate was excluded. Look at `excluded_cases.csv`, or at the run's
scenarios, to see why. The common causes:

- the run was cancelled before any scenario completed;
- every verification errored, meaning the recovery environment was unavailable
  (check `GET /api/v1/verifications/environment`);
- no feature snapshots were captured, meaning verifications were requested
  through the ordinary endpoint rather than `POST /research/scenarios/{id}/verify`.

### "dataset version already exists"

Choose a new version, or pass `--overwrite` when you genuinely mean to replace
a published export.

### The quality report says UNUSABLE

Three things cause it: structural leakage, no recoverable samples, or no
unrecoverable samples. The report names which. A single-class dataset usually
means the configuration asked for only healthy scenarios, or every faulty
scenario errored rather than failing.

### The quality report warns about a perfectly separating feature

A single column predicts the label on every row. That is a research weakness,
not a bug, and the export deliberately does not block on it. Find out why the
column separates: usually either the dataset is too small for the separation
to be meaningful, or the generator correlated something it should not have.
Do not simply drop the column without understanding it.

### Expected and actual outcomes disagree

This is recorded, not corrected. A `HEALTHY` scenario that failed, or an
injected fault that verified clean, is a finding. Check the verification
report for that backup:

```
GET /api/v1/verifications/{verification_id}/report
```

An injected fault that produces a clean verification usually means the fault
did not take effect, not that the verification is wrong.

### Verifications all return ERROR

ERROR means the lab failed, not the backup. Check the recovery environment:

```bash
curl http://localhost:8000/api/v1/verifications/environment
```

If `VERIFIER_RESEARCH_FAULT_PREFIX` is set to something broad, the verifier
will treat matching packages as infrastructure failures by design. It should
be empty except while running the infrastructure-error scenario.

## Migrations

### `alembic check` reports drift

A model was changed without a migration. Generate one and review it by hand;
do not accept an autogenerated batch operation that recreates a table, because
that is how indexes get silently dropped.

### Downgrade leaves dataset files behind

Deliberate. `downgrade 0003` drops the four research tables but does not
delete exported datasets from disk. Remove them yourself if you mean to.

## Frontend

### `pnpm install` fails with an unknown error opening a package file

Some environments block symlink creation, which pnpm's default linker needs.
Use the hoisted linker:

```bash
pnpm config set node-linker hoisted
pnpm install
```

### The Research page shows an empty state

That is honest, not broken. The page shows real runs and real datasets. With
no research run executed, there is nothing to show, and the page names the CLI
command that would produce something. It never displays sample rows or
simulated progress.

## Tests

### Backend tests fail with an import error for `rlab_shared`

Add the shared package to the path:

```bash
PYTHONPATH=".:../shared" python -m pytest -q
```

```powershell
$env:PYTHONPATH=".;../shared"; python -m pytest -q
```

### Ten `demo_app` tests are skipped

They need live PostgreSQL and object storage and skip automatically when those
are unreachable. Start the stack to run them.

## Risk prediction

### Every prediction says MODEL_UNAVAILABLE

Expected until a model has been trained on a real dataset and activated.
The response carries the reason. Check `GET /api/v1/ml/status`:

- `ml_enabled: false` means `ML_ENABLED` is off in the environment.
- `registered_model_count: 0` means nothing has been trained yet.
- A non-zero count with no active model means a model exists but nobody has
  activated it. That is deliberate: training does not put a model into
  service.

### Activation is refused with HTTP 409

Read the message. There are four reasons, and each says which applies:

- the model's origin is FIXTURE, so it was trained on unit-test data and
  can never be activated
- its status does not allow activation
- it was trained under a different feature schema version, so retrain
- its artifact no longer matches the SHA-256 recorded at training time

### Training fails with a dataset error

This is the intended behaviour for a dataset that cannot support a
defensible model. The message names the specific rule: too few rows,
too few workload groups, too few confirmed failures, a single-class split,
group overlap between splits, or a feature schema mismatch.

Nothing is generated to fill the gap. Generate a real dataset first with
`research.cli generate` and `research.cli export`.

### A model trained, but the metrics look poor

Likely real rather than a bug. With a small dataset and few workload
groups, differences between models are often within noise, and the
comparison table reports the numbers without claiming significance. Check
the majority-class and deterministic-rule baselines in the comparison: if
the learned model does not beat them, it has not learned anything useful.

### A prediction has no uncertainty score

The ensemble is not fitted when fewer than three workload groups exist in
the training split, or when fewer than two members can be fitted. The
reason is recorded in the model's `uncertainty_metrics`. A missing score is
reported as missing rather than filled in.

### A prediction carries input quality flags

Not an error. The input is unlike the training data in a specific way:
values outside the training range, a category the model never saw, mostly
missing predictors, or no workload history. Treat the estimate with more
caution, which is exactly what the flag is for.

### A verification status did not change after predicting

Correct. A prediction never changes a verification status, and a LOW
estimate is not a successful restore test. If you want verification
evidence, run a verification.

### `scipy` emits an OptimizeWarning about `iprint`

A version mismatch between scikit-learn and a newer SciPy. The pinned
`scipy==1.15.1` in `backend/requirements.txt` avoids it. It is noise, not a
failure, but a pinned pair keeps the logs readable.

## Verification scheduling

### A plan says MODEL_UNAVAILABLE and ran RULE_BASED

Expected while no research model is active. The plan asked for a model-based
strategy, found none, and fell back explicitly. `fallback_reason` says why:
ML disabled, no active model, an active model that is not research-trained,
or a feature-schema mismatch. The plan is valid, budget-constrained and
labelled not AI-generated. To get an ML-ranked plan, train and activate a
research model (SETUP_AND_RUN step 6). Do not activate a fixture model to
"make it work": activation refuses it, and the scheduler refuses it again.

### A plan says NO_PREDICTIONS_AVAILABLE

A model is active but could not score any eligible candidate. Look at the
items' `prediction_status`: `INSUFFICIENT_DATA` (features could not be
extracted), `INFERENCE_ERROR`, or `MODEL_UNAVAILABLE` (artifact missing or
checksum mismatch; run `app.ml.cli verify-artifact --model-id ...`).

### No eligible candidates

`GET /api/v1/scheduling/candidates` lists every excluded backup with its
reason. Common ones:

| Reason | Meaning and fix |
| --- | --- |
| `RECENTLY_VERIFIED` | Verified within `verified_backup_retest_interval_hours`. Working as intended. |
| `FAILED_RETEST_NOT_DUE`, `INCONCLUSIVE_RETEST_NOT_DUE` | Retest interval not yet elapsed. |
| `RESERVED_BY_ACTIVE_PLAN` | Another approved, running or interrupted plan holds it. Finish or cancel that plan. |
| `RESEARCH_WORKLOAD_BACKUP`, `RESEARCH_FIXTURE` | Research material never enters a normal plan. |
| `NO_MANIFEST_REFERENCE` | Not a complete package. |
| `CURRENTLY_VERIFYING` | A verification is in flight. |

`incomplete_backup_count` counts QUEUED, RUNNING and FAILED backups, which are
not recovery points at all. With no backups, create one first.

### Everything is deferred, or nothing fits the budget

Each deferred item says why: `EXCEEDS_TOTAL_BUDGET` (one test alone costs more
than the whole budget), `INSUFFICIENT_REMAINING_BUDGET`, or
`MAXIMUM_TESTS_REACHED`. Without verification history, estimates use
development constants (flagged `DEVELOPMENT_DEFAULT_CONSTANTS`) and the
policy's `minimum_estimated_test_cost_seconds`. Raise the budget, lower the
minimum cost, or run a few verifications so the estimator has real medians.
A deferred backup is not healthy; it just did not fit this window.

### Approval refused: predictions are stale

A model-based DRAFT older than the policy's `prediction_max_age_minutes` cannot
be approved, because its predictions are no longer fresh. Generate a new plan.
Stale stored predictions are never reused; the planner regenerates them.

### Approval refused: reserved, or another plan is still active

Two plans cannot reserve the same backup (enforced by a unique index), and a
policy can have only one approved, running or interrupted plan. Cancel the
other plan or let it finish, then generate a fresh plan.

### A plan stays RUNNING and nothing dispatches

- `GET /api/v1/scheduling/status` must report
  `verification_scheduler_enabled: true`; the thread is the only dispatcher.
  Check `docker compose logs backend | Select-String verification-scheduler`.
- An item showing `waiting: verification VR-... is using the recovery
  environment` is waiting for another verification (manual or another
  plan); the lab runs one at a time.
- If the backup worker is disabled (`BACKUP_WORKER_ENABLED=false`), dispatched
  verification jobs stay QUEUED. The plan waits; nothing is lost.

### Verification worker unavailable

Dispatched items finish with outcome `ERROR` (inconclusive), category
`INFRA_WORKER_UNAVAILABLE`. That says nothing about the backups. Fix the
verifier (see the Phase 3 entries in the README), then generate a new plan:
inconclusive backups become eligible again after
`inconclusive_retest_interval_hours`.

### A plan is INTERRUPTED

The backend restarted mid-plan. The in-flight verification is recorded as
INTERRUPTED (inconclusive); pending items keep their reservations. Resume with
`POST /api/v1/scheduling/plans/{id}/execute` or release them with `.../cancel`.

### Duplicate scheduling attempts

A periodic policy is skipped while it has a DRAFT, APPROVED, RUNNING or
INTERRUPTED plan, so cycles never stack up. Approve or cancel the open DRAFT.
Dispatch itself cannot duplicate: the item is linked to its run in the run's
own transaction, and only the scheduler thread dispatches (the API and CLI
only change state). Do not run a second backend replica: there is no leader
election.

### The plan overran its budget

Possible by design. Selection never exceeds the budget in *estimated*
seconds, but a running verification is never killed to honour an estimate.
The report shows `budget_overrun_seconds` and per-item estimate error; later
items were skipped with `INSUFFICIENT_EXECUTION_BUDGET`. As real history
accumulates, estimates switch from development constants to medians.

### `evaluate` or `tune` refuses the dataset

The message names the rule: dataset not research data; model not
research-trained; model trained on a different dataset version; training split
requested; tuning requested on a split other than validation; no
`total_verification_duration_seconds` column; more than half of the split
missing observed cost or label; feature schema mismatch. Each guards against
a result that would look like evidence and not be. Re-export the dataset with
the Phase 4 pipeline or train on the matching version.

### `evaluate` reports no interval

Grouped resampling needs at least 10 independent workload groups in the
split. With fewer, the whole split is used once and the report says so.
Generate more workload groups rather than lowering the threshold.

## Safety reminders

- Never commit `.env`.
- `docker compose down -v` deletes every database, object and backup in the
  lab. There is no undo.
- Deleting an application registration removes only its control plane
  configuration. It never deletes the protected database or its files, and the
  API returns HTTP 409 if the application still owns backup records.
