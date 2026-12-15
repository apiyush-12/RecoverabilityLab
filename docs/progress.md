# RecoverabilityLab—implementation progress

| Phase | Title | Status |
|---|---|---|
| 1 | Foundation and demo application | **Code complete—partially verified (Docker blocked)** |
| 2 | Real backup engine and backup inventory | **Code complete—static and unit checks pass, runtime verification pending** |
| 3 | Isolated restore and application-level verification | **Code complete—static and unit checks pass, runtime verification pending** |
| 4 | Research dataset generation and controlled failure scenarios | **Code complete—static and unit checks pass, runtime verification pending** |
| 5 | ML risk prediction and uncertainty | **Code complete—static, unit and fixture pipeline checks pass, runtime verification and model training pending** |
| 6 | Intelligent verification scheduling | **Code complete—static, unit, integration-with-test-double and fixture-evaluation checks pass, runtime verification and experiments pending** |
| 7 | Final product completion, modern console, integration readiness, research preparation | **Implemented (7A-7D); runtime validation (7E) prepared, not executed** |

Last updated: 2026-12-15.

> **Docker has never been executed against this repository.** Phase 1 was
> blocked by an enforced Docker Desktop sign-in; Phases 2 and 3 were explicitly
> instructed not to run Docker. Every runtime claim below is marked as pending.
>
> This matters more in Phases 3 and 4 than anywhere else. A verification
> system that has never verified anything is exactly the kind of untested
> recovery capability this project was built to study, and saying otherwise
> here would undermine the point of the work.
>
> **No research dataset exists.** Phase 4 delivers the generation framework.
> Every label in a research dataset comes from an executed backup and an
> executed recovery verification, so the data cannot be produced until the
> infrastructure runs.
>
> **No model has been trained on research data, and none has been
> activated.** Phase 5 delivers the pipeline. It has been run end to end on
> synthetic fixtures, which is how it is known to work at all, and those
> fixtures produce models the registry refuses to activate. There is no
> performance result anywhere in this repository.
>
> **No verification plan has executed against a live stack, and no
> scheduling experiment has been run.** Phase 6 delivers the scheduler, its
> baselines and the evaluation harness. Every real plan today would use the
> explicit non-ML fallback, because no operational model exists.

---

## Phase 1—foundation and demo application

### Completed features

**Feature 1—Docker infrastructure (`compose.yaml`, `infra/`)**

- Six Compose services on a dedicated bridge network `rlab`: `postgres`,
  `seaweedfs`, `storage-init`, `demo_app`, `backend`, `frontend`.
- Persistent named volumes, health checks on `postgres`, `demo_app` and
  `backend`, and `depends_on` conditions enforcing startup order.
- `storage-init` is a one-shot idempotent job.
- All published ports bind to `127.0.0.1` only.
- Pinned image tags throughout; no `latest`.

**Feature 2—demonstration company application (`demo_app/`)**

- Separate FastAPI service sharing no code or database with the control plane.
- PostgreSQL schema: `customers`, `orders`, `invoices` with primary keys,
  foreign keys, unique and check constraints, indexes, and `NUMERIC(12,2)` money.
- Genuine ReportLab PDFs in the `company-invoices` bucket.
- Idempotent seeding of 10 customers, 20 orders, 20 invoices and 20 PDFs.
- All eight required endpoints.

**Feature 3—RecoverabilityLab control plane (`backend/`)**

- FastAPI service with a SQLite metadata database (WAL, foreign keys, busy
  timeout) under Alembic.
- Application registration storing only non-secret connection *references*.
- All nine required endpoints, plus `GET /applications/connection-options`.
- Connection tests perform a real `SELECT 1` and a real authorized bucket access.

**Feature 4—infrastructure health monitoring**

- `GET /api/v1/system/status` reports all five services from actual probes,
  with latency and a sanitized detail string.

**Feature 5—basic functional React frontend (`frontend/`)**

- React 18 + Vite 6 + TypeScript 5.7, plain CSS, pnpm only.
- Sidebar plus table-based pages, real endpoints behind every action.

**Feature 6—logging and configuration**

- JSON-line structured logging with credential redaction in both services.
- All configuration environment-driven; `.env.example` documents every variable.

### Phase 1 verification results

Executed 2026-12-12 on Windows 11, Python 3.13.14, Node 24.18, pnpm 9.15.2.

| Check | Result |
|---|---|
| Control plane tests | **16 passed** |
| Frontend production build | **Passed** |
| PDF generation produces a genuine readable PDF | **Passed** (2,644-byte `%PDF-1.4`; `pypdf` extracted the invoice number, customer name, status and amount) |
| Alembic `upgrade head` and `check` | **Passed** |
| Compose file validity | **Passed** |

### Phase 1 pending runtime verification

Blocked by `Sign in to continue using Docker Desktop. Membership in the
[autodesk] organization is required.` Run `python scripts/verify_phase1.py`
after signing in. Unverified: stack startup, live PostgreSQL and object storage
access, seeding, PDF download round-trip, order creation, restart persistence,
live connection tests, and frontend-to-API integration.

---

## Phase 2—real backup engine and backup inventory

### Completed features

**Feature 1—backup repository (`backend/app/services/repository.py`, `infra/`)**

- Dedicated `recoverability-backups` bucket, separate from `company-invoices`,
  created idempotently by `storage-init`.
- Package layout `applications/{application_id}/{backup_id}/` holding
  `database.dump`, `objects/<original key>`, `checksums.json` and
  `manifest.json`.
- Original source object keys are preserved inside `objects/`.
- `assert_prefix_unused` refuses to write into an occupied prefix, so an
  existing recovery point can never be overwritten.
- A second SeaweedFS identity, `backup_repository`, holds the repository
  credentials: read-only on the source bucket, read/write on the repository
  bucket. The backup engine therefore cannot modify or delete production
  objects at the credential level.
- Repository credentials are server-side only and never reach the frontend.

**Feature 2—backup data models (`backend/app/models/backup.py`)**

- `Backup`, `BackupPolicy`, `Job`, `JobLog`, with `app/models/enums.py` holding
  the status vocabularies.
- Backup lifecycle `QUEUED → RUNNING → COMPLETED | FAILED`, with
  `verification_status` kept strictly separate and constrained to `UNTESTED`.
- A database `CHECK` constraint enforces `verification_status IN ('UNTESTED')`,
  so nothing can be marked verified before Phase 3 exists.

**Feature 3—PostgreSQL backup engine (`backend/app/services/pg_backup.py`)**

- `pg_dump --format=custom --no-owner --no-acl --no-password`, built as an
  argument list and run with `shell=False` and a configurable timeout.
- Password passed through `PGPASSWORD`, never on the command line.
- Non-zero exits, timeouts, missing binaries, and "success with no archive" are
  all distinct failures. Partial archives are deleted.
- stderr is sanitized (password replaced, URL-embedded credentials stripped,
  truncated) before logging or surfacing.
- Archive size and SHA-256 computed from the file on disk.

**Feature 4—object storage backup engine (`backend/app/services/object_backup.py`)**

- Paginated listing, each object streamed to a temporary file, hashed, uploaded,
  then the temp file removed.
- SHA-256 computed from the actual bytes; ETags are never used.
- Arbitrary binary content, nested keys and empty buckets all handled.
- Any object that fails to copy raises, so a backup cannot report success while
  objects are missing.

**Feature 5—coordinated workflow (`backend/app/services/backups.py`, `demo_app/app/write_gate.py`)**

- The demo application's `WriteGate` genuinely blocks mutations: `POST /orders`
  returns `503` with `Retry-After` while paused.
- `pause()` engages the gate, then waits for already-running writes to finish,
  with a bounded drain timeout; a drain timeout releases the gate rather than
  leaving it stuck.
- Every pause carries a lease, so a crashed worker cannot leave the application
  permanently read-only.
- Resume is token-guarded and idempotent, and runs in a `finally` path.
- Reads remain available throughout.
- Overlapping backups are prevented twice: durably by the "no active backup for
  this application" database check, and in-process by a per-application lock.

**Feature 6—manifest and checksums (`backend/app/services/manifest.py`)**

- `manifest.json` with real captured values, UTC `...Z` timestamps, per-object
  SHA-256 digests and statistics.
- `checksums.json` listing every artifact.
- `validate_manifest` enforces structure, digest format, positive archive size
  and `file_count` consistency, and rejects any credential-like field.
- The manifest is uploaded last, after every other artifact.

**Feature 7—backup metadata collection**

- Sizes, file count, duration, warning count, timestamps, database type, backup
  method, consistency mode, criticality, schema version and server version.
- Size and file-count deltas against the previous completed backup, stored as
  `NULL` when no previous backup exists. Never a misleading zero.
- `collect_ml_metadata` returns measurements only. No failure probability,
  uncertainty score, verification result or training label is produced.

**Feature 8—job management (`backend/app/services/jobs.py`, `worker.py`)**

- `POST .../backups` creates durable records and returns `202` immediately.
- A single in-process worker claims jobs with a conditional `UPDATE`, so a job
  can be claimed exactly once.
- Timestamped, severity-tagged logs for every stage.
- On startup, jobs left `RUNNING` by a previous process become `INTERRUPTED`
  and their backups become `FAILED` with an explanatory message.
- Failures release the write pause, release the lock, and delete the temporary
  working directory.

**Feature 9—scheduling and policies**

- Per-application policy persisted in SQLite, with validation floors.
- A single scheduler owner checks for due policies and skips any application
  with an active backup or job, preventing duplicate or overlapping work across
  restarts.
- The interval runs from the last *attempt*, so a failing backup does not
  hot-loop.
- Retention is stored and displayed only; no destructive cleanup.

**Feature 10—backend APIs (`backend/app/api/backups.py`)**

All eleven Phase 2 endpoints, Pydantic-validated, with `202` for accepted
backups, `409` for conflicts, `422` for invalid filters and policy values, and
`404` for unknown resources.

**Feature 11—frontend integration**

- **Backups** page: application selector, create-backup control, status filter
  tabs, history table (ID, application, type, status, verification, size, file
  count, created, duration), and the backup policy form.
- **Backup detail** page: metadata, database archive row, object inventory,
  checksums, raw manifest toggle, job logs and error details, with the
  `UNTESTED` verification status called out explicitly.
- **Jobs** page: state filter tabs, job table with current stage, and
  timestamped logs.
- **Overview** page: real backup statistics (total, completed, failed, running
  jobs, stored size, latest backup).
- Polling every 3 seconds, only while a job or backup is actually active.
- No mock data, no fake progress bars, no restore controls.

### Implementation decisions

1. **An in-process worker thread, not APScheduler or a broker.** Durable state
   lives in SQLite, so the thread holds nothing that matters. This avoids a
   dependency and keeps "one backup at a time per application" trivially true.
   If Phase 3 needs out-of-process isolation, the job table already supports it
   through `worker_id` and conditional claiming.

2. **Two independent concurrency guards.** The database check survives restarts
   but races within a process; the in-memory lock closes that window but dies
   with the process. Together they cover both.

3. **The manifest is uploaded last and is the completeness marker.** This is why
   `GET /backups/{id}/manifest` returns `404` with an explanatory message for a
   non-completed backup rather than an empty document.

4. **Backup IDs are sequential (`BK-0001`)** rather than UUIDs, for readability.
   Allocation retries on an integrity error, and the
   `(repository_bucket, repository_prefix)` unique constraint is the backstop.

5. **Scoped repository credentials.** A separate SeaweedFS identity enforces
   read-only access to the source bucket, so "do not modify production objects"
   is a credential property, not only a code property. **This is the single
   highest-risk untested choice**: if a SeaweedFS build rejects per-bucket
   actions, every backup fails at the object stage. The README documents the
   fallback.

6. **The write pause refuses to degrade.** With no `INTERNAL_API_TOKEN`
   configured, the worker fails the backup rather than silently taking an
   uncoordinated one.

7. **Deleting an application that owns backups now returns `409`.** This is the
   one Phase 1 behaviour change. Cascading would have silently dropped the
   backup inventory; the alternative, orphaned rows, is worse. Nothing is
   deleted by the refusal, and deleting an application with no backups still
   returns `204` as before.

8. **A separate `backup_work` volume** keeps large temporary transfers off the
   volume holding the SQLite control plane database.

9. **Schema version is derived, not invented.** The demo app has no migration
   table, so `application_schema_version` is a digest of its table list, or
   `NULL`. No version number is fabricated.

### Database migrations

| Revision | Contents |
|---|---|
| `0001` | `applications` |
| `0002` | `backups`, `backup_policies`, `jobs`, `job_logs`, with indexes and check constraints |

`alembic check` reports no drift between the models and `0002`.

### Docker configuration changes

- `backend/Dockerfile`: installs `postgresql-client-16` from the PGDG apt
  repository so `pg_dump` matches the `postgres:16.6-alpine` server.
- `backend/entrypoint.sh`: prints the `pg_dump` version, clears the temporary
  capture workspace, then runs migrations.
- `compose.yaml`: backup repository and coordination environment variables on
  `backend`; `INTERNAL_API_TOKEN` on `demo_app`; backup identity credentials and
  bucket names on `seaweedfs`; `BACKUP_S3_BUCKET` on `storage-init`; a new
  `backup_work` volume; and `backend` now depends on `demo_app`.
- `infra/seaweedfs/s3_config.json.template` and `entrypoint.sh`: second scoped
  identity.
- `infra/storage_init.py`: creates both buckets idempotently.
- `.env.example`: twelve new documented variables.

### Phase 2 verification results

Executed 2026-12-12 on Windows 11, Python 3.13.14, Node 24.18, pnpm 9.15.2.
**No Docker command was run.**

| Check | Command | Result |
|---|---|---|
| Control plane test suite | `pytest` in `backend/` | **145 passed** (16 from Phase 1, 129 new) |
| Demo application unit tests | `pytest` in `demo_app/` | **24 passed, 10 skipped** (the skips are the Docker-dependent Phase 1 integration tests) |
| Alembic `upgrade head` to `0002` | `alembic upgrade head` | **Passed** |
| Model/migration drift | `alembic check` | **Passed**, no new upgrade operations |
| Frontend production build | `pnpm run build` | **Passed**, `tsc -b` + `vite build`, 45 modules, 208 kB JS |
| Compose YAML parse | PyYAML `safe_load` | **Passed**, 6 services, 4 volumes |
| Env coverage | script | **Passed**, every `${VAR}` in `compose.yaml` is documented in `.env.example` |
| Route enumeration | FastAPI app import | **Passed**, 21 routes: Phase 1's 10 plus Phase 2's 11 |

What the 129 new backend tests cover:

- **Checksums and paths (12).** Known-answer SHA-256 vectors, chunk-boundary
  equivalence, binary content, and package path generation including nested and
  leading-slash keys.
- **Manifest (27).** Real value propagation, UTC `Z` timestamps, package-relative
  object keys, and rejection of missing keys, wrong manifest version, non-UTC
  timestamps, malformed digests, an MD5-shaped ETag passed off as a SHA-256,
  zero-size archives, `file_count` mismatches and credential-like fields.
- **pg_dump (12).** Argument-list construction, custom format flags, absence of
  the password from argv, `PGPASSWORD` use, shell metacharacters staying inert,
  `shell=False`, timeout propagation, and failure paths including password
  redaction and partial-archive cleanup.
- **Object backup (10).** Multi-page pagination, digests from real bytes,
  preserved keys, arbitrary binary content, empty buckets, a single failed
  object failing the whole backup, source immutability, and temp-file cleanup.
- **Workflow (23).** Full lifecycle to `COMPLETED`, manifest-uploaded-last
  ordering, stored manifest validity, pause/resume pairing, every stage logged,
  working-directory cleanup, comparison metadata (absent on the first backup,
  real on the second), ML metadata containing no predictions, and failure paths
  for database, object, coordination and prefix-collision errors, each
  confirming `FAILED` status, no manifest, resumed writes and cleaned temp dirs.
- **Policies and scheduler (21).** Upsert without duplication, API round trip,
  six invalid-value rejections, due/not-due selection, failures counting as
  attempts, active backups and jobs suppressing scheduling, claim-once
  semantics, and restart recovery marking jobs `INTERRUPTED`.
- **API (24).** `202` with identifiers, non-blocking creation, `409` on overlap,
  filters, statistics, job and log endpoints, preserved Phase 1 endpoints, the
  new `409` on deleting an application with backups, and an assertion that no
  response body contains a configured credential.

The 15 write-gate tests cover pause blocking writes, token-guarded and
idempotent resume, rejection of a second pause, waiting for a real in-flight
write on another thread, drain timeout releasing the gate, lease expiry
restoring writes (both by forcing the clock and by a real 1-second lease),
lease capping, in-flight accounting under concurrency, and counter release when
a write raises. The 9 internal-API tests cover token enforcement, the pause and
resume round trip, `409` paths, validation, and schema hiding.

### Pending runtime verification

Nothing below has been executed. `scripts/verify_phase2.py` automates most of
it; README section 13 lists the manual steps.

1. Compose services start and become healthy.
2. `pg_dump` is present in the backend image and its major version matches the
   server. **The PGDG apt install has never been built.**
3. Both buckets are created by `storage-init`.
4. **The scoped `backup_repository` SeaweedFS identity is accepted and grants
   the intended access.** Highest-risk item; see decision 5.
5. A manual backup runs end to end against real PostgreSQL and SeaweedFS.
6. `database.dump` is a valid `pg_restore`-readable custom-format archive.
7. All 20 seeded invoice objects are copied with matching digests.
8. `manifest.json` and `checksums.json` exist and match the captured artifacts.
9. Application writes are genuinely blocked during a real backup and resume
   afterwards.
10. Backup metadata persists across `docker compose restart backend`.
11. A scheduled backup fires from a saved policy.
12. Stopping `seaweedfs` produces a real `FAILED` backup, not a false success.
13. Verification status remains `UNTESTED` throughout.
14. The frontend drives all of the above against the live API.

### Known issues and limitations

- **Nothing has been run under Docker** (above). This is the single blocker to
  declaring either phase complete.
- **Backend tests ran on Python 3.13**, not the container's 3.12, because no
  3.12 interpreter could be provisioned on this host. The pinned dependencies
  support both. `docker compose exec backend pytest` will confirm on 3.12.
- **The coordinated write pause only covers the demo application.** It is
  cooperative, not an atomic snapshot, and offers nothing for an arbitrary
  external application.
- **Object capture is sequential.** Fine for 20 small PDFs; a large bucket would
  be slow. Parallelism was left out deliberately.
- **Each object is staged to a temporary file**, so the capture workspace needs
  room for the largest single object. Memory stays bounded; disk does not.
- **No incremental or differential backups.** `FULL` only.
- **No destructive retention cleanup.** Retention is stored and shown only, so
  the repository grows without bound.
- **A single in-process worker.** If the API process is down, no backups run.
- **The scheduler assumes a single backend replica.** Running two would give two
  scheduler owners; there is no leader election.
- **Object version pinning is best-effort.** `VersionId` is used when the store
  reports one; SeaweedFS buckets here are unversioned, so it is normally absent.
- **A test run created an empty `D:\var\lib\recoverabilitylab\work` tree** before
  the work-directory fixture was corrected. It is empty and safe to delete; a
  guard assertion now prevents a recurrence.

### Phase 3 prerequisites, and how they were resolved

The prerequisites recorded at the end of Phase 2, with the decision actually
taken for each:

| Prerequisite | Resolution |
|---|---|
| 1. Complete runtime verification for both phases | **Still outstanding.** Docker remained unavailable. |
| 2. Confirm `pg_restore` can restore the produced archive | **Still outstanding**, and it is the single largest untested assumption in Phase 3. |
| 3. Decide how the recovery environment is created | A long-lived, separately configured recovery stack rather than per-run containers. No Docker socket is mounted anywhere. |
| 4. Define the per-run isolation contract | Generated single-use database and bucket names, pattern-checked before every use. |
| 5. Control plane tables for runs and per-check evidence | `verification_runs` and `verification_checks`, Alembic `0003`. |
| 6. Agree the application-level checks | Levels 1-5, with level 4 covering the motivating case directly. |
| 7. Cleanup and retention | Bounded timeouts, ownership-scoped teardown in a `finally` block, evidence retained and restored data destroyed. |
| 8. Verification vocabulary in the UI | `UNTESTED`, `VERIFYING`, `VERIFIED`, `VERIFICATION_FAILED`, `INCONCLUSIVE`, kept separate from backup status. |

A note on prerequisite 4: the original plan said "fresh PostgreSQL instance and
volume" per run. That was not adopted, because creating containers per run
would have required the Docker socket, which `PROJECT_CONTEXT.md` forbids.
Isolation is instead a generated single-use database and bucket inside a
long-lived recovery stack that nothing else can reach. The trade-off is
recorded under "Known issues and limitations" below rather than glossed over.

---

## Phase 3—isolated recovery and verification

### Completed features

**Feature 1—isolated recovery infrastructure (`compose.yaml`, `infra/`)**

- `recovery-postgres`: a separate PostgreSQL 16.6 server with its own volume
  (`recovery_postgres_data`), on the `rlab-recovery` network only, with no
  published host port.
- Three roles created by `infra/recovery_postgres/01-recovery-roles.sh`:
  `recovery_admin` (creates and drops the per-run database), `recovery_restore`
  (non-superuser, `NOCREATEDB NOCREATEROLE`, owns each per-run database and
  runs `pg_restore`), and `recovery_app` (granted `SELECT` only, at run time).
- `recovery-seaweedfs`: a separate S3-compatible instance with its own volume
  and its own credentials, also on `rlab-recovery` only.
- `verifier`: the verification worker, the only service on both networks.
- A third SeaweedFS identity on the production instance, `verifier_reader`,
  with `Read` and `List` on the backup bucket and nothing else.
- No Docker socket is mounted, no container is privileged, and no service
  creates or manages containers.

**Feature 2—verification data model (`backend/app/models/verification.py`)**

- `verification_runs`: status, stage, failure category and summary, the three
  separate outcome flags, check tallies, restoration measurements, the
  generated resource names, cleanup status, and timing.
- `verification_checks`: ordered evidence rows with `expected`, `actual`,
  `detail`, item counts and duration, so a verdict can be audited.
- `backups.verification_status` widened from `UNTESTED` to the five-value
  readiness vocabulary, plus `last_verification_id`, `last_verification_at`,
  `last_verified_at` and `verification_count`.
- `jobs.verification_id` and the `VERIFICATION` job type.

**Feature 3—backup integrity validation (`verifier/app/integrity.py`)**

- Manifest presence, structure and supported version.
- Identity check: the manifest must describe the backup that was requested.
- Every path proven safe and in-prefix *before* it is used for any read.
- `checksums.json` cross-checked against the manifest.
- Every promised artifact confirmed present at the recorded size.
- The control plane's own record cross-checked against the manifest.
- The database archive's SHA-256 recomputed from the stored bytes.

**Feature 4—PostgreSQL restoration (`verifier/app/pg_restore.py`)**

- Generated database name, created by the admin account, owned by the
  restricted restore role.
- `pg_restore` invoked with an argument list and `shell=False`, with
  `--exit-on-error --single-transaction --no-owner --no-privileges`.
- The password travels in `PGPASSWORD`, never on the command line.
- Timeouts, missing-binary and non-zero-exit handled as distinct outcomes,
  with the first two classified as infrastructure failures and the third as a
  finding about the backup.

**Feature 5—object restoration (`verifier/app/object_restore.py`)**

- A generated single-use bucket per run; objects restored under their
  **original** source keys, so levels 4 and 5 exercise the real lookup path.
- Each object streamed to a temporary file, hashed, uploaded, then read back
  from the recovery bucket and hashed again.
- Cleanup deletes the run's bucket, guarded by the generated-name pattern.

**Feature 6—five validation levels (`verifier/app/validation.py`, `restored_app.py`)**

1. Integrity: digests and artifact presence.
2. File format: PDFs parsed with pypdf; non-PDF files checked only for being
   non-empty, and the report says so rather than overclaiming.
3. Database: schema, columns, foreign keys, orphan rows, row counts, and the
   application's own joins.
4. Cross-service consistency: every `invoices.file_key` resolves to a restored
   object of the recorded size. Unreferenced restored files are reported
   separately as an observation, not a failure.
5. Restored application: the real demo application launched as a subprocess
   against the recovery database and bucket, driven over HTTP, including
   downloading every invoice PDF end to end.

**Feature 7—orchestration (`verifier/app/orchestrator.py`)**

- Fifteen ordered stages, each with a deadline check.
- Cleanup in a `finally` block, scoped to the resources the run generated.
- Cleanup failures recorded separately and never allowed to change the verdict.
- `execute()` never raises: an unexpected exception becomes `ERROR`, never a
  failed backup.
- Level 5 is skipped with a recorded reason when earlier levels already failed,
  so a known-bad restore cannot produce a misleading startup error.

**Feature 8—reports (`backend/app/api/verifications.py`)**

- Per-level summary, failed checks surfaced first, and a plain-language
  explanation that states what the verdict does and does not claim.
- `infrastructure_failure` exposed explicitly.

**Feature 9—APIs**: eight endpoints; see README section 12.

**Feature 10—frontend**: Verify action on Backups, a Verification runs page, a
report page, verification history on Backup details, and recovery readiness on
Overview. Inconclusive is shown apart from failed throughout.

**Feature 11—scenarios (`backend/app/scenarios.py`)**: A healthy, B missing
referenced file, C corrupted artifact, D infrastructure unavailable.

### Implementation decisions

**A separate service, not a module.** The verification worker runs as its own
process so that the component handling untrusted restored data holds no
production credentials at all. This is the one isolation property that does
not depend on getting the code right.

**Shared format package.** `shared/rlab_shared/` holds the manifest schema and
checksum helpers, imported by both the control plane and the worker. One backup
format now has one implementation, so Phase 3 cannot drift from what Phase 2
writes. The backend's existing modules re-export it, leaving Phase 2 import
paths unchanged. Both images build from the repository root to include it.

**Generated identifiers, not sanitised ones.** Database and bucket names are
generated (`rlab_recovery_<32 hex>`, `rlab-recovery-<32 hex>`) and
pattern-checked before every use, including in cleanup. Nothing derived from a
backup, a manifest or an API request reaches a SQL identifier or a storage
path. Tests assert that production names are refused.

**A dedicated bucket per run rather than a prefix.** This lets restored objects
keep their original keys, so level 5 drives the application's real lookup path
with no code change, and makes cleanup a single scoped operation.

**One run at a time.** The recovery environment is shared, so concurrent runs
could not be attributed to one backup each. Enforced in both the control plane
(409) and the worker (409).

**ERROR is not FAILED.** Infrastructure failures raise a distinct exception
type, carry `INFRA_`-prefixed categories, and leave the backup `INCONCLUSIVE`.
This is asserted in tests at every layer.

**Verification is read-only.** Only `GET` endpoints are exercised, the restored
application gets a `SELECT`-only role, and the validation connection is opened
with `set_session(readonly=True)`.

### Database migrations

`0003_verification_runs`:

- Creates `verification_runs` and `verification_checks` with their indexes.
- Widens the `ck_backups_verification_status` CHECK constraint from
  `UNTESTED` to the five readiness values, via `batch_alter_table` with an
  explicit `copy_from` table definition rather than reflection.
- Adds the four latest-verification columns to `backups`.
- Adds `jobs.verification_id` with its foreign key and index, and widens the
  `stage` columns from 40 to 50 characters for the longer verification stage
  names.
- `downgrade()` resets any non-`UNTESTED` readiness before restoring the old
  constraint, so the downgrade cannot leave rows that violate it.

A defect was caught here during testing: the first version of the batch
recreate silently dropped all six Phase 2 indexes on `backups` and `jobs`,
because `copy_from` rebuilds the table from the supplied definition only. The
indexes are now declared in that definition, and the upgrade was re-run and
inspected to confirm all fifteen indexes survive.

### Docker configuration changes

- Three new services, one new network (`rlab-recovery`), three new volumes.
- `backend` build context moved from `./backend` to `.` so the image can
  include `shared/`; `backend/Dockerfile` paths updated accordingly.
- New `verifier/Dockerfile`, also built from the repository root, carrying
  `postgresql-client-16`, `shared/`, and the demo application source for
  level 5.
- Twenty new environment variables, all documented in `.env.example`.

### Phase 3 verification results

Everything below was actually executed on this machine.

| Check | Result |
|---|---|
| `pytest` in `backend/` | **177 passed** in 15.69s (145 from Phase 2, 32 new) |
| `pytest` in `verifier/` | **109 passed** in 4.75s |
| `pytest` in `demo_app/` | **24 passed, 10 skipped** (skips are the Docker-dependent integration tests) |
| `alembic upgrade head` to `0003` | passed on a fresh database |
| `alembic downgrade 0002` then `upgrade head` | passed; the 0002 schema is restored exactly, including all indexes |
| `alembic check` | "No new upgrade operations detected": no model drift |
| Index survival after the batch rebuild | all 15 indexes present |
| Frontend production build (`tsc -b && vite build`) | passed, 48 modules, 224.40 kB JS, 7.00 kB CSS |
| `compose.yaml` parsed with PyYAML | 9 services, 2 networks, 7 volumes |
| Every `${VAR}` in `compose.yaml` documented in `.env.example` | yes, 51 variables, none undocumented |
| Route enumeration | 29 `/api/v1` routes (21 from Phase 2, 8 new) |
| `pyflakes` across all new modules | clean |
| `python -m app.scenarios --list` | runs, lists all four scenarios |

Two real defects were found by these tests and fixed:

1. `sha256_of_stream` and `sha256_of_file` return `(digest, byte_count)`, not a
   digest string. Both were misused in the verifier. A `sha256_of_chunks`
   helper was added to the shared package and the call sites corrected. The
   integrity tests caught this immediately.
2. The Alembic batch rebuild dropped the Phase 2 indexes, as described above.

### Pending runtime verification

Nothing below has been executed, because Docker has never run.

1. Whether the images build at all, including `postgresql-client-16` from PGDG
   in the verifier image.
2. Whether `pg_restore` can restore an archive produced by the Phase 2
   `pg_dump` engine. **This is the largest untested assumption in Phase 3.**
3. Whether the `verifier_reader` SeaweedFS identity works as scoped, and
   whether writes to the backup repository are genuinely refused.
4. Whether `recovery-postgres` accepts the init script and creates all three
   roles with the intended privileges.
5. Whether `recovery_restore` can actually restore a `--no-owner --no-acl`
   dump without superuser rights.
6. Whether the restored application starts under the `SELECT`-only
   `recovery_app` role. Its startup calls `create_schema()`, which should issue
   no DDL when every table already exists, but this has not been observed.
7. Whether an end-to-end verification passes all five levels.
8. Whether cleanup leaves no `rlab_recovery_*` database or `rlab-recovery-*`
   bucket behind.
9. Whether scenario D produces `ERROR` and `INCONCLUSIVE` rather than
   `VERIFICATION_FAILED`.
10. Whether interrupting the backend mid-run produces `INTERRUPTED`.
11. Timing: whether a verification of the 20-invoice seed dataset finishes well
    inside the 1800-second budget.

`scripts/verify_phase3.py` automates most of 1 to 9; README section 14 lists
the rest as manual steps.

### Known issues and limitations

- **The recovery environment is long-lived, not per-run.** Creating a fresh
  PostgreSQL container per run would require the Docker socket, which is
  forbidden. Isolation is therefore a generated single-use database and bucket
  inside a shared recovery stack. A dump that could escape a database boundary
  would not be contained by this; the mitigation is that `pg_restore` runs as a
  non-superuser.
- **One verification at a time.** Fine for a lab, a real constraint at scale.
- **Scenarios B and C use a placeholder database archive.** They demonstrate
  the integrity and consistency levels honestly, but will report a real
  `pg_restore` failure at the database stage. Only scenario A exercises a true
  end-to-end restore. This is stated in the script's own output rather than
  hidden.
- **Level 2 only validates PDFs.** Other formats are checked for being
  non-empty, and the check says so in its own detail text.
- **Level 5 tests reads only.** Write paths are deliberately not exercised, so
  "the application recovered" means "it serves its data", not "it is fully
  operational".
- **Restored application startup calls `create_schema()`.** With every table
  present this should issue no DDL under a `SELECT`-only role, but if a table
  were missing it would attempt a `CREATE` and fail. Level 5 is skipped when
  earlier levels failed, which covers the realistic path, but the behaviour is
  unobserved.
- **Tests run on Python 3.13 locally, 3.12 in the containers.**
- **A `VERIFIED` result is evidence, not a guarantee.** It describes one backup,
  at one moment, under one set of checks.

### Phase 4 prerequisites

1. Complete the runtime verification above for all three phases.
2. Confirm measured recovery times are recorded consistently enough to be a
   usable feature for the dataset.
3. Decide which per-run fields belong in the research dataset, and whether any
   of them could carry synthetic customer data into it.
4. Define how deliberately damaged backups are generated reproducibly, building
   on the scenario fixtures rather than duplicating them.
5. Decide retention for verification evidence as run counts grow.


---

## Phase 4—research dataset generation and controlled failure scenarios

Phase 4 builds the framework that turns real backup and verification outcomes
into a labelled dataset for the project's research question. It trains no
model, makes no prediction, and generates no data without running
infrastructure.

### Completed features

**Feature 1—research environment (`compose.yaml`, `infra/research_postgres/`)**

A `research` Compose profile adding `research-postgres`, `research_app` and
`research-runner`. The research database is a separate PostgreSQL instance
with its own volume and no published port. The research bucket is a separate
bucket served by a fourth SeaweedFS identity, `research_workload`, scoped to
that bucket alone. `RESEARCH_MODE_ENABLED` is false by default, and with it
false no research connection is registered at all.

**Feature 2—scenario configuration (`shared/rlab_shared/research_config.py`)**

A stdlib-only configuration module shared by the control plane and the runner:
eight scenario types, three workload profiles, seeded planning, largest-
remainder distribution expansion, bounded limits with an absolute ceiling, and
`derive_seed`, which is SHA-256 based so reproducibility does not depend on
`PYTHONHASHSEED`. Two configurations ship: `smoke.json` (16 scenarios, 6
groups, about 63 MB) and `pilot.json` (120 scenarios, 30 groups, about 852 MB).

**Feature 3—synthetic workload generator (`research/workload.py`, `research/documents.py`)**

Deterministic fictional invoice workloads written into the research database
and bucket. Documents are rendered with the demonstration application's own
PDF code, so the research workload exercises the same format the real
application produces.

**Feature 4—controlled failure scenarios (`research/faults.py`, `backend/app/research/fixtures.py`)**

Eight scenarios: healthy, unusual-but-healthy, missing referenced object,
invalid PDF, corrupted backup artifact, temporal mismatch, schema
incompatibility and verification infrastructure error. Scenarios A, B, D, E, F
and H capture through the real Phase 2 engine; C, D and G derive from real
captures. The Phase 3 placeholder-archive demonstration scenarios are
untouched and are not used as research evidence.

**Feature 5—dataset generation pipeline (`research/runner.py`)**

One scenario at a time, because the recovery environment serves one
verification at a time. Each scenario regenerates its group's workload from
`derive_seed(run_seed, group_id, "workload")`, injects its fault, captures a
real backup, derives a fixture where the scenario needs one, requests a real
verification and records the actual outcome. Storage, duration and scenario
budgets are enforced during the run.

**Feature 6—research data models (`backend/app/models/research.py`, migration `0004`)**

`ResearchRun`, `ResearchScenario`, `FeatureSnapshot` and `DatasetVersion`.
Migration `0004_research_dataset` is purely additive: four new tables, no
existing table altered, avoiding the batch-rebuild trap that silently dropped
indexes in Phase 3.

**Feature 7—feature extraction (`backend/app/research/features.py`, `schema.py`)**

Twenty-four predictors plus three policy columns, all available before
restoration. Extraction validates what it produced against what the schema
declares and raises on a mismatch, so a renamed column cannot quietly
disappear from the dataset.

**Feature 8—ground-truth labelling (`backend/app/research/labeling.py`)**

PASSED is 0, FAILED is 1, and ERROR, INTERRUPTED, incomplete and
self-contradictory runs are excluded with a recorded reason. The documented
policy is `latest_eligible`. Disagreeing runs are kept in
`conflicting_outcomes`, never averaged. Expected outcomes are assertions and
never become labels.

**Feature 9—leakage prevention (`backend/app/research/leakage.py`)**

A structural gate that raises on a forbidden column, an identifier used as a
feature, or a workload group spanning two splits. A perfectly separating
feature is published as a warning rather than blocking the export.

**Feature 10—dataset export (`backend/app/research/export.py`)**

Fourteen files per version, including a split manifest, a quality report and a
dataset card. The version string is pattern-checked, which admits no separator
and no `..`, and the export refuses to overwrite a published version unless
asked.

**Feature 11—quality analysis (`backend/app/research/quality.py`)**

Class balance, failure-category and scenario-type distributions, exclusions by
reason, missing values per column, duplicates, numeric distributions, label
correlations and expectation mismatches, resolving to OK, WARNING or UNUSABLE.

**Feature 12—group-aware splitting (`backend/app/research/splitting.py`)**

Groups are assigned whole, sorted deterministically, shuffled by the split
seed, then placed largest-first. Fewer than six groups is reported as
unusable. Optional holdout by scenario type or workload profile.

**Feature 13—research CLI (`research/cli.py`)**

Nine subcommands. `validate-config` and `plan` are fully offline.

**Feature 14—research APIs (`backend/app/api/research.py`)**

Twenty endpoints under `/api/v1/research`. Reads are open; every mutation
requires research mode and the `X-Internal-Token` header, compared with
`secrets.compare_digest`, and returns 503 rather than running unauthenticated
when no token is configured. Downloads are restricted to a 14-name allowlist.

**Feature 15—frontend integration (`frontend/src/pages/ResearchPage.tsx`)**

A read-only Research page: runs, scenario outcomes including expected-versus-
actual mismatches, dataset inventory and quality. With no run executed it
shows an honest empty state naming the CLI command that would produce one. It
has no generation controls and fabricates nothing.

**Feature 16—Docker configuration**

Three services behind the `research` profile, two new volumes, a fourth
storage identity, a restricted `research_app` database role, and a
default-empty `VERIFIER_RESEARCH_FAULT_PREFIX` used to produce a genuine
infrastructure error without touching the Docker socket.

### Design decisions worth recording

- **Fixture construction lives in the control plane, not the runner.**
  Deriving a damaged package means reading and writing the backup repository.
  Giving the runner those credentials would undo the credential isolation that
  makes the lab trustworthy, so the control plane does it on request, confined
  to `research/fixtures/` and `research/faults/`. The runner holds only the
  research database, the research bucket and an API token: the same credential
  shape as the Phase 3 verifier.
- **Snapshot-before-verification is structural.** One endpoint captures the
  features, commits, requests the verification, then binds the two. Labelling
  re-checks the timestamps and excludes any row that fails.
- **Genuine ERROR without Docker control.** `RESEARCH_FAULT_PREFIX` on the
  verifier, empty by default, makes a package under that prefix raise a real
  `InfrastructureFailure`. The package itself is an undamaged copy.
- **Counters are derived, not incremented.** A retried or resumed scenario
  cannot double-count, and displayed progress always matches the rows.
- **Interrupted is not failed.** A restart marks in-flight scenarios
  INTERRUPTED. Recording them as failures would put a fabricated signal into
  the dataset.

### Verified without Docker

| Check | Result |
|---|---|
| `backend` tests | 371 passed |
| `verifier` tests | 109 passed |
| `research` tests | 117 passed |
| `demo_app` tests | 24 passed, 10 skipped (need Docker) |
| Alembic `upgrade head` through `0004` | succeeded |
| Alembic `check` | no model drift |
| Alembic `downgrade 0003` then `upgrade head` | succeeded |
| `pyflakes` across all packages and suites | clean |
| Frontend `tsc -b` | clean |
| Frontend `vite build` | succeeded, 49 modules |
| `compose.yaml` parse | 12 services, 2 networks, 9 volumes |
| No privileged container, no mounted socket | confirmed |
| Every published port bound to `127.0.0.1` | confirmed |
| `.env.example` against `compose.yaml` | 74 declared, 74 referenced, no gap |
| Control plane route count | 49 under `/api/v1`, up from 29 |
| `research.cli validate-config` and `plan`, both configs | succeeded offline |

### Pending runtime verification

1. The research profile builds and starts.
2. Migration `0004` applies to a real control plane database.
3. The research application registers itself against the research connections.
4. Workload generation writes to the research database and bucket only.
5. Real backups are captured for the research application through the Phase 2
   engine.
6. Real verifications produce PASSED, FAILED and ERROR outcomes.
7. Fixture construction against real packages: corrupted, temporal and
   environment-fault.
8. Schema damage is applied and repaired between scenarios in a group.
9. The research identity is refused access to the backup repository.
10. The runner's environment contains no production credentials.
11. Dataset export from real outcomes produces all fourteen files.
12. `scripts/verify_phase4.py` passes end to end.
13. Cleanup removes only research-owned resources.
14. The demonstration application's data and existing backups are unchanged
    after a research run.

### Known issues and limitations

- **No research dataset has been generated.** Only the framework exists.
- **One scenario at a time.** A 120-scenario pilot run is therefore long. The
  constraint is the shared recovery environment, not the generator.
- **Faults come from a fixed catalogue of eight types.** Real backup failures
  are more varied, and a model trained on this data should not be presented as
  generalising to real production estates.
- **Class balance is a property of the configuration, not of reality.** The
  observed ratio of unrecoverable backups says nothing about any real base
  rate.
- **Group count, not row count, bounds a split.** A 120-row dataset over 6
  groups has 6 independent observations for splitting purposes.
- **Historical features are thin early in a run**, because there is little
  history to compute them from. They are null, and the report counts them.
- **The research workload is one synthetic application.** Cross-application
  generalisation is untested by construction.
- **Tests run on Python 3.13 locally, 3.12 in the containers.**

### Phase 5 prerequisites

1. Generate a real dataset with `pilot.json` and read its quality report
   before trusting any of it.
2. Investigate every expected-versus-actual mismatch the run records.
3. Confirm the class balance is workable, and decide resampling strategy for
   the training split only.
4. Confirm the group count is large enough for the intended evaluation.
5. Decide which policy columns belong in the Task A feature set and which
   belong only to Task B.
6. Fix the feature schema version before training anything, so a model and its
   inputs stay matched.

---

## Phase 5—ML risk prediction, uncertainty and model evaluation

**Status:** code complete. Static checks, 670 control plane tests, migrations
and the frontend build pass. The full training pipeline runs end to end on a
synthetic fixture. **No research dataset has been generated, no model has
been trained on research data, and no operational model has been activated.**

Completed 2026-12-15.

### What was built

| Area | Module | What it does |
|---|---|---|
| Dataset | `app/ml/dataset.py` | Loads a Phase 4 export and refuses, with a reason, anything that cannot support a defensible model. No fallback data, ever. |
| Preprocessing | `app/ml/preprocessing.py` | Median imputation with indicators, explicit missing category, one-hot with `handle_unknown="ignore"`, optional scaling. Fitted on training rows only. |
| Models | `app/ml/training.py` | Logistic regression and random forest, plus a majority-class and a deterministic-rule baseline that are scored but not selectable. |
| Selection | `app/ml/config.py` | Average precision on validation, with documented tie-breaking. Accuracy is deliberately absent from the selection metrics. |
| Calibration | `app/ml/calibration.py` | Sigmoid or isotonic on the validation split, base model frozen with `FrozenEstimator`. Downgrades and skips are recorded with reasons. |
| Uncertainty | `app/ml/uncertainty.py` | An ensemble over bootstrapped workload **groups**, reported as disagreement and explicitly not as a confidence interval. |
| Evaluation | `app/ml/evaluation.py` | Classification, ranking, precision/recall@k and calibration metrics, each `None` when undefined. Plus an uncertainty error profile. |
| Explainability | `app/ml/explainability.py` | Global importance folded back to source features, permutation importance on validation, and per-prediction risk indicators. |
| Registry | `app/ml/registry.py` | Versioned artifacts, SHA-256 integrity, explicit activation, one active model, path confinement. |
| Inference | `app/ml/inference.py` | Loads the active model, predicts, flags unfamiliar inputs, writes one `ml_predictions` row and nothing else. |
| API | `app/api/ml.py` | Ten endpoints. No training endpoint, and no parameter anywhere that accepts a path. |
| CLI | `app/ml/cli.py` | Ten subcommands: `status`, `dataset`, `train`, `models`, `evaluate`, `compare`, `activate`, `deactivate`, `predict`, `verify-artifact`. |
| Frontend | `pages/RiskAnalysisPage.tsx`, `components/BackupRiskPanel.tsx` | Risk analysis and model management, plus a per-backup risk panel kept visually separate from the verification history. |

Migration `0005_ml_models_and_predictions` adds `ml_models` and
`ml_predictions`. It is purely additive and adds no column to `backups`, so
there is no path by which a prediction could change a verification status.

### Decisions worth recording

- **The ML code lives in the backend, not a separate service.** The backend
  already mounts the dataset volume and owns the control plane database. A
  microservice would have needed both, for no gain at MVP scale.
- **Training is a CLI operation.** It reads a dataset from disk, runs for
  minutes, and writes artifacts that execute code when later loaded. That is
  an operator action, so there is no training endpoint.
- **Calibration uses `sklearn.frozen.FrozenEstimator`** rather than the
  deprecated `CalibratedClassifierCV(cv="prefit")`. Freezing is what stops the
  calibrator refitting the base model on the calibration split.
- **Uncertainty resamples whole workload groups, not rows.** Resampling rows
  would give every member almost the same lineage data and understate how much
  the choice of training workloads matters.
- **The ensemble mean never replaces the calibrated probability.** Doing so
  would silently swap a calibrated estimate for an uncalibrated average.
- **The fixture flag travels from dataset to model.** `is_research_data=False`
  becomes `origin=FIXTURE`, and activation refuses it. There is no code path
  by which a model trained on unit-test data becomes operational.
- **Model names and versions are pattern-checked, not sanitised.** A traversal
  attempt is rejected outright rather than rewritten into something that looks
  acceptable.
- **An unavailable prediction returns HTTP 200.** "We cannot estimate this,
  and here is why" is a real answer, and the UI should show it rather than
  treat it as an error.

### Problems hit, and what was done

- **`SimpleImputer(missing_values=None)` on object columns.** Fragile.
  Replaced by normalising absent values to an explicit `__missing__` category
  in `build_frame`, before encoding, so the categorical path needs no imputer.
- **SciPy emitted `OptimizeWarning: Unknown solver options: iprint`** from the
  lbfgs solver. A version mismatch with scikit-learn 1.6.1, not a defect.
  Pinned `scipy==1.15.1` alongside it.
- **Artifact directories outlived their database rows between tests**, because
  the conftest cleans tables but not disk. Added an autouse fixture that
  empties the models directory after each test.
- **The first fixture dataset was 52% positive**, which is nothing like a real
  failure rate and would have let a useless model look good on accuracy. Tuned
  the planted signal down to roughly 26%.
- **A `models/` line in `.gitignore` would have excluded `backend/app/models/`**,
  the backend's own package. Anchored it to the repository root.
- **One test asserted the wrong thing:** that uniformly 0.5 predictions against
  a 50% base rate give a high expected calibration error. They give zero, which
  is correct. The test was wrong, not the code, and was rewritten.

### Verification executed

| Check | Result |
|---|---|
| `backend` tests | **670 passed** (371 before Phase 5, 299 added) |
| `verifier` tests | 109 passed |
| `research` tests | 117 passed |
| `demo_app` tests | 24 passed, 10 skipped (the skipped ones need Docker) |
| **Total** | **920 passed, 10 skipped** |
| Alembic | `upgrade head` through `0005`, `check` clean, `downgrade 0004`, `upgrade head` again |
| pyflakes | Clean across `app/ml`, `app/api/ml.py`, `app/schemas/ml.py`, `app/models/ml.py`, the Phase 5 tests and `scripts/verify_phase5.py` |
| Frontend | `tsc -b` clean, `vite build` successful (52 modules, 247.72 kB) |
| Routes | 59 under `/api/v1`, up from 49 |
| `.env.example` vs `compose.yaml` | 83 declared, 83 referenced, no gap |
| Fixture pipeline | Full train run end to end: 160 rows, 32 groups, 26% positive, logistic regression selected over the random forest and both baselines on validation average precision |

### Not executed

No Docker command. No research dataset generated. No model trained on
research data. No model activated. No prediction made against a real backup.
`scripts/verify_phase5.py` has never been run.

The fixture training run proves the pipeline executes. It says nothing
whatsoever about whether recovery failure can be predicted, because the
fixture's labels were invented by a seeded random number generator.

### Limitations carried forward

- Risk thresholds are development defaults, reported as `provisional: true`.
- The uncertainty score is model disagreement under group resampling. It is
  not a confidence interval, and the API, the UI and the model card all say so.
- Feature importance describes the fitted model, not causation.
- One synthetic application means no cross-application generalisation can be
  claimed even once a dataset exists.
- Sample sizes achievable on a development machine will often put model
  differences inside the noise. The comparison table reports numbers and makes
  no significance claim.

### Phase 6 prerequisites

1. Generate a real dataset and read its quality report before training.
2. Train a model, review its test metrics against both baselines, and only
   then activate it.
3. Choose risk thresholds from validation evidence and stop reporting them as
   provisional.
4. Confirm the uncertainty error profile actually shows error rising with
   disagreement. If it does not, the score should not drive scheduling.
5. Decide how an unavailable prediction and an `UNKNOWN` risk level should be
   treated by a budget-aware selection policy. They must not silently become
   low priority.

---

## Phase 6—intelligent, uncertainty-aware, budget-constrained verification scheduling

**Status:** code complete. 864 control plane tests (194 new), migration
`0006` round trip and the frontend build pass. **No verification plan has
executed against a live stack, no operational model exists, and no
scheduling experiment has been run.**

Completed 2026-12-15. [`docs/SCHEDULING.md`](SCHEDULING.md) is the central
reference.

### What was built

| Feature | Module | What it does |
| --- | --- | --- |
| 1. Candidate discovery | `app/scheduling/candidates.py` | One snapshot per plan; COMPLETED, manifest, registered app, scope, not verifying, not reserved, research separation, retest rules; every exclusion keeps its reason; cap keeps the most stale; re-check before dispatch |
| 2. ML integration | `app/scheduling/planning.py` | One active research model per plan; fresh stored predictions by that model, else Phase 5 inference with the model pinned; unavailable statuses kept; no retraining, no activation, no fixture models |
| 3. Verification policy | `app/scheduling/policy.py`, `models/scheduling.py` | Persistent, validated, bounded; created disabled and MANUAL_APPROVAL; weights finite 0-10 |
| 4. Cost estimation | `app/scheduling/cost_estimation.py` | Application median, global median, size-based development estimate, conservative default; history strictly before the estimate; floor and timeout cap; provenance and flags; measured durations recorded |
| 5. Criticality and dependency | `app/scheduling/scoring.py` | Four-level criticality scale; dependency indicator averaging only known sub-indicators |
| 6. Urgency and fairness | `scoring.verification_urgency` | Bounded urgency; overdue rule considered first by every strategy |
| 7. Utility | `scoring.compute_utility` | The documented formula with safe missing-value handling, finite checks, cost floor, deterministic ties |
| 8. Strategies | `app/scheduling/algorithms.py` | RANDOM, NEWEST_FIRST, PERIODIC, RULE_BASED, RISK_ONLY, UNCERTAINTY_AWARE; greedy and integerised 0/1 knapsack |
| 9. Fallback | `planning.compute` | MODEL_UNAVAILABLE and NO_PREDICTIONS_AVAILABLE fall back explicitly; requested and actual strategy and reason recorded |
| 10. Plan generation | `planning.persist` | Selected, deferred and excluded items with all inputs, components and reasons; frozen configuration snapshot and digest |
| 11. Explainability | `app/scheduling/explanations.py` | Deterministic templates from actual inputs; model reasons only for model-ranked plans; disclaimers |
| 12. Persistence | migration `0006` | `verification_policies`, `verification_plans`, `verification_plan_items` |
| 13. Execution | `app/scheduling/execution.py` | Approve, reserve, execute, tick-driven sequential dispatch through Phase 3, cancel, restart to INTERRUPTED and resume |
| 14. Budget accounting | `execution._recount`, `service.report` | Planned versus measured cost, remaining execution budget, overruns, per-item estimate error |
| 15. Periodic scheduling | `execution.generate_scheduled_plans`, `services/worker.py` | New `rlab-verification-scheduler` thread; no overlapping plans per policy; AUTOMATIC needs the deployment switch |
| 16. Evaluation harness | `app/scheduling/evaluation.py` | Label-free replay, equal pools and budgets, six strategies plus ablations, metrics, grouped bootstrap intervals, validation-only tuning |
| 17. CLI | `app/scheduling/cli.py` | Thirteen subcommands |
| 18. APIs | `app/api/scheduling.py`, `app/schemas/scheduling.py` | Fifteen endpoints |
| 19. Frontend | `pages/VerificationSchedulerPage.tsx`, `pages/VerificationPlanDetailPage.tsx`, `components/PlanBadges.tsx` | Scheduler page, plan detail page, sidebar entry |
| 20. Configuration | `compose.yaml`, `.env.example`, `config.py` | Twelve new variables; no new container |

### Implementation decisions

- **Inside the backend, as a thread.** The backend already owns the control
  plane database, the inference service, the model volume and the dataset
  volume. A scheduler service would have needed all four. No new container.
- **Execution is a durable, tick-driven state machine** with one owner. A
  blocking executor would have held the worker thread that also runs backups;
  a tick that reads plan state from SQLite survives restarts and shares the
  existing worker for the verification itself.
- **`request_verification` gained an optional `before_commit` hook.** The plan
  item is linked to its run in the run's own transaction, so a crash between
  "run created" and "item linked" cannot happen. Existing callers are
  unaffected.
- **Reservations are a column plus a partial unique index**, not only a code
  check, so two plans cannot hold one backup even under a race.
- **Plans store their whole configuration**, including the weights, the
  model id and version, and a configuration digest. Editing a policy or
  activating a model never changes an existing plan.
- **Unknown is not safe.** No prediction becomes maximal uncertainty; unknown
  dependency information contributes nothing and is labelled; unknown
  criticality is medium and labelled; an overdue rule bounds deferral.
- **RISK_ONLY divides by cost and drops criticality**, so the ablation chain
  RISK_ONLY, +uncertainty, +context, +urgency differs by exactly one factor
  at each step.
- **The online planner does not read manifests.** That keeps planning free of
  repository I/O; metadata-mismatch counts and deterministic findings are
  therefore unknown online and used only in replay.
- **Execution budget is soft by design.** Killing a running restore to honour
  an estimate would risk leaving lab resources behind; the existing per-run
  timeout stays the only hard limit, and overruns are reported.
- **Scheduling API follows the verification API's conventions** (no token):
  a plan cannot dispatch anything a manual verification could not.

### API additions

`GET/POST /api/v1/verification-policies`, `GET/PATCH
/api/v1/verification-policies/{id}`, and under `/api/v1/scheduling`:
`GET status`, `GET candidates`, `GET evaluations`, `POST/GET plans`,
`GET plans/{id}`, `GET plans/{id}/items`, `POST plans/{id}/approve`,
`POST plans/{id}/execute`, `POST plans/{id}/cancel`, `GET plans/{id}/report`.
74 routes under `/api/v1`, up from 59. Every Phase 1-5 route is unchanged.

### Migration

`0006_verification_scheduling`: three tables, three plain indexes on plans,
two on items, one partial unique index on active reservations, check
constraints on every enumeration and on `estimated_total_cost_seconds <=
budget_seconds`. Purely additive. `upgrade head`, `check`, `downgrade 0005`
and `upgrade head` all pass.

### Problems hit, and what was done

- **The backend virtualenv was empty** (no pytest or FastAPI). Repopulated
  from `requirements-dev.txt` with `uv pip install`; the baseline 670 tests
  passed before any Phase 6 change.
- **Every dispatch was skipped with "could not allocate a unique verification
  id".** The plan item's foreign-key update reached SQLite before the run's
  insert, because no ORM relationship orders the two; with foreign keys
  enforced, the flush failed and Phase 3 read that as an id clash.
  `request_verification` now flushes the run before calling the hook.
- **Budget counters were lost on dispatch.** A `session.refresh(plan)`, added
  to notice a concurrent cancel, discarded the plan's unflushed consumption
  totals. Replaced with a flush and a status-only read.
- **One test asserted the wrong thing:** that generated predictions would not
  use the `PR-` prefix. They do; the test now checks the specific other-model
  prediction ids.
- `pnpm` was not on `PATH`; run through Corepack at the pinned 9.15.2.

### Verification executed

| Check | Result |
| --- | --- |
| `backend` tests | **864 passed** (670 before Phase 6, 194 added) |
| `verifier`, `research`, `demo_app` | not re-run; code unchanged since Phase 5 (109, 117, 24 + 10 skipped) |
| Alembic | `upgrade head` through `0006`, `check` clean, `downgrade 0005`, `upgrade head` |
| pyflakes | clean across the scheduling package, APIs, schemas, models, services, tests, `scripts/verify_phase6.py`, migration `0006` |
| Frontend | `tsc -b` clean, `vite build` successful (55 modules, 276.26 kB) |
| Routes | 74 under `/api/v1` |
| `compose.yaml` | 12 services, 10 volumes, no privileged container, no socket, loopback ports |
| `.env.example` vs `compose.yaml` | 95 declared, 95 referenced, no gap |

### Not executed

No Docker command. No verification plan executed through the real recovery
worker. No ML-ranked plan (no operational model). No research dataset, so no
scheduling evaluation and no strategy comparison. `scripts/verify_phase6.py`
has never been run. The frontend was built but not exercised in a browser
against a running backend.

### Pending runtime verification (central checklist)

See [TESTING.md](TESTING.md#pending-runtime-verification) items 22 to 33:
real candidates; a fallback plan; its execution through the real worker;
measured durations and outcomes; overrun reporting; restart and resume;
periodic DRAFT generation and the AUTOMATIC switch; the frontend against live
state; an ML-ranked plan and its execution; `verify_phase6.py`; and the
held-out baseline comparison.

### Known limitations

- No live execution, no operational model, no experiment (above).
- Weights and cost constants are development defaults.
- The online planner cannot see manifest-derived dependency mismatches or
  deterministic pre-test findings.
- In replay, PERIODIC degenerates to oldest-first and the previous-run rule
  cannot fire, because each research backup was verified once.
- The execution budget is soft; overruns are possible and reported.
- Single scheduler owner, single backend replica; a cancel that lands during
  a dispatch may let that one dispatch proceed.
- Sequential execution only.
- One synthetic application.

### Phase 7 prerequisites

1. Complete the runtime verification for Phases 1 to 6.
2. Generate a real dataset (`pilot.json`), read its quality report, and confirm
   it has observed verification durations and at least 10 workload groups.
3. Train, review and activate a research model on that dataset version.
4. Check the uncertainty error profile actually rises with disagreement; if
   not, the uncertainty term should not be weighted.
5. Choose weights with `app.scheduling.cli tune` on validation only.
6. Run `app.scheduling.cli evaluate --split test` at several budgets, with
   RANDOM repeated and grouped intervals where groups allow; report every
   strategy, including negative results.
7. Execute representative live plans (fallback and ML-ranked) to validate the
   end-to-end path and the cost estimator against measured durations.

---

## Phase 7—final product completion, modern console, integration readiness and research preparation

**Status (2026-12-15):** 7A-7D implemented; 7E prepared. All feasible
Docker-independent checks pass. **No Docker command was run. No research
dataset, no research model, no executed verification plan and no experiment
result exists.** The project is implemented, not runtime-verified, and not
experimentally validated.

### 7A. Integration review

Reviewed: application initialisation and lifespan threads; migrations from
`0001` to `0006` (round trip from base); the frontend API contract against
the FastAPI route table (59 calls, all matched); Compose services, networks,
volumes and variables (12 services, 10 volumes, 95 variables, all documented);
the verification scheduler, ML inference, calibration and evaluation
boundaries; job restart recovery; and the redesigned console against a
locally run backend.

Defects found and fixed:

| Defect | Fix |
| --- | --- |
| Calibration quality was assessed only in-sample on the same validation rows that fitted the calibrator (it was labelled as such, but no independent validation-side estimate existed). | Grouped out-of-fold calibration estimate (`calibration.cross_fitted`); deployed calibrator and test boundary unchanged. |
| Offline replay used manifest-derived signals (metadata mismatches, deterministic findings) the live planner cannot see, so replay could flatter strategies relative to operation. | `feature_availability` with default `ONLINE_PARITY`; `EXTENDED_OFFLINE` is opt-in and labelled idealised. |
| Offline PERIODIC was reported under the name of an authentic periodic policy. | Labelled `PERIODIC (offline oldest-first proxy)`; reports list all replay differences. |
| Offline cost accounting counted every planned selection as executed, unlike the live dispatch rule. | `dispatch_*` metrics replay the live rule; planned and dispatch metrics reported side by side. |
| The maximum-uncertainty treatment of unscored candidates was not named as a heuristic in explanations. | Explanation and code comments call it an exploration heuristic; stored values stay null. |
| Scheduling computation time was not recorded (needed for Experiment 6). | `selection.planning_duration_ms` in each plan's snapshot; no schema change. |
| `RiskBadge` emitted `badge-danger/-warning/-success`, and the risk page used `card`, `data-table`, `detail-grid`, none of which existed in the stylesheet (rendered unstyled). | Defined in the new design system. |
| The overview, once redesigned, would have drawn all-zero readiness bars if the statistics endpoint failed, presenting missing data as zero. | Chart renders only from real statistics; otherwise an explicit empty or unavailable state. Found during the redesign, fixed before release. |
| The overview waited for the slowest infrastructure probe before showing anything (observed in the live check: about 10 s per probe round with unresolvable hosts). | Each source renders as it arrives. |

Reviewed and left unchanged (by design): the soft execution budget (a running
restore is never killed to honour an estimate; overruns are reported); the
shared overdue rule (one rule for every strategy, applied equally in replay
when configured).

Unresolved Docker-dependent assumptions: see
[PROJECT_LIMITATIONS.md](PROJECT_LIMITATIONS.md) (scoped SeaweedFS identities,
non-superuser `pg_restore`, restored app under a SELECT-only role, image
builds including the frontend image's Node 22.12 with the Phase 7 dev
dependencies).

### 7B. Modern frontend

- Stack added (exact pins): Tailwind CSS 4.3.5 with `@tailwindcss/vite`,
  `@radix-ui/react-dialog` 1.3.4, `class-variance-authority`, `clsx`,
  `tailwind-merge`, `lucide-react` 1.92.0, `recharts` 3.11.3 (2.x is
  deprecated), `@tanstack/react-table` 8.21.3; Vitest 3.2.7, jsdom and Testing
  Library for isolated tests.
- Design tokens as CSS variables (dark default, light theme), mapped into
  Tailwind with `@theme inline`; a component layer restyles the class
  vocabulary the existing pages use, so every page shares one look without
  rewriting working logic.
- Shell: collapsible sidebar grouped into Workspace, Intelligence and
  Environment; breadcrumbs; environment indicator; live control-plane status
  from `GET /health` every 30 s; theme toggle; route-level code splitting.
- Primitives: `Button`, `PageHeader`, `Section`, `StatStrip`, `Pill`,
  `Field`, `DataTable` (sorting, search, pagination), Radix `ConfirmDialog`
  (same props as before), chart components, `MetricsPanel`.
- Rebuilt: Overview (dashboard, real-data charts, independent loading),
  Backups (TanStack table, search, application/lifecycle/verification filters,
  latest prediction beside verification evidence), Jobs and Logs (search,
  state and type filters, durations, log inspector), Recovery Verification
  detail (five-level stepper from actual checks; skipped never shown as
  passed), AI Risk Analysis (predictions beside actual verification status;
  charts only with real predictions), new Model Management (registry,
  activation with confirmation, metrics, calibration, configuration; fixture
  models labelled test-only), new Research Evaluation (prerequisites from live
  state, research-only model comparison, scheduling report charts).
- Extended: Applications (database type, object storage, backup policy,
  latest backup, recovery readiness), Verification runs (failure category,
  restoration and total durations), demo banner as an informational notice.
- Preserved: every existing control (registration, editing, connection and
  health tests, safe deletion, backup creation and policies, verification,
  scheduler policies and plans, model activation, research views, demo orders
  and PDFs).

Page-to-endpoint mapping is pinned by `frontend/src/api/controlPlane.test.ts`.

### 7C. Research evaluation preparation

- Central configuration `backend/app/experiment_configs/default.json` (a
  template: dataset and model ids are null until real data exists).
- `python -m app.experiments config|report`: compiles Experiments 1-6 into
  Markdown, JSON and CSV from recorded data only; absent sections are PENDING.
- Experiment 2 metrics (precision, recall, F1, balanced accuracy, ROC-AUC,
  average precision, Brier, log loss, confusion matrix, reliability curve)
  were already computed by training; they are now reported and displayed.
- Experiments 4 and 5: planned and live-dispatch metrics, online parity,
  proxy labelling, validation-only tuning, ablations.
- Experiment 6: backup, restore, validation and total durations by workload
  profile, inference time, and the new planning time.
- Execution strategy documented: smoke (16 scenarios, 6 groups), pilot (120,
  30 groups), larger only after reviewing the pilot.
- [RESEARCH_METHODOLOGY.md](RESEARCH_METHODOLOGY.md) with research questions,
  design, metrics, threats to validity and a PENDING results template.

### 7D. Documentation

New: `README.md` (concise rewrite), `docs/REFERENCE.md` (former README,
preserved), `docs/FINAL_CHECKLIST.md`, `docs/DEMO_GUIDE.md`,
`docs/RESEARCH_METHODOLOGY.md`, `docs/PROJECT_LIMITATIONS.md`. Rewritten:
`docs/SETUP_AND_RUN.md` (39-step PowerShell runbook), `docs/CONNECTIONS.md`
(full inventory). Updated: `PROJECT_CONTEXT.md`, `docs/ARCHITECTURE.md`,
`docs/TESTING.md`, `docs/TROUBLESHOOTING.md`, `docs/ML.md`,
`docs/SCHEDULING.md`, `docs/DATASET.md`, this file.

### 7E. Runtime verification (prepared, not executed)

`scripts/verify_all.py` runs preflight (Python, httpx, service reachability,
optional `docker compose config`), then phases 1, 2, 3 and the fallback
phase 6 plan in dependency order, blocking dependants after a failure.
Phase 4 (`--include-research`), phase 5 and the ML plan
(`--include-ml --allow-model-activation`) and real plan execution
(`--execute-plans`) are opt-in. It writes a JSON summary to
`verification-reports/`. The 30-item checklist is in
[FINAL_CHECKLIST.md](FINAL_CHECKLIST.md); every item is pending.

### Verification executed (2026-12-15)

| Check | Result |
| --- | --- |
| backend tests | **880 passed** (864 before Phase 7, 16 added) |
| verifier tests | 109 passed (re-executed) |
| research tests | 117 passed (re-executed) |
| demo_app tests | 24 passed, 10 skipped (re-executed; skips need the stack) |
| frontend tests | 39 passed (new) |
| frontend build | passed |
| Alembic base-to-head round trip, `check` | passed, no drift |
| pyflakes on changed modules | clean |
| API contract, Compose, environment checks | passed |
| Documentation consistency (`scripts/check_docs.py`) and UTF-8 encoding | 222 references, 0 problems; encoding clean |
| Live console check (local backend, no Docker) | passed for control-plane pages |

### Phase 7 problems hit

- The backend virtualenv lacked `pypdf` and `reportlab` for the other suites;
  only those two pinned packages were added (all other pins are shared).
- `pnpm add` saved bare major ranges for some packages; pinned to exact
  versions so the image's `--frozen-lockfile` build is reproducible.
- The first lazily loaded route exceeded Testing Library's 1 s default wait;
  tests use a longer timeout.

### Remaining integration risks

Every Docker-dependent assumption listed in 7A; the frontend image build with
the new dependencies; probe latency inside the Compose network (expected to
be low because hosts resolve).

### First steps when Docker is available

See [FINAL_CHECKLIST.md section 4](FINAL_CHECKLIST.md#4-first-steps-when-docker-is-available).
