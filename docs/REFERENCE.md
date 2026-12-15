# RecoverabilityLab — detailed reference

> This is the full, phase-by-phase reference that served as the README
> through Phase 6. It is preserved unchanged below for its detail
> (verification levels, isolation properties, demonstration scenarios, the
> 61 manual checks, per-phase API tables). The concise project overview is
> now [`../README.md`](../README.md), the operational runbook is
> [`SETUP_AND_RUN.md`](SETUP_AND_RUN.md), and the current runtime checklist
> is [`FINAL_CHECKLIST.md`](FINAL_CHECKLIST.md). Where this file and those
> differ, those are current. Section links below refer to this file.

Research prototype for **uncertainty-aware cloud backup verification and recovery**.
RecoverabilityLab's central question is not "did a backup job succeed?" but
"can this recovery point restore a *working application*?".

This repository is built phase by phase. **Phases 1 to 6 are implemented**:
the foundation and demo application, a real backup engine, isolated recovery
verification, a research dataset-generation framework, a risk-prediction
pipeline, and an uncertainty-aware, budget-constrained verification scheduler.

Several things that sound like results are not. **No research dataset has been
generated**, because that needs Docker and real backup and verification runs.
**No model has been trained on research data and none has been activated**, so
this repository contains no performance claim of any kind. The Phase 5
pipeline has been exercised end to end on synthetic fixtures, which are marked
as such and produce models the registry refuses to activate. **No verification
plan has executed against a live stack and no scheduling experiment has been
run**, so nothing here claims the proposed scheduler beats any baseline.

| Document | What it covers |
|---|---|
| [`PROJECT_CONTEXT.md`](../PROJECT_CONTEXT.md) | The project contract and the seven-phase roadmap. |
| [`docs/progress.md`](progress.md) | Phase status and test evidence. |
| [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) | Services, data flows and security boundaries, with diagrams. |
| [`docs/SETUP_AND_RUN.md`](SETUP_AND_RUN.md) | Every command, for bash and PowerShell. |
| [`docs/CONNECTIONS.md`](CONNECTIONS.md) | Connection references, identities and who holds what. |
| [`docs/DATASET.md`](DATASET.md) | The research dataset: rows, labels, leakage rules, splitting. |
| [`docs/ML.md`](ML.md) | Risk prediction: pipeline, calibration, uncertainty, registry, API. |
| [`docs/SCHEDULING.md`](SCHEDULING.md) | Verification scheduling: eligibility, utility, strategies, budgets, execution, evaluation. |
| [`docs/TESTING.md`](TESTING.md) | What is tested, what passed, what remains unverified. |
| [`docs/TROUBLESHOOTING.md`](TROUBLESHOOTING.md) | Symptoms and fixes. |

## 1. What is implemented

### Phase 1—foundation

| Piece | What it is |
|---|---|
| **Demo invoice application** | A small, self-contained FastAPI service representing a company's production workload: customers, orders and invoices in PostgreSQL, with real PDF invoices in S3-compatible object storage. |
| **RecoverabilityLab control plane** | A separate FastAPI service that registers protected applications and monitors real infrastructure health. Its metadata lives in SQLite, managed with Alembic. |
| **Operations console** | A deliberately plain React + Vite + TypeScript UI (sidebar and tables) wired to the real APIs. No mock data, no placeholder pages. |
| **Lab infrastructure** | Docker Compose provisioning PostgreSQL, SeaweedFS (S3-compatible), both APIs and the frontend on an internal network. |

### Phase 2—backup engine

| Piece | What it is |
|---|---|
| **Backup repository** | A dedicated `recoverability-backups` bucket with its own scoped credentials, kept separate from the source bucket. |
| **PostgreSQL backup engine** | Real `pg_dump` custom-format archives, produced through `subprocess` with an argument list and a timeout. |
| **Object backup engine** | Paginated, streamed object copies with SHA-256 computed from the actual bytes. |
| **Coordinated capture** | The demo application pauses writes and drains in-flight writes before the capture, under a lease so a crashed worker cannot leave it read-only. |
| **Manifest and checksums** | `manifest.json` and `checksums.json` written into the package, the manifest last. |
| **Jobs and scheduling** | Durable job records with timestamped logs, an in-process worker, and a single-owner interval scheduler driven by per-application policies. |

### Phase 3—isolated recovery and verification

| Piece | What it is |
|---|---|
| **Isolated recovery environment** | A separate PostgreSQL server and a separate SeaweedFS instance, each with its own volume and credentials, on a recovery-only Docker network. |
| **Verification worker** | A separate service that restores a backup and validates it. It holds no production database credentials, read-only access to the backup repository, and write access only inside the recovery environment. |
| **Backup integrity validation** | The manifest, the checksum document and the control plane's own record are cross-checked, every path is proven to stay inside the package, and the archive's SHA-256 is recomputed from the stored bytes. |
| **Restoration engines** | `pg_restore` into a generated, single-use database under a restricted non-superuser role; objects restored into a generated, single-use bucket under their original keys. |
| **Five validation levels** | Integrity, file format, database structure and content, cross-service application consistency, and the real application answering real HTTP requests. |
| **Evidence-based reports** | Every check records what was expected, what was observed and how long it took, so a verdict can be audited instead of trusted. |

### Phase 4—research dataset generation

| Piece | What it is |
|---|---|
| **Research environment** | A separate PostgreSQL instance, a separate object storage bucket, a separate application registration and a scoped identity, all behind a Compose profile and a configuration flag that is off by default. |
| **Synthetic workload generator** | Deterministic, seeded, fictional invoice workloads in three size profiles, generated into the research database and bucket only. |
| **Eight controlled scenarios** | Healthy, unusual-but-healthy, missing referenced object, invalid PDF, corrupted backup artifact, temporal mismatch, schema incompatibility, and a genuine verification infrastructure error. |
| **Feature capture** | Twenty-four predictors plus three policy columns, all available before restoration, captured in the same call that requests the verification so the ordering is structural. |
| **Ground-truth labelling** | Labels come from executed verifications only. PASSED is 0, FAILED is 1, and ERROR, INTERRUPTED and incomplete runs are excluded with a recorded reason. |
| **Leakage prevention** | The export raises on a forbidden column, an identifier used as a feature, or a workload group spanning two splits. |
| **Dataset export** | Versioned, checksummed CSV and JSONL with group-aware splits, a quality report and a dataset card. |
| **Research CLI and APIs** | Nine `research.cli` subcommands and twenty control plane endpoints, read endpoints open, every mutation gated on research mode and an internal token. |

> **Nothing in Phase 2 through Phase 6 has been run against live services.**
> The code, Dockerfiles and Compose configuration are complete, and the
> non-Docker tests pass (864 control plane in Phase 6, including 194 new
> scheduler tests; at Phase 5, 109 verification worker, 117 research runner
> and 24 demo application, with 10 demo application integration tests
> skipped), but Docker Desktop has been unavailable throughout. Section 14 and
> [`docs/TESTING.md`](TESTING.md) list exactly what remains unverified.
>
> **No research dataset has been generated.** Producing one requires the
> running research infrastructure, because every label comes from an executed
> backup and an executed recovery verification.
>
> **No model has been trained on research data, and none has been activated.**
> The Phase 5 pipeline has been run end to end only on synthetic fixtures,
> which are marked as such and produce models that cannot be activated. This
> repository therefore contains no measurement of how well recovery failure
> can be predicted.

### The distinction this project is built around

Three different claims are kept separate everywhere, because collapsing them
is the failure this project studies:

| Claim | Where it is recorded | What it does not mean |
|---|---|---|
| The backup **was created** | `Backup.status = COMPLETED` | Nothing about whether it can be restored. |
| The backup **can be restored** | `VerificationRun.restore_succeeded` | Nothing about whether the application works on the restored data. |
| The application **recovers** | `VerificationRun.application_recovered` | Only as of that run, against that backup. |

A fourth state matters just as much. When the verification environment itself
fails, the run is recorded as `ERROR` and the backup becomes `INCONCLUSIVE`,
never `VERIFICATION_FAILED`. A broken lab is not a broken backup, and a report
that conflated the two would be worse than no report.

### Credential handling

The control plane never accepts or stores a connection URL, password or access
key. Credentials live only in server-side environment configuration and are
exposed internally as named **connection references** (`demo_postgres`,
`demo_s3`, `demo_app_health`). Registration accepts those reference names, and
API responses return only non-secret details (host, port, database name,
endpoint URL, bucket). This also means the connection-test endpoint cannot be
pointed at an arbitrary URL.

The verification worker extends the same idea by separation of process rather
than only of code. It runs as its own service with its own credential set: no
production database credentials at all, an object-storage identity restricted
to read and list on the backup repository, and write access only to the
isolated recovery environment. It therefore cannot modify a completed backup
package or touch company data even if a bug in it tried to. The control plane,
in turn, holds no recovery credentials: it dispatches to the worker and records
what comes back.

## 2. Prerequisites

| Requirement | Notes |
|---|---|
| Docker Desktop (with Docker Compose v2) | Required to run the stack. Must be signed in if your organization enforces it. |
| ~5 GB free disk | Images plus persistent volumes, including the backup repository. |
| Python 3.12 (optional) | Only to run backend tests or the verification scripts on the host. |
| Node 22 + pnpm 9 (optional) | Only to run the frontend dev server on the host. **pnpm only**; do not use npm, Yarn or Bun. |

Everything required to *run* the project is inside Docker. The host tools are
only needed for host-side development and testing.

## 3. Environment configuration

Copy the example file and adjust ports if any are already in use:

```powershell
# PowerShell
Copy-Item .env.example .env
```

```bash
# Bash
cp .env.example .env
```

`.env.example` documents every setting: host port mappings, PostgreSQL
credentials, SeaweedFS S3 credentials, bucket names, log levels and the
frontend API base URLs. **The values shipped in `.env.example` are
development-only credentials for a local lab.** `.env` is git-ignored; never
commit real secrets.

Phase 2 adds these variables:

| Variable | Purpose |
|---|---|
| `BACKUP_S3_BUCKET` | Backup repository bucket (default `recoverability-backups`). |
| `BACKUP_S3_ACCESS_KEY`, `BACKUP_S3_SECRET_KEY` | Scoped repository credentials: read-only on the source bucket, read/write on the repository bucket. |
| `INTERNAL_API_TOKEN` | Shared token the control plane uses to call the demo application's write-pause endpoints. Server-side only. |
| `WRITE_PAUSE_LEASE_SECONDS` | How long the application keeps writes paused if the worker never resumes (default 900). |
| `WRITE_PAUSE_DRAIN_TIMEOUT_SECONDS` | How long to wait for in-flight writes to drain before aborting the pause (default 30). |
| `PG_DUMP_PATH`, `PG_DUMP_TIMEOUT_SECONDS` | `pg_dump` executable and its execution timeout (default 1800). |
| `BACKUP_WORKER_ENABLED` | Set `false` to run the API without executing backup jobs. |
| `SCHEDULER_ENABLED`, `SCHEDULER_POLL_SECONDS` | The single scheduler owner, and how often it checks for due policies. |
| `STORAGE_INIT_TIMEOUT` | How long the bucket initialiser waits for the S3 endpoint. |

Generate your own `INTERNAL_API_TOKEN` for anything beyond a throwaway lab:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

## 4. Start the environment

```powershell
docker compose up --build -d
```

Watch the services become ready:

```powershell
docker compose ps
docker compose logs -f backend demo_app
```

Startup order is enforced by Compose: PostgreSQL must pass `pg_isready`, the
`storage-init` job must create both buckets, and the demo application must be
started before the backend (whose worker needs the write-pause endpoint).
`storage-init` is idempotent: it waits for the S3 endpoint, checks whether each
bucket exists, and creates only what is missing.

## 5. Service URLs and ports

All services bind to **loopback only** (`127.0.0.1`).

| Service | Container | Host URL | Host port to container port |
|---|---|---|---|
| Operations console (frontend) | `rlab-frontend` | http://localhost:5173 | 5173 to 80 |
| RecoverabilityLab control plane | `rlab-backend` | http://localhost:8000, docs at `/docs` | 8000 to 8000 |
| Demo invoice API | `rlab-demo-app` | http://localhost:8001, docs at `/docs` | 8001 to 8001 |
| PostgreSQL (demo database) | `rlab-postgres` | `localhost:5433` | 5433 to 5432 |
| SeaweedFS S3 endpoint | `rlab-seaweedfs` | http://localhost:8333 | 8333 to 8333 |
| Bucket initialiser (one-shot) | `rlab-storage-init` | not exposed | not exposed |
| Verification worker | `rlab-verifier` | not exposed | not exposed |
| Recovery PostgreSQL | `rlab-recovery-postgres` | not exposed | not exposed |
| Recovery SeaweedFS | `rlab-recovery-seaweedfs` | not exposed | not exposed |

Internally the services reach each other by Compose service name on the `rlab`
network: `postgres:5432`, `seaweedfs:8333`, `demo_app:8001`, `backend:8000`.
SeaweedFS's master, volume and filer ports are **not** published to the host.

The three recovery services are deliberately **not** published to the host. The
recovery database and recovery storage sit on a second network, `rlab-recovery`,
which only they and the verification worker can reach. The worker is the single
service on both networks; everything else on `rlab` has no route to the recovery
environment at all.

Persistent named volumes: `postgres_data`, `seaweedfs_data` (source objects and
the backup repository), `control_plane_data` (the SQLite control plane
database), `backup_work` (the temporary capture workspace, kept off the
metadata volume so a large transfer cannot fill the database's disk),
`recovery_postgres_data` and `recovery_seaweedfs_data` (the isolated recovery
environment, which never shares storage with company data), and `verifier_work`
(the worker's temporary download space).

## 6. Backup architecture

### How a coordinated backup runs

A backup is requested over HTTP, but the capture runs in a background worker,
so the request returns immediately with `202 Accepted`:

```text
POST /api/v1/applications/{id}/backups   ->  202 { backup_id, job_id }

worker:
  QUEUED
  VALIDATING_CONFIGURATION   check connection refs, repository, free prefix
  ACQUIRING_LOCK             one backup per application at a time
  PAUSING_WRITES             application stops accepting mutations and
                             drains in-flight writes
  BACKING_UP_DATABASE        pg_dump --format=custom, SHA-256, upload
  BACKING_UP_OBJECTS         paginated listing, stream each object, SHA-256
  GENERATING_MANIFEST        checksums.json, then manifest.json LAST
  FINALIZING_BACKUP          record sizes, counts and comparison metadata
  COMPLETED
```

Writes resume in a `finally` path, so they are released on every exit path
including failures. If the worker dies outright, the application-side lease
expires and writes resume on their own.

### Why the manifest is written last

`manifest.json` is uploaded only after the database archive, every object and
`checksums.json` are stored. The presence of a manifest is therefore what
distinguishes a complete recovery point from a partial one, and a backup is
marked `COMPLETED` only after the manifest lands.

### Consistency scope: read this before trusting it

The write pause works because the demonstration application cooperates with it.
**This is not an atomic snapshot facility for arbitrary external
applications.** It is a mechanism specific to this controlled MVP workload.

### Recovery readiness

Every backup carries a `verification_status`, which is a statement about
*recovery readiness* and not about the backup job:

| Value | Meaning |
|---|---|
| `UNTESTED` | Captured and stored. Nothing is known about whether it restores. |
| `VERIFYING` | A verification run is in progress. Still not a claim either way. |
| `VERIFIED` | Restored into the isolated environment and validated, as of the last run. |
| `VERIFICATION_FAILED` | A run found a real problem with the backup. |
| `INCONCLUSIVE` | The verification environment failed, or the control plane restarted mid-run. The backup has not been proven bad. |

A `COMPLETED` backup is `UNTESTED` until a verification run says otherwise.
Only the latest result is stored on the backup; the full history lives in
`verification_runs` and is never overwritten, so a backup that verified last
week and fails today shows both.

### Backup repository structure

```text
recoverability-backups/
└── applications/
    └── invoice-management/
        └── BK-0001/
            ├── database.dump          # pg_dump custom format, for pg_restore
            ├── objects/
            │   └── invoices/
            │       ├── INV-001.pdf    # original source keys preserved
            │       └── INV-002.pdf
            ├── checksums.json         # SHA-256 per artifact
            └── manifest.json          # written last; marks the package complete
```

The repository bucket is separate from `company-invoices`, and the backup
identity is read-only on the source bucket, so the backup engine cannot modify
or delete the company's production objects. This is **logical separation for an
MVP**. It is not immutable, off-site or WORM storage, and checksums establish
integrity, not authenticity.

Backup packages are immutable once written: a backup whose prefix is already
occupied is refused rather than overwriting an existing recovery point.

## 7. Recovery verification

### What a verification run does

A run walks fifteen stages. Each one is bounded, and cleanup always happens in
a `finally` block, scoped to the resources that run generated.

```text
VERIFICATION_QUEUED
  → VALIDATING_BACKUP                      is the lab available at all?
  → VALIDATING_MANIFEST                    manifest, paths, checksums.json
  → PREPARING_RECOVERY_ENVIRONMENT         create a single-use database + bucket
  → VERIFYING_ARCHIVE                      recompute SHA-256 from stored bytes
  → RESTORING_DATABASE                     pg_restore into the isolated database
  → RESTORING_OBJECTS                      stream, hash, upload, read back
  → VALIDATING_FILE_INTEGRITY              every object matched its digest
  → VALIDATING_FILE_FORMATS                PDFs actually parse
  → VALIDATING_DATABASE                    schema, foreign keys, counts, queries
  → VALIDATING_APPLICATION_RELATIONSHIPS   every file reference resolves
  → TESTING_RESTORED_APPLICATION           the real app, over real HTTP
  → GENERATING_REPORT
  → CLEANING_UP                            drop the database, delete the bucket
  → VERIFICATION_FINISHED
```

### The five validation levels

| Level | What it proves | What it cannot prove |
|---|---|---|
| 1. Integrity | The stored bytes hash to the recorded digests, and every artifact the manifest promises exists. | That the bytes are *useful*. |
| 2. File format | Restored PDFs parse and contain pages. Non-PDF files are only checked for being non-empty, and the report says so. | That the document content is correct. |
| 3. Database | The schema, foreign keys and row counts survived, and the application's own joins execute. | That the data matches anything outside the database. |
| 4. Cross-service consistency | Every `invoices.file_key` resolves to a restored object of the recorded size. | That the document behind a reference is the *right* one; only that one exists and matches its digest. |
| 5. Restored application | The real application starts against the restored data and serves real `GET` requests, including downloading invoice PDFs end to end. | That writes work; verification is read-only by design. |

**Level 4 is why this project exists.** Levels 1 to 3 can all pass on a backup
that is useless: the archive hashes correctly, the PDFs parse, the tables and
foreign keys are intact, and yet invoice rows point at documents that were
never captured. Only a check that joins the database's view of the world to the
object store's will catch that, because the two were backed up as separate
systems.

### Isolation, and what enforces it

| Property | How it is enforced |
|---|---|
| Restores never touch production PostgreSQL | The worker is given no production database credentials. |
| Restores never write to `company-invoices` | The worker is given no production storage credentials. |
| Completed backup packages are never modified | The `verifier_reader` SeaweedFS identity has `Read` and `List` on the backup bucket and nothing else. |
| Restoration is not privileged | `pg_restore` runs as `recovery_restore`, a non-superuser that cannot create roles or databases. |
| The restored application is not privileged | It runs as `recovery_app`, which holds `SELECT` and nothing more. |
| No arbitrary identifiers reach SQL or storage paths | Database and bucket names are *generated* (`rlab_recovery_<32 hex>`, `rlab-recovery-<32 hex>`) and pattern-checked before every use, including cleanup. |
| Nothing from a backup is executed | The application code is the verifier image's own copy of `demo_app`. The backup supplies data only; no restored file is executed and no document macro is run. |
| No container management | Nothing mounts the Docker socket, and no container is privileged. |
| Verification causes no outbound effects | Only `GET` endpoints are exercised. `POST /orders`, which would generate a document and write to storage, is never called. |

### Running a verification

From the console: open **Backups**, then press **Verify** on any `COMPLETED`
backup. The button is disabled when the recovery environment is unavailable,
and the page explains why. Progress appears on **Verification**, and the full
report is at **Verification → Report**.

From the API:

```powershell
# Check the recovery environment first
curl.exe http://localhost:8000/api/v1/verifications/environment

# Queue a verification (202 Accepted)
curl.exe -X POST http://localhost:8000/api/v1/backups/BK-0001/verify

# Follow it
curl.exe http://localhost:8000/api/v1/verifications/VR-0001

# The evidence-based report
curl.exe http://localhost:8000/api/v1/verifications/VR-0001/report
```

A verification is refused with **422** when the backup is not `COMPLETED` or
has no manifest, and with **409** when a run is already in flight. The recovery
environment serves one run at a time, so a second concurrent request is
refused rather than queued behind an unattributable restore.

### Reading a verdict

| Verdict | Read it as |
|---|---|
| `PASSED` | This backup restored and the application worked, as of this run. |
| `FAILED` | A finding about the backup. |
| `ERROR` | A finding about the lab. The backup was not tested. |
| `INTERRUPTED` | The control plane restarted mid-run. The outcome is unknown. |

Cleanup failures are recorded separately, in `cleanup_status` and
`cleanup_error`, and never change the verdict: failing to tidy up the lab says
nothing about whether the backup restores.

### Demonstration scenarios

Four scenarios exercise the distinctions above against the running stack:

```powershell
python scripts\scenarios.py --list
python scripts\scenarios.py --scenario A   # healthy backup, expect PASSED
python scripts\scenarios.py --scenario B   # missing referenced file
python scripts\scenarios.py --scenario C   # corrupted artifact
python scripts\scenarios.py --scenario D   # infrastructure unavailable
python scripts\scenarios.py --cleanup
```

The launcher runs `docker compose exec backend python -m app.scenarios`; add
`--print-only` to see the command without running it. Scenarios B and C build
**synthetic** packages under a dedicated `scenarios/` prefix with a fresh
timestamp, register them with a `BK-SCN-` id, and refuse to write to a prefix
that already exists. No real backup package is read, modified or deleted, and
`--cleanup` removes only the `BK-SCN-` records and the `scenarios/` prefix.

Two honest caveats. Scenario A is the only one that exercises a true
end-to-end restore, because it verifies a real backup produced by the Phase 2
engine. Scenarios B and C use a placeholder database archive rather than a real
`pg_dump` file, so they demonstrate the integrity and consistency levels and
will report a genuine `pg_restore` failure at the database stage. Scenario D is
operator-driven: stop `recovery-postgres`, queue a verification, and confirm
the run ends `ERROR` and `INCONCLUSIVE` rather than `VERIFICATION_FAILED`.

## 8. Running a backup

### From the console

1. Open http://localhost:5173 and go to **Backups**.
2. Select the registered application and choose **Create backup**.
3. The table shows the new backup as `QUEUED`, then `RUNNING`, refreshing every
   three seconds while work is in progress.
4. Choose **Details** for the manifest, object inventory, checksums and job logs,
   or open **Jobs** for the stage-by-stage timeline.

### From the API

```powershell
# Queue a backup (returns 202 immediately)
$accepted = Invoke-RestMethod -Method Post `
  -Uri http://localhost:8000/api/v1/applications/invoice-management/backups
$accepted

# Follow the job
Invoke-RestMethod "http://localhost:8000/api/v1/jobs/$($accepted.job_id)"

# Inspect the finished package
Invoke-RestMethod "http://localhost:8000/api/v1/backups/$($accepted.backup_id)"
Invoke-RestMethod "http://localhost:8000/api/v1/backups/$($accepted.backup_id)/manifest"
```

Only one backup per application can be queued or running at a time; a second
request returns `409 Conflict`.

## 9. Scheduling backups

Backup policies are per application and are stored in SQLite.

### From the console

The **Backups** page has a *Backup policy* section: enable scheduled backups,
set the interval, retention, and RPO and RTO targets, then save.

### From the API

```powershell
$policy = @{
  enabled                   = $true
  schedule_interval_minutes = 60
  retention_days            = 30
  rpo_minutes               = 60
  rto_minutes               = 30
} | ConvertTo-Json

Invoke-RestMethod -Method Put -ContentType 'application/json' -Body $policy `
  -Uri http://localhost:8000/api/v1/applications/invoice-management/backup-policy
```

The scheduler is a single owner inside the backend process. It checks every
`SCHEDULER_POLL_SECONDS` for policies whose interval has elapsed since the last
backup *attempt*, and it skips any application that already has a queued or
running backup or job. That is what prevents duplicate or overlapping jobs,
including across a restart.

**RPO and RTO are configured targets, not guarantees.** Nothing in this system
enforces them.

**Retention is stored and displayed only.** Phase 2 performs no destructive
retention cleanup; old backups are never deleted automatically.

## 10. Seed data

The demo application seeds itself on startup (`DEMO_APP_SEED_ON_STARTUP=true`),
creating **10 fictional customers, 20 orders, 20 invoice records and 20 real
PDF invoice objects** at `company-invoices/invoices/INV-0xx.pdf`.

Seeding is **idempotent**: customers are matched on their unique email, orders
are only added up to the target count, and a missing invoice row or missing PDF
object is repaired rather than duplicated. Running it repeatedly is safe.

Run it manually at any time:

```powershell
docker compose exec demo_app python -m seed.seed_data
```

The command prints a summary including `all_invoices_have_objects`, which
confirms every invoice record references an existing PDF, and exits non-zero if
any object is missing.

To disable automatic seeding, set `DEMO_APP_SEED_ON_STARTUP=false` in `.env`.

## 11. Database migrations

**Control plane (SQLite, Alembic).** Migrations are applied automatically by
the backend container's entrypoint on every start. To run them manually:

```powershell
docker compose exec backend alembic upgrade head
docker compose exec backend alembic current
docker compose exec backend alembic history
```

| Revision | Contents |
|---|---|
| `0001` | `applications` |
| `0002` | `backups`, `backup_policies`, `jobs`, `job_logs` |
| `0003` | `verification_runs`, `verification_checks`, readiness columns on `backups` |
| `0004` | `research_runs`, `research_scenarios`, `feature_snapshots`, `dataset_versions` |
| `0005` | `ml_models`, `ml_predictions` |
| `0006` | `verification_policies`, `verification_plans`, `verification_plan_items` (additive) |

To create a new migration after changing a control plane model:

```powershell
docker compose exec backend alembic revision --autogenerate -m "describe change"
```

**Demo application (PostgreSQL).** The demo app owns a small, stable schema
created with SQLAlchemy `create_all` on startup, which is idempotent. It is
intentionally not under Alembic: it represents a third-party workload, and no
phase so far evolves its schema.

## 12. API reference

### Control plane, `http://localhost:8000`

Phase 1:

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/health` | Control plane liveness plus its own SQLite database |
| GET | `/api/v1/system/status` | Real health of all five services and the registration count |
| GET | `/api/v1/applications` | List registered applications |
| POST | `/api/v1/applications` | Register an application |
| GET | `/api/v1/applications/connection-options` | Connection references an operator may select |
| GET | `/api/v1/applications/{id}` | Application detail |
| PATCH | `/api/v1/applications/{id}` | Update configuration |
| DELETE | `/api/v1/applications/{id}` | Remove the registration only, never company data |
| POST | `/api/v1/applications/{id}/test-connection` | Real PostgreSQL `SELECT 1` plus authorized bucket access |
| GET | `/api/v1/applications/{id}/health` | Query the application's allowlisted health endpoint |

Phase 2:

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/applications/{id}/backups` | Queue a backup; returns `202` with `backup_id` and `job_id` |
| GET | `/api/v1/backups` | Backup inventory; filter with `?application_id=` and `?status=` |
| GET | `/api/v1/backups/statistics` | Real aggregate counts for the overview page |
| GET | `/api/v1/backups/{backup_id}` | Backup record with sizes, digests and comparison metadata |
| GET | `/api/v1/backups/{backup_id}/manifest` | Stored `manifest.json` and `checksums.json` |
| GET | `/api/v1/backups/{backup_id}/logs` | Timestamped log lines for this backup |
| GET | `/api/v1/applications/{id}/backup-policy` | Stored policy (`404` when none is configured) |
| PUT | `/api/v1/applications/{id}/backup-policy` | Create or replace the policy |
| GET | `/api/v1/jobs` | Job list; filter with `?application_id=` and `?state=` |
| GET | `/api/v1/jobs/{job_id}` | Job with its logs |
| GET | `/api/v1/jobs/{job_id}/logs` | Job logs only |

Phase 3:

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/backups/{backup_id}/verify` | Queue a recovery verification; `202` with `verification_id` and `job_id`. `422` if the backup is not `COMPLETED` or has no manifest, `409` if a run is already in flight |
| GET | `/api/v1/backups/{backup_id}/verifications` | Full verification history for one backup, newest first |
| GET | `/api/v1/verifications` | Verification inventory; filter with `?application_id=` and `?status=` |
| GET | `/api/v1/verifications/statistics` | Fleet recovery readiness, with inconclusive counted apart from failed |
| GET | `/api/v1/verifications/environment` | Live readiness of the isolated recovery environment |
| GET | `/api/v1/verifications/{verification_id}` | One run with its measurements |
| GET | `/api/v1/verifications/{verification_id}/checks` | Every check, in order, with expected and observed values |
| GET | `/api/v1/verifications/{verification_id}/report` | The evidence-based report: verdict, plain-language explanation, per-level summary and failed checks |

### Verification worker, internal only

The worker is not published to the host and has no OpenAPI schema. Its
`/internal/*` endpoints require the `X-Internal-Token` header, compared in
constant time, and the control plane is their only intended caller. Its
unauthenticated `/health` endpoint reports only that the process is up, and
deliberately reveals nothing about the recovery environment or any run, so it
is safe for a container healthcheck.

Note what the dispatch request does **not** carry: no credentials. The control
plane names a backup package, and the worker reaches it with its own read-only
identity. A compromised control plane cannot use this endpoint to make the
worker read something it is not already permitted to read.

### Demo invoice application, `http://localhost:8001`

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Checks its own PostgreSQL and bucket access, and reports whether writes are paused |
| GET | `/customers` | List customers |
| GET | `/orders` | List orders |
| GET | `/orders/{order_id}` | Order with customer and invoice |
| POST | `/orders` | Create an order, its invoice record and its PDF object |
| GET | `/invoices` | List invoice records |
| GET | `/invoices/{invoice_id}` | Invoice record |
| GET | `/invoices/{invoice_id}/download` | Stream the actual PDF from object storage |

The demo application also exposes `/internal/write-pause` and
`/internal/write-resume`. These are **not** part of its public API: they are
hidden from the OpenAPI schema, require the `X-Internal-Token` header, and
exist only so the backup worker can establish a capture boundary.

Phase 5:

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/ml/status` | Whether a prediction can be made, and by which model |
| GET | `/api/v1/ml/models` | Registered models |
| GET | `/api/v1/ml/models/compare` | Side by side, ranked by average precision |
| GET | `/api/v1/ml/models/{model_id}` | One model's full detail |
| GET | `/api/v1/ml/models/{model_id}/metrics` | Validation, test, calibration, uncertainty, importance |
| POST | `/api/v1/ml/models/{model_id}/activate` | Make operational. 409 when refused |
| POST | `/api/v1/ml/models/{model_id}/deactivate` | Stand the active model down |
| GET | `/api/v1/ml/predictions` | Recent predictions, filterable |
| POST | `/api/v1/backups/{backup_id}/predict` | Predict for one backup |
| GET | `/api/v1/backups/{backup_id}/predictions` | Latest prediction and history |

There is deliberately **no training endpoint**. Training reads a dataset from
disk, runs for minutes, and writes artifacts that execute code when later
loaded, so it is a CLI operation an operator runs inside the backend
container.

Phase 6 (see [section 20](#20-intelligent-verification-scheduling-phase-6) and
[`docs/SCHEDULING.md`](SCHEDULING.md)):

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/verification-policies` | List verification policies |
| POST | `/api/v1/verification-policies` | Create a policy (201; created disabled, MANUAL_APPROVAL) |
| GET | `/api/v1/verification-policies/{policy_id}` | One policy |
| PATCH | `/api/v1/verification-policies/{policy_id}` | Edit; existing plans keep their frozen snapshot |
| GET | `/api/v1/scheduling/status` | Model status, scheduler and automation switches, strategies |
| GET | `/api/v1/scheduling/candidates` | Read-only candidate snapshot with eligibility and exclusion reasons |
| POST | `/api/v1/scheduling/plans` | Generate a DRAFT plan (preview; reserves nothing) |
| GET | `/api/v1/scheduling/plans` | Plan history; filter with `?status=` |
| GET | `/api/v1/scheduling/plans/{plan_id}` | One plan with its configuration snapshot |
| GET | `/api/v1/scheduling/plans/{plan_id}/items` | Every decision with inputs and explanation |
| POST | `/api/v1/scheduling/plans/{plan_id}/approve` | Approve and reserve the selected backups |
| POST | `/api/v1/scheduling/plans/{plan_id}/execute` | Start or resume execution; `202` |
| POST | `/api/v1/scheduling/plans/{plan_id}/cancel` | Stop further dispatch, release pending reservations |
| GET | `/api/v1/scheduling/plans/{plan_id}/report` | Planned versus actual cost, outcomes, overruns |
| GET | `/api/v1/scheduling/evaluations` | Saved offline evaluation reports, or an honest empty state |

## 13. Testing

### Control plane tests (no Docker required)

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
```

Or inside the running container:

```powershell
docker compose exec backend pytest
```

Phase 5 adds 299 control plane tests across `test_ml_dataset.py`,
`test_ml_preprocessing.py`, `test_ml_evaluation.py`, `test_ml_uncertainty.py`,
`test_ml_calibration.py`, `test_ml_explainability.py`, `test_ml_training.py`,
`test_ml_registry.py`, `test_ml_inference.py`, `test_ml_api.py` and
`test_ml_cli.py`. They use an explicitly test-only fixture dataset built by
`tests/ml_helpers.py`, which is loaded with `is_research_data=False` so every
model it produces is registered as FIXTURE and refused activation.

Phase 6 adds 194 control plane tests across `test_scheduling_scoring.py`,
`test_scheduling_algorithms.py`, `test_scheduling_cost.py`,
`test_scheduling_candidates.py`, `test_scheduling_planning.py`,
`test_scheduling_execution.py`, `test_scheduling_evaluation.py` and
`test_scheduling_api.py`. Model-based paths use registry rows relabelled
RESEARCH inside the test database only; the evaluation harness runs only on
the synthetic fixture, and its reports say they are not research evidence.

### Verification worker tests (no Docker required)

```powershell
cd verifier
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
```

These cover secret scrubbing, the generated-identifier guards, manifest and
integrity validation, the `pg_restore` argument list, object restoration and
cleanup scoping, all five validation levels, what the restored application is
and is not given, verdict classification, and the internal API. They use
in-memory doubles for S3 and PostgreSQL, so none of them needs Docker.

### Demo application tests

The write-gate and internal-API unit tests run anywhere. The integration tests
need the stack running and skip automatically when the demo API is unreachable.

```powershell
cd demo_app
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
```

### Acceptance verification scripts (stack must be running)

```powershell
pip install httpx
python scripts/verify_phase1.py
python scripts/verify_phase2.py
python scripts/verify_phase3.py
python scripts/verify_phase4.py
python scripts/verify_phase5.py
python scripts/verify_phase6.py
```

Each prints a PASS/FAIL line per acceptance criterion and exits non-zero if any
check fails. **None of these scripts has been executed**: Docker Desktop
has been unavailable throughout, so they describe checks that would be made,
not checks that have been made.

`verify_phase4.py` needs a research run to exist first; it exports a dataset
version named `verify-phase4` and overwrites it on each run.

### Research runner tests (no Docker required)

```powershell
cd research
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
```

117 tests covering configuration validation, seed reproducibility, workload
shape rules, resource ownership, fault-injection boundaries, log redaction and
the control plane client. [`docs/TESTING.md`](TESTING.md) describes every
suite and lists what remains unverified.

### Frontend production build

```powershell
cd frontend
corepack enable
pnpm install
pnpm run build
```

`pnpm run build` runs the TypeScript project build (`tsc -b`) followed by
`vite build`, so a type error fails the build.

### Frontend dev server (optional)

```powershell
cd frontend
Copy-Item .env.example .env.local
pnpm dev
```

## 14. Manual verification of Docker-dependent behaviour

These 61 steps require the running stack and have **not** been executed yet.
The `scripts/verify_phase*.py` scripts automate most of them; a few need
manual steps. Steps 36 to 48 cover risk prediction, and steps 49 to 61 cover
verification scheduling.

1. **Start the stack.** `docker compose up --build -d`, then `docker compose ps`
   until every service is healthy.
2. **Confirm pg_dump is present and matches the server.**
   `docker compose exec backend pg_dump --version` should report 16.x, and
   `docker compose exec postgres postgres --version` should also report 16.x.
3. **Confirm the seed data.** `Invoke-RestMethod http://localhost:8001/invoices`
   should list 20 invoices.
4. **Confirm both buckets exist.** `docker compose logs storage-init` should end
   with `Buckets: ['company-invoices', 'recoverability-backups']`.
5. **Register the application** on the Applications page, if it is not already.
6. **Create a manual backup** from the Backups page and watch the job stages
   advance on the Jobs page.
7. **Confirm the package.** On the backup detail page, check that
   `database.dump` has a non-zero size and a 64-character SHA-256, that every
   seeded invoice appears in the object inventory, and that the manifest and
   checksums render.
8. **Confirm manifest values match.** The manifest's `database.sha256` and
   `statistics.file_count` must equal the values shown in the backup metadata.
9. **Confirm writes resumed.** Create an order on the Demo company application
   page; it must succeed.
10. **Observe the write pause in action** (optional). While a backup runs, a
    `POST /orders` should return `503` with a `Retry-After` header.
11. **Confirm persistence across a restart.** `docker compose restart backend`,
    then reload the Backups page. The backup must still be listed with the same
    identifiers and sizes.
12. **Verify a scheduled backup.** Set a policy with a 5-minute interval, enable
    it, and wait. A new backup with `trigger_type: SCHEDULED` should appear
    without any manual action.
13. **Simulate a storage failure.** `docker compose stop seaweedfs`, trigger a
    backup, and confirm it ends `FAILED` with a real error message rather than
    appearing to succeed. Then `docker compose start seaweedfs`.
14. **Confirm recovery readiness starts honest.** Every backup must read
    `UNTESTED` until a verification run says otherwise.

Phase 3 adds the following. `scripts/verify_phase3.py` automates most of them;
the last four need manual steps.

15. **Confirm the recovery environment is up and separate.**
    `docker compose ps` should show `rlab-recovery-postgres` healthy and
    `rlab-recovery-seaweedfs` running, with no published host ports.
16. **Confirm the recovery roles exist.**
    `docker compose logs recovery-postgres` should end with
    `Recovery roles ready: recovery_restore (restricted), recovery_app (read-only).`
17. **Confirm pg_restore is present and matches.**
    `docker compose exec verifier pg_restore --version` should report 16.x.
18. **Run a verification.** Press **Verify** on a `COMPLETED` backup and watch
    the stages advance. It should end `PASSED`, with all five levels green.
19. **Confirm the evidence is real.** On the report, level 4 must show a
    non-zero item count, and level 5 must show invoice documents downloaded
    through the restored application.
20. **Confirm cleanup.** `cleanup_status` must be `COMPLETED`, and
    `docker compose exec recovery-postgres psql -U recovery_admin -c "\l"`
    must show no leftover `rlab_recovery_*` database.
21. **Confirm the verifier cannot write to the backup repository.** This must
    be refused with `AccessDenied`:

    ```powershell
    docker compose exec verifier python -c "import boto3, os; boto3.client('s3', endpoint_url=os.environ['BACKUP_S3_ENDPOINT_URL'], aws_access_key_id=os.environ['VERIFIER_S3_ACCESS_KEY'], aws_secret_access_key=os.environ['VERIFIER_S3_SECRET_KEY']).put_object(Bucket=os.environ['BACKUP_REPOSITORY_BUCKET'], Key='probe', Body=b'x')"
    ```

22. **Confirm the verifier has no production database credentials.** The
    verifier's environment should contain no `DEMO_POSTGRES_*` variable:

    ```powershell
    docker compose exec verifier printenv | Select-String "DEMO_POSTGRES"
    ```

23. **Confirm a lab outage reads as inconclusive, not failed.**
    `docker compose stop recovery-postgres`, queue a verification, and confirm
    the run ends `ERROR` with category `INFRA_RECOVERY_DATABASE_UNAVAILABLE`
    and the backup becomes `INCONCLUSIVE`. Then
    `docker compose start recovery-postgres`.
24. **Confirm restart recovery.** Restart the backend while a verification is
    running. The run must become `INTERRUPTED` and the backup `INCONCLUSIVE`,
    never `VERIFIED` or `VERIFICATION_FAILED`.

Phase 4 adds the following. `scripts/verify_phase4.py` automates most of them.

25. **Confirm research mode is off by default.** With `RESEARCH_MODE_ENABLED`
    unset, `GET /api/v1/research/status` must report
    `research_mode_enabled: false`, and every research mutation must return
    HTTP 409.
26. **Confirm the research profile starts separately.**
    `docker compose ps` must not list `research-postgres`, `research_app` or
    `research-runner` until `--profile research` is passed.
27. **Confirm the research runner holds no production credentials.**

    ```powershell
    docker compose exec research-runner printenv | Select-String "DEMO_POSTGRES|BACKUP_S3|BACKUP_REPOSITORY"
    ```

    This must print nothing.
28. **Confirm the research identity cannot see the repository bucket.**

    ```powershell
    docker compose exec research-runner python -c "import boto3, os; print(boto3.client('s3', endpoint_url=os.environ['RESEARCH_S3_ENDPOINT_URL'], aws_access_key_id=os.environ['RESEARCH_S3_ACCESS_KEY'], aws_secret_access_key=os.environ['RESEARCH_S3_SECRET_KEY']).list_objects_v2(Bucket='recoverability-backups'))"
    ```

    This must be refused with `AccessDenied`.
29. **Confirm the plan is reproducible.** Run
    `research.cli plan --config research/configs/smoke.json` twice and diff the
    output. It must be identical.
30. **Generate a smoke dataset.** `research.cli generate --config
    research/configs/smoke.json`, then confirm the run reaches `COMPLETED` with
    both PASSED and FAILED scenarios among its outcomes.
31. **Confirm the infrastructure scenario produced ERROR, not FAILED.** Its
    row must appear in `excluded_cases.csv` with reason
    `INFRASTRUCTURE_ERROR`.
32. **Confirm features precede labels.** In `provenance.jsonl`, every
    `feature_captured_at` must be earlier than its `verification_started_at`.
33. **Confirm the splits are group-disjoint.** In `split_manifest.json`, no
    `workload_group_id` may appear under two splits.
34. **Confirm the demonstration application is untouched.** Its invoice count
    and its existing backup records must be unchanged after a research run,
    and no object under `company-invoices` may have been modified.
35. **Confirm cleanup is scoped.** `research.cli cleanup --run-id RR-0001`
    must remove only objects under `research/fixtures/` and
    `research/faults/`, leaving every production package in place.
36. **Confirm the honest empty state.** Before any model exists,
    `GET /api/v1/ml/status` must report `prediction_available: false` and the
    exact sentence beginning "No trained operational model is available", and
    the Risk analysis page must show it instead of a percentage.
37. **Confirm training refuses a missing dataset.**
    `docker compose exec backend python -m app.ml.cli train --dataset-version
    nope` must exit non-zero with a validation error and create nothing.
38. **Train a model from the real dataset.**
    `docker compose exec backend python -m app.ml.cli train --dataset-version v1`
    must register a model with status `READY` and `is_active: false`.
39. **Confirm the comparison includes baselines.** The training report must
    score the majority-class and deterministic-rule baselines alongside the
    learned models, and must not have selected either.
40. **Confirm the test split was read once.** The report must carry separate
    validation and test metrics, and the selection rationale must name the
    validation metric.
41. **Activate deliberately.**
    `docker compose exec backend python -m app.ml.cli activate --model-id ML-0001`
    must succeed only after an explicit command, and `GET /api/v1/ml/status`
    must then report that model as active.
42. **Confirm a fixture model cannot be activated.** Train against a fixture
    dataset, then attempt activation. It must be refused with a message about
    executed backup and verification outcomes.
43. **Confirm the integrity check.** Append a byte to a registered model's
    `model.joblib`, then run
    `docker compose exec backend python -m app.ml.cli verify-artifact
    --model-id ML-0001`. It must fail, and prediction must report the model
    unavailable rather than loading the file.
44. **Predict for a real backup.** `POST /api/v1/backups/BK-0001/predict` must
    return a probability in [0, 1], a risk band, an uncertainty score and the
    caveat that the score is not a confidence interval.
45. **Confirm a prediction changes nothing.** The backup's `status` and
    `verification_status` must be identical before and after predicting, and
    a LOW prediction must not have marked it `VERIFIED`.
46. **Confirm predictions accumulate.** Predict twice and check
    `GET /api/v1/backups/BK-0001/predictions` lists both, newest first.
47. **Confirm the UI separates the two.** The backup detail page must show the
    predicted risk and the verification history as distinct sections.
48. **Run the Phase 5 acceptance script.** `python scripts/verify_phase5.py`
    must report every check passing.
49. **Confirm the scheduler thread starts.** `docker compose logs backend` must
    show `Background thread started` for `rlab-verification-scheduler`.
50. **Confirm automatic execution is off.** `GET /api/v1/scheduling/status` must
    report `automatic_execution_allowed: false`.
51. **Create real completed backups**, at least three, then confirm
    `GET /api/v1/scheduling/candidates` lists them as eligible with positive
    cost estimates and `NEVER_VERIFIED` reasons.
52. **Generate a fallback plan without a model.** On the Verification scheduler
    page, generate a plan with strategy UNCERTAINTY_AWARE. It must show
    `MODEL_UNAVAILABLE`, actual strategy RULE_BASED, no probabilities, and the
    estimated total at or below the budget.
53. **Approve and execute it.** The plan must become RUNNING; the Verification
    page must show `SCHEDULED` runs appearing one at a time.
54. **Confirm real outcomes and durations.** When the plan finishes, every
    executed item must link a verification run whose verdict matches the item,
    with a measured duration, and every reservation must be released.
55. **Confirm the single-run rule.** Start a manual verification, then execute
    a plan. The plan must wait (`waiting: verification ... is using the
    recovery environment`) rather than dispatch alongside it.
56. **Confirm restart handling.** Restart the backend while a plan item is
    verifying. The run must become INTERRUPTED (inconclusive), the plan
    INTERRUPTED with pending reservations kept, and `execute` must resume it.
57. **Confirm overrun reporting.** Generate a plan with a small budget and a
    low `minimum_estimated_test_cost_seconds` so the estimate undershoots; the
    report must show the measured overrun and skip later items with
    `INSUFFICIENT_EXECUTION_BUDGET`.
58. **Generate the research dataset and train and activate a model**
    (steps 30 and 38 to 41).
59. **Generate an ML-ranked plan.** It must show `ai_assisted: true`, the model
    version, probabilities and uncertainty per item, and explanations citing
    them.
60. **Run the Phase 6 acceptance script.** `python scripts/verify_phase6.py`
    (add `--expect-model` after step 58) must report every check passing.
61. **Run the offline comparison on held-out data** (Phase 7):
    `docker compose exec backend python -m app.scheduling.cli evaluate
    --dataset-version v1 --model-id ML-0001 --split test --evaluation-id
    eval-v1-test`.

## 15. Troubleshooting

Verification scheduling problems (model unavailable, no eligible candidates,
budget, stale predictions, interrupted plans, overruns, evaluation datasets)
are covered in [`docs/TROUBLESHOOTING.md`](TROUBLESHOOTING.md).

**`Sign in to continue using Docker Desktop`.** Your organization enforces
Docker Desktop sign-in. Open Docker Desktop, sign in with your company account,
then re-run `docker compose up --build -d`.

**A host port is already in use.** Change the relevant `*_HOST_PORT` value in
`.env` and run `docker compose up -d` again. Find the conflicting process with
`Get-NetTCPConnection -LocalPort 8000 | Select-Object OwningProcess`.

**Backup fails with "pg_dump executable ... was not found on PATH".** The
backend image installs `postgresql-client-16` from the PGDG repository. Rebuild
it with `docker compose build --no-cache backend` and confirm with
`docker compose exec backend pg_dump --version`.

**Backup fails with "server version mismatch".** `pg_dump` refuses to dump from
a server newer than itself. Keep the `postgresql-client-NN` version in
`backend/Dockerfile` aligned with the `postgres:NN` image in `compose.yaml`.

**Backup fails with "no internal coordination token is configured".**
`INTERNAL_API_TOKEN` is unset or empty in `.env`. The worker refuses to take an
uncoordinated backup rather than capture an inconsistent one.

**Backup fails with "application writes are already paused".** A previous run
left the pause engaged. It clears itself after `WRITE_PAUSE_LEASE_SECONDS`; to
check the current state from inside the network:

```powershell
docker compose exec backend python -c "from app.services.coordination import build_client; print(build_client().status())"
```

**Verification is refused with "the isolated recovery environment is
unavailable".** Check the recovery services and the worker:

```powershell
docker compose ps recovery-postgres recovery-seaweedfs verifier
curl.exe http://localhost:8000/api/v1/verifications/environment
```

This is reported as `ERROR` and leaves the backup `INCONCLUSIVE` by design.
The backup has not been proven bad.

**Verification ends `ERROR` with `INFRA_WORKER_UNAVAILABLE`.** The control
plane could not reach the worker. Confirm `VERIFIER_INTERNAL_TOKEN` is set to
the same value for both `backend` and `verifier` in `.env`, then
`docker compose logs verifier`. A worker started without a token logs
`No internal token configured; the worker will reject every request.` and
rejects everything with `401`.

**Verification fails at `RESTORING_DATABASE` with a `pg_restore` error.** If
this happens on a real backup, it is a genuine finding: the archive could not
be restored. If it happens on scenario B or C, it is expected, because those
fixtures use a placeholder archive rather than a real `pg_dump` file.

**Verification ends `FAILED` at level 4 while levels 1 to 3 passed.** This is
the system working. The archive and every object are intact, but the database
references a document the backup does not contain. Check the failed check's
detail for the specific invoice numbers.

**`docker compose build backend` fails with "COPY shared: not found".** The
backend and verifier images build from the **repository root**, not from their
own directories, so they can include `shared/`. Run `docker compose build`
from the repository root rather than invoking `docker build` inside
`backend/`.

**A `rlab_recovery_*` database or `rlab-recovery-*` bucket is left behind.**
Cleanup failed, which is recorded in `cleanup_status` and `cleanup_error` and
does not change the verdict. Remove it by hand:

```powershell
docker compose exec recovery-postgres psql -U recovery_admin -c "\l"
docker compose exec recovery-postgres psql -U recovery_admin -c "DROP DATABASE rlab_recovery_xxxxx"
```

**Backup fails with "the application rejected the internal coordination
token".** The backend and demo app have different tokens. Both read the same
`INTERNAL_API_TOKEN`; restart both after changing it.

**Backup fails with an access-denied error on the repository bucket.** The
scoped `backup_repository` identity in `infra/seaweedfs/s3_config.json.template`
uses per-bucket actions. If your SeaweedFS build does not support them, widen
that identity's `actions` to `["Read", "Write", "List", "Tagging"]` and restart
`seaweedfs`. The trade-off is that the backup identity is then no longer
read-only on the source bucket.

**Backup stays `QUEUED` forever.** The worker is not running. Check
`BACKUP_WORKER_ENABLED` in `.env` and look for `Background thread started` in
`docker compose logs backend`.

**A backup shows `FAILED` after a restart.** That is intended. A backup
interrupted mid-capture produced an incomplete package, so it is failed
explicitly rather than left looking as though it might be usable.

**Deleting an application returns `409`.** The registration still owns backup
records, and removing it would drop that inventory. Nothing is deleted by the
refusal. This is the only Phase 1 behaviour Phase 2 changed.

**Frontend shows "Cannot reach http://localhost:8000".** The backend container
is not running, or `VITE_API_BASE_URL` changed after the image was built. The
frontend bakes those URLs in at build time, so rebuild it:
`docker compose up --build -d frontend`.

**CORS errors in the browser console.** Add the origin you are using to
`CORS_ALLOW_ORIGINS` in `.env` and restart the backend.

**`pnpm install` fails with `UNKNOWN` errors on Windows.** Your environment may
block symlink creation. Add `node-linker=hoisted` to `frontend/.npmrc` as a
local workaround; do not commit it.

**Connection test reports `unhealthy`.** This is a real result, not a UI bug.
Check the detail column, which shows the sanitized driver error, and confirm
the service is up with `docker compose ps`.

**Reset the demo data only** (destructive, demo database only; do not run this
if you need the existing data):
`docker compose exec postgres psql -U invoice_app -d invoicedb -c "TRUNCATE invoices, orders, customers RESTART IDENTITY CASCADE;"`
then re-run the seed command.

## 16. Stopping and restarting without losing data

```powershell
# Stop containers, keep all data
docker compose stop

# Start them again
docker compose start

# Remove containers and the network, keep the named volumes (data survives)
docker compose down

# Bring everything back
docker compose up -d
```

`docker compose down` **keeps** `postgres_data`, `seaweedfs_data`,
`control_plane_data` and `backup_work`, so application registrations, orders,
stored PDFs, backup metadata and backup packages all survive. Only
`docker compose down -v` deletes them. That command is destructive and is never
needed for normal use.

On every start the backend clears its temporary capture workspace and marks any
job or backup left mid-flight by the previous process as `INTERRUPTED` or
`FAILED`, so nothing interrupted is ever reported as complete.

## 17. Repository layout

```text
RecoverabilityLab/
├── PROJECT_CONTEXT.md        # Project contract and seven-phase roadmap
├── README.md
├── compose.yaml              # Full local lab stack
├── .env.example              # Documented development configuration
├── shared/rlab_shared/       # Manifest and checksum formats, imported by both
│                             # the control plane and the verification worker,
│                             # so one backup format has one implementation
├── backend/                  # Control plane (FastAPI + SQLite + backup engine)
│   ├── app/
│   │   ├── api/              # applications, system, backups/jobs, verifications
│   │   ├── models/           # Application, Backup, BackupPolicy, Job, JobLog,
│   │   │                     # VerificationRun, VerificationCheck
│   │   ├── schemas/
│   │   ├── scenarios.py      # Demonstration scenarios A-D
│   │   └── services/         # pg_backup, object_backup, manifest, repository,
│   │                         # coordination, jobs, backups, worker,
│   │                         # verification, verifier_client
│   │   └── research/         # schema, features, labeling, leakage, splitting,
│   │                         # quality, export, fixtures, inspection, service
│   │   └── ml/               # dataset, preprocessing, training, calibration,
│   │                         # uncertainty, evaluation, explainability,
│   │                         # registry, inference, service, cli, configs
│   │   └── scheduling/       # candidates, policy, cost_estimation, scoring,
│   │                         # algorithms, explanations, planning, execution,
│   │                         # evaluation, service, cli
│   ├── alembic/              # Control plane migrations (0001-0006)
│   └── tests/
├── verifier/                 # Verification worker (isolated recovery + validation)
│   ├── app/                  # integrity, pg_restore, object_restore, validation,
│   │                         # restored_app, orchestrator, safety, registry
│   └── tests/
├── research/                 # Research dataset generator (Phase 4)
│   ├── cli.py                # validate-config, plan, generate, status, resume,
│   │                         # export, split, validate, cleanup
│   ├── configs/              # smoke.json (16 scenarios), pilot.json (120)
│   ├── workload.py           # Deterministic synthetic workload generation
│   ├── faults.py             # Controlled fault injection, research-scoped
│   ├── safety.py             # Positive ownership assertions and log redaction
│   └── tests/
├── demo_app/                 # Demonstration invoice workload
│   ├── app/                  # including write_gate.py and internal_api.py
│   ├── seed/                 # Idempotent synthetic seed data
│   └── tests/
├── frontend/                 # React + Vite + TypeScript operations console
│   └── src/{api,components,pages}
├── infra/                    # SeaweedFS S3 config, bucket initialiser, and the
│                             # recovery PostgreSQL and recovery SeaweedFS setup
├── scripts/
│   ├── verify_phase1.py
│   ├── verify_phase2.py
│   ├── verify_phase3.py
│   ├── verify_phase4.py
│   ├── verify_phase5.py
│   ├── verify_phase6.py
│   └── scenarios.py          # Launcher for demonstration scenarios A-D
└── docs/                     # progress, architecture, setup, connections,
                              # dataset, ml, scheduling, testing, troubleshooting
```

## 18. Research dataset generation (Phase 4)

Phase 4 adds a framework that generates a labelled dataset for the project's
research question:

> Can machine learning and uncertainty-aware verification scheduling identify
> more unrecoverable backups within a limited verification budget than
> conventional test-selection strategies?

One row is one backup, described as it looked **before** anyone tried to
restore it, paired with what actually happened when the Phase 3 verification
worker did. [`docs/DATASET.md`](DATASET.md) is the full reference.

### Starting the research profile

The research services do not start unless you ask for them:

```powershell
# PowerShell
docker compose --profile research up --build -d
```

```bash
# Bash
docker compose --profile research up --build -d
```

Research mode is **off by default**. Set `RESEARCH_MODE_ENABLED=true` and a
value for `RESEARCH_INTERNAL_TOKEN` in `.env` first, or every research
endpoint will refuse with HTTP 409.

### Generating a dataset

```bash
# Offline: no database, no storage, no side effects
docker compose exec research-runner python -m research.cli validate-config \
    --config research/configs/smoke.json
docker compose exec research-runner python -m research.cli plan \
    --config research/configs/smoke.json

# Real workloads, real backups, real verifications
docker compose exec research-runner python -m research.cli generate \
    --config research/configs/smoke.json

docker compose exec research-runner python -m research.cli export \
    --dataset-version v1 --run-id RR-0001
docker compose exec research-runner python -m research.cli validate \
    --dataset-version v1
```

PowerShell uses a backtick, not a backslash, for line continuation.

### What makes the dataset defensible

- **Labels come from real outcomes.** An expected outcome is an assertion
  about an injected fault, never a label. When the two disagree, both are
  kept and the quality report counts the mismatch.
- **ERROR is not FAILED.** A verification that could not run says nothing
  about the backup it was testing, so it is excluded rather than recorded as
  a failure.
- **Features precede their label.** The snapshot is captured in the same call
  that requests the verification, and labelling re-checks the timestamps.
- **History never looks forward.** Historical features count only events that
  finished before the snapshot, and a backup's own verification is always
  excluded. A missing history is null, not zero.
- **Splits are group-aware.** Scenarios sharing a workload lineage share a
  `workload_group_id` and are assigned to a split whole.
- **The export refuses to leak.** A forbidden column, an identifier used as a
  feature, or a group spanning two splits raises rather than warns.
- **Unusual does not mean broken.** The generator deliberately produces
  healthy backups with alarming metadata and faulty backups that look
  entirely ordinary.

### What Phase 4 deliberately does not do

- It trains no model and makes no prediction.
- It does not resample or rebalance. Any oversampling belongs inside the
  training split, after the split.
- It does not touch the demonstration application's data or its existing
  backups.
- It fabricates no data. With no run executed, the Research page shows an
  honest empty state naming the command that would produce one.

## 19. Risk prediction (Phase 5)

Phase 5 estimates the probability that a completed backup would fail to
restore, from metadata available **before** any restore is attempted. It is
the "which backups are worth testing first?" half of the research question.
[`docs/ML.md`](ML.md) is the full reference.

### What it produces

For one backup: a calibrated probability, a risk band, an uncertainty score,
input-quality flags, and a short list of observations about the backup's
metadata. All of it is written to `ml_predictions` and none of it touches the
backup itself.

### The three claims it is careful not to make

| Not a claim | Why it matters |
|---|---|
| A prediction is **not a verification** | A LOW estimate never marks a backup VERIFIED. The only way to know a backup restores is to restore it. |
| Uncertainty is **not a confidence interval** | It measures how much models fitted on resampled workload groups disagree. Models trained on similar data agree for reasons unrelated to being right. |
| Importance is **not causation** | It describes what the fitted model leans on, not what makes a restore fail. |

### Pipeline

Load and validate the Phase 4 export, build frames from the training split
only, preprocess, fit logistic regression and a random forest alongside a
majority-class baseline and the deterministic rule baseline, select on
**average precision** on validation (never accuracy, since failures are the
minority class), calibrate on validation with the base model frozen, fit a
group-bootstrap uncertainty ensemble, then read the held-out test split
**exactly once**.

### Training and activation

```bash
docker compose exec backend python -m app.ml.cli dataset --version v1
docker compose exec backend python -m app.ml.cli train --dataset-version v1
docker compose exec backend python -m app.ml.cli evaluate --model-id ML-0001
docker compose exec backend python -m app.ml.cli activate --model-id ML-0001
```

```powershell
docker compose exec backend python -m app.ml.cli dataset --version v1
docker compose exec backend python -m app.ml.cli train --dataset-version v1
docker compose exec backend python -m app.ml.cli evaluate --model-id ML-0001
docker compose exec backend python -m app.ml.cli activate --model-id ML-0001
```

Training registers a model as READY, never ACTIVE. Activation is a separate,
deliberate act, and it is refused for a model trained on test fixtures, for a
feature-schema mismatch, or for an artifact whose checksum no longer matches.

### What it will not do

- It will not train without a valid dataset. A missing, empty, incompatible
  or too-small dataset ends the command with the reason. Nothing is
  substituted.
- It will not invent a probability. When a prediction cannot be made the
  response carries a status, a reason and a null probability, and the UI
  shows the sentence rather than a figure.
- It will not replace a calibrated probability with the ensemble mean.
- It will not activate a model because it scored well.
- It will not load a model artifact from anywhere but the configured models
  directory, and not before re-checking its SHA-256. Joblib executes code on
  load.
- It will not fail a backup job. If a prediction is ever taken as a side
  effect of a workflow, every failure is swallowed and logged.

### Current state

**No model has been trained on research data, and none has been activated.**
With no active model the Risk analysis page and every backup's risk panel show:

> No trained operational model is available. Generate a validated research
> dataset and train a model before enabling risk prediction.

That is the honest state of the project, not a bug.

## 20. Intelligent verification scheduling (Phase 6)

Phase 6 decides **which completed backups deserve an actual restore test**
within a limited verification budget, runs the selected ones through the
Phase 3 recovery worker, and records what really happened.
[`docs/SCHEDULING.md`](SCHEDULING.md) is the full reference.

### Overview

```text
verification policy ──▶ candidate discovery ──▶ predictions (or explicit fallback)
        │                      │                         │
        ▼                      ▼                         ▼
   budget, limits      eligibility + reasons    cost estimates, urgency, dependency
                                   │
                                   ▼
          rank (one of six strategies) ──▶ budget-constrained selection
                                   │
                                   ▼
        DRAFT plan ──approve──▶ reserved ──execute──▶ one verification at a time
                                                       through the existing worker
```

The proposed strategy, UNCERTAINTY_AWARE, ranks by

```text
utility  = w_risk * p * criticality + w_unc * uncertainty
           + w_dep * dependency + w_urg * urgency
priority = utility / estimated_cost_seconds
```

This is the project's research hypothesis, not a proven optimum. RANDOM,
NEWEST_FIRST, PERIODIC, RULE_BASED and RISK_ONLY are implemented behind the
same interface as baselines.

### Configuring a verification policy

Verification policies are separate from backup policies. They are created
**disabled** and in **MANUAL_APPROVAL** mode. On the **Verification scheduler**
page choose *New policy*, or:

```powershell
$policy = @{
  name                        = "nightly-verification"
  scheduling_strategy         = "UNCERTAINTY_AWARE"
  fallback_strategy           = "RULE_BASED"
  verification_budget_seconds = 3600
  maximum_tests_per_plan      = 3
  schedule_interval_minutes   = 1440
} | ConvertTo-Json
Invoke-RestMethod -Method Post -ContentType 'application/json' -Body $policy `
  -Uri http://localhost:8000/api/v1/verification-policies
```

Set `enabled = $true` to let the scheduler generate a plan every interval.
AUTOMATIC execution additionally needs `SCHEDULING_AUTOMATIC_EXECUTION_ALLOWED=true`
in `.env`; until then generated plans wait as DRAFTs for approval.

### Generating, approving and executing a plan

```powershell
# Preview: a DRAFT plan that reserves and dispatches nothing
$plan = Invoke-RestMethod -Method Post -ContentType 'application/json' `
  -Body '{"policy_id": "VPOL-0001"}' -Uri http://localhost:8000/api/v1/scheduling/plans
$plan | Select-Object plan_id, requested_strategy, actual_strategy, model_status, `
  selected_count, estimated_used_seconds, budget_seconds

# Review every decision and its explanation
Invoke-RestMethod "http://localhost:8000/api/v1/scheduling/plans/$($plan.plan_id)/items"

# Approve (reserves the selected backups), then execute (202)
Invoke-RestMethod -Method Post "http://localhost:8000/api/v1/scheduling/plans/$($plan.plan_id)/approve"
Invoke-RestMethod -Method Post "http://localhost:8000/api/v1/scheduling/plans/$($plan.plan_id)/execute"

# Follow planned versus actual cost and outcomes
Invoke-RestMethod "http://localhost:8000/api/v1/scheduling/plans/$($plan.plan_id)/report"
```

The same is available from the console's **Verification scheduler** page and
from `python -m app.scheduling.cli` inside the backend container.

### Fallback behaviour

No operational model exists yet. A plan that requests RISK_ONLY or
UNCERTAINTY_AWARE therefore reports `MODEL_UNAVAILABLE`, records the requested
and the actual strategy (the policy's `fallback_strategy`, RULE_BASED by
default) and why, stores no probabilities, and is shown as *not
AI-generated*. It is still a valid budget-constrained plan.

### What it guarantees, and what it does not

- The sum of selected **estimated** costs never exceeds the budget.
- A new verification starts only if its estimate fits the remaining
  **measured** budget, but a running verification is never killed to honour an
  estimate. **Overruns are possible and are reported.**
- A selected backup is a reason to test, not evidence of corruption. A
  deferred backup is not evidence of health.
- Nothing in the scheduler changes a backup's verification status; only an
  executed verification does.

### Current state

Implemented and tested without Docker. **No plan has executed against a live
stack, no ML-ranked plan has run, and no scheduling experiment has been
conducted.** The Research evaluation section of the scheduler page shows an
empty state until a real evaluation report exists.

## 21. Scope and safety notes

- This stack is for a **trusted local development machine only**. It has no
  authentication and is not hardened for deployment.
- All data is **synthetic**. Customer names, emails, addresses and amounts are
  fictional.
- Deleting an application registration removes only control plane
  configuration. RecoverabilityLab never deletes a company's database or files,
  and it never deletes stored backup packages.
- The backup identity is read-only on the source bucket, so the backup engine
  cannot modify or delete the company's production objects.
- Verification restores only into the isolated recovery environment. The
  verification worker has no production database credentials and no production
  storage credentials, and its repository identity is read and list only, so it
  cannot modify a completed backup package.
- Verification is **read-only against the restored data**. Only `GET` endpoints
  are exercised; no order is created, no document is generated, and no email,
  payment request or webhook is sent.
- Nothing from a backup is ever executed. The application used in level 5 is
  the verifier image's own copy of the demo application source; the backup
  supplies data only, and no restored file or document macro is run.
- No service mounts the Docker socket, and no container runs privileged.
  Verification does not create, start or stop containers.
- A `VERIFIED` result is a claim about one backup at one moment, under one set
  of checks. It is evidence of recoverability, not a guarantee of it.
- Research mode is off by default. With it off, no research connection is
  registered, no fault can be injected and no dataset can be generated,
  whatever an API caller asks for.
- The research framework operates only on synthetic, disposable data in its
  own database and its own bucket. Positive ownership assertions, not a
  blocklist, decide whether a destructive operation may proceed.
- Controlled schema damage comes from a fixed statement table keyed by
  severity. Nothing caller-supplied is interpolated into SQL, and there is no
  arbitrary shell execution anywhere in the research path.
- No ransomware, executable or macro content is produced. The invalid-PDF
  scenario writes inert text behind a PDF header.
- Generated datasets are not committed. They are reproducible from a
  configuration and a seed, both of which are.
- A risk prediction never changes a backup's verification status. Migration
  `0005` adds no column to `backups`, so there is nowhere for one to write.
- Model artifacts load only from the configured models directory, after the
  resolved path is confirmed inside it and the recorded SHA-256 re-verified.
  A joblib file executes code when it is deserialised, so a tampered or
  foreign artifact is refused rather than loaded and then questioned.
- There is no model upload and no training endpoint. A model is addressed by
  its registered identifier; no request shape accepts a path.
- A model trained on unit-test fixtures can never be activated. The flag
  travels from the dataset to the model's origin, and activation refuses it.
- Trained artifacts are not committed. They are reproducible from a dataset
  plus a seeded training configuration, and the configuration is committed.
- The verification scheduler dispatches only through the existing Phase 3
  verification path, into the isolated recovery environment. It never
  performs a production recovery and never enables research fault injection.
  Disposable research fixtures are always excluded from operational plans,
  and research workload backups are excluded unless a policy explicitly
  includes them with research mode on.
- Automatic execution is off by default and needs both a policy setting and a
  deployment switch.
