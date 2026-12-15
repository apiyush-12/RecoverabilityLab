# Connections, credentials and service inventory

Every service, network, port, variable, volume and permission in the actual
`compose.yaml`. **No secret value appears in this document.** Secrets live in
`.env` (git-ignored); `.env.example` ships development-only placeholders.

Two kinds of address appear below and must not be confused:

- **Docker-internal hostname** (for example `backend:8000`) — reachable only
  from containers on the same Compose network.
- **Local access URL** (for example `http://localhost:8000`) — reachable from
  the Windows host. Every published port binds to `127.0.0.1` only.

## 1. Networks and profiles

| Network | Members |
|---|---|
| `rlab` | postgres, seaweedfs, storage-init, demo_app, backend, verifier, frontend; research-postgres, research_app, research-runner (research profile) |
| `rlab-recovery` | recovery-postgres, recovery-seaweedfs, verifier |

`verifier` is the only service on both networks. Nothing else can reach the
recovery environment. The `research` profile adds three services that start
only with `docker compose --profile research ...`.

## 2. Service inventory

| Service | Purpose | Profile | Network | Internal host:port | Host port → local URL | Volume(s) |
|---|---|---|---|---|---|---|
| `frontend` | Operations console (nginx serving the React build) | core | rlab | `frontend:80` | `FRONTEND_HOST_PORT` 5173 → <http://localhost:5173> | none |
| `backend` | FastAPI control plane; backup worker, backup scheduler and verification scheduler threads; ML inference; research APIs | core | rlab | `backend:8000` | `BACKEND_HOST_PORT` 8000 → <http://localhost:8000> | `control_plane_data`, `backup_work`, `research_data`, `ml_models` |
| `postgres` | Demo application's production database `invoicedb` | core | rlab | `postgres:5432` | `POSTGRES_HOST_PORT` 5433 → `localhost:5433` | `postgres_data` |
| `seaweedfs` | Production object storage and the backup repository (S3 gateway) | core | rlab | `seaweedfs:8333` | `SEAWEEDFS_S3_HOST_PORT` 8333 → <http://localhost:8333> | `seaweedfs_data` |
| `storage-init` | One-shot bucket creation | core | rlab | none | none | none |
| `demo_app` | Synthetic invoice application being protected | core | rlab | `demo_app:8001` | `DEMO_APP_HOST_PORT` 8001 → <http://localhost:8001> | none |
| `verifier` | Verification worker: restores into the recovery lab and validates | core | rlab, rlab-recovery | `verifier:8002` | not published | `verifier_work` |
| `recovery-postgres` | Isolated restore target for databases | core | rlab-recovery | `recovery-postgres:5432` | not published | `recovery_postgres_data` |
| `recovery-seaweedfs` | Isolated restore target for objects | core | rlab-recovery | `recovery-seaweedfs:8333` | not published | `recovery_seaweedfs_data` |
| `research-postgres` | Disposable research workload database `researchdb` | research | rlab | `research-postgres:5432` | not published | `research_postgres_data` |
| `research_app` | Synthetic research workload API | research | rlab | `research_app:8001` | `RESEARCH_APP_HOST_PORT` 8003 → <http://localhost:8003> | none |
| `research-runner` | Dataset generator; drives scenarios through the control plane | research | rlab | none | not published | none |

Startup dependencies: `demo_app` waits for `postgres` and `storage-init`;
`backend` for `postgres`, `storage-init`, `demo_app` and `verifier`;
`verifier` for `recovery-postgres`, `recovery-seaweedfs` and `seaweedfs`;
`frontend` for `backend` and `demo_app`; `research_app` for
`research-postgres` and `storage-init`; `research-runner` for
`research-postgres`, `research_app` and `backend`.

## 3. Connections

| From | To | Address | Purpose | Credential role |
|---|---|---|---|---|
| Browser | frontend | <http://localhost:5173> | console | none (loopback only) |
| Browser | backend | <http://localhost:8000> | every API call (`VITE_API_BASE_URL`, baked in at build) | none (loopback only, single operator) |
| Browser | demo_app | <http://localhost:8001> | demo page (`VITE_DEMO_API_BASE_URL`) | none |
| backend | SQLite | file `/var/lib/recoverabilitylab/control_plane.db` | control plane metadata | local file |
| backend | postgres | `postgres:5432` | `pg_dump`, connection tests | demo DB user (`POSTGRES_USER`/`POSTGRES_PASSWORD` as `DEMO_POSTGRES_*`) |
| backend | seaweedfs (source bucket) | `seaweedfs:8333` | read objects to back up | `backup_repository` identity: read/list only on `company-invoices` |
| backend | seaweedfs (repository bucket) | `seaweedfs:8333` | write backup packages, read manifests, build research fixtures | `backup_repository` identity: read/write/list |
| backend | demo_app | `demo_app:8001` | write pause/resume, health | `INTERNAL_API_TOKEN` (`X-Internal-Token`) |
| backend | verifier | `verifier:8002` | dispatch and poll verifications | `VERIFIER_INTERNAL_TOKEN` |
| backend | research_app | `research_app:8001` | write pause for research backups | `RESEARCH_INTERNAL_APP_TOKEN` (set as `RESEARCH_APP_INTERNAL_TOKEN` in backend) |
| backend | research-postgres, research bucket | `research-postgres:5432`, `seaweedfs:8333` | research backups and connection tests (research mode only) | `research_app` role; `research_workload` identity |
| verifier | seaweedfs (repository) | `seaweedfs:8333` | read packages | `verifier_reader` identity: read/list only |
| verifier | recovery-postgres | `recovery-postgres:5432` | create, restore into and drop per-run databases | `recovery_admin`, `recovery_restore` (non-superuser), `recovery_app` (SELECT only) |
| verifier | recovery-seaweedfs | `recovery-seaweedfs:8333` | per-run restore buckets | recovery identity |
| demo_app | postgres, seaweedfs | `postgres:5432`, `seaweedfs:8333` | its own data | demo DB user; `lab_dev` identity |
| research_app | research-postgres, research bucket | as above | synthetic workload | `research_app` role; `research_workload` identity |
| research-runner | backend | `backend:8000` (`CONTROL_PLANE_BASE_URL`) | runs, scenarios, backups, verifications | `RESEARCH_INTERNAL_TOKEN` |
| research-runner | research-postgres, research bucket, research_app | as above | workload generation and fault injection | `research_app` role; `research_workload` identity |
| storage-init | seaweedfs | `seaweedfs:8333` | create buckets | `lab_dev` identity |

The verification scheduler, ML inference, the evaluation harness and the
experiment report all run **inside `backend`** and add no network connection.

## 4. Environment variables by service

Names only. Values are in `.env`.

| Service | Non-secret configuration | Secret-bearing variables |
|---|---|---|
| backend | `CONTROL_PLANE_DATABASE_URL`, `LOG_LEVEL`, `CORS_ALLOW_ORIGINS`, `DEMO_POSTGRES_HOST/PORT/DB/USER`, `DEMO_S3_ENDPOINT_URL/REGION/BUCKET`, `DEMO_APP_BASE_URL`, `BACKUP_S3_ENDPOINT_URL/REGION`, `BACKUP_REPOSITORY_BUCKET`, `PG_DUMP_PATH`, `PG_DUMP_TIMEOUT_SECONDS`, `BACKUP_WORK_DIR`, `WRITE_PAUSE_LEASE_SECONDS`, `WRITE_PAUSE_DRAIN_TIMEOUT_SECONDS`, `BACKUP_WORKER_ENABLED`, `SCHEDULER_ENABLED`, `SCHEDULER_POLL_SECONDS`, `VERIFIER_BASE_URL`, `VERIFICATION_ENABLED`, `VERIFICATION_TIMEOUT_SECONDS`, `VERIFIER_POLL_SECONDS`, `RESEARCH_MODE_ENABLED`, `RESEARCH_POSTGRES_HOST/PORT/DB/USER`, `RESEARCH_S3_ENDPOINT_URL/REGION/BUCKET`, `RESEARCH_APP_BASE_URL`, `RESEARCH_DATA_DIR`, `RESEARCH_MAX_*`, `ML_ENABLED`, `ML_MODELS_DIR`, `ML_RISK_THRESHOLD_*`, `ML_MIN_*`, `ML_UNCERTAINTY_ENSEMBLE_SIZE`, `ML_MAX_BATCH_SIZE`, `VERIFICATION_SCHEDULER_ENABLED`, `VERIFICATION_SCHEDULER_POLL_SECONDS`, `SCHEDULING_AUTOMATIC_EXECUTION_ALLOWED`, `SCHEDULING_*` cost and limit settings | `DEMO_POSTGRES_PASSWORD`, `DEMO_S3_ACCESS_KEY/SECRET_KEY`, `DEMO_APP_INTERNAL_TOKEN`, `BACKUP_S3_ACCESS_KEY/SECRET_KEY`, `VERIFIER_INTERNAL_TOKEN`, `RESEARCH_INTERNAL_TOKEN`, `RESEARCH_POSTGRES_PASSWORD`, `RESEARCH_S3_ACCESS_KEY/SECRET_KEY`, `RESEARCH_APP_INTERNAL_TOKEN` |
| verifier | `BACKUP_S3_ENDPOINT_URL/REGION`, `BACKUP_REPOSITORY_BUCKET`, `RECOVERY_POSTGRES_HOST/PORT/MAINTENANCE_DB`, `RECOVERY_ADMIN_USER`, `RECOVERY_RESTORE_USER`, `RECOVERY_APP_USER`, `RECOVERY_S3_ENDPOINT_URL/REGION`, `PG_RESTORE_PATH`, `PG_RESTORE_TIMEOUT_SECONDS`, `RESTORED_APP_PORT`, `RESTORED_APP_STARTUP_TIMEOUT_SECONDS`, `VERIFICATION_TIMEOUT_SECONDS`, `VERIFIER_WORK_DIR`, `RESEARCH_FAULT_PREFIX` (empty by default) | `VERIFIER_INTERNAL_TOKEN`, `VERIFIER_S3_ACCESS_KEY/SECRET_KEY`, `RECOVERY_ADMIN_PASSWORD`, `RECOVERY_RESTORE_PASSWORD`, `RECOVERY_APP_PASSWORD`, `RECOVERY_S3_ACCESS_KEY/SECRET_KEY` |
| demo_app, research_app | `POSTGRES_HOST/PORT/DB/USER`, `S3_ENDPOINT_URL/REGION/BUCKET`, `SEED_ON_STARTUP`, `LOG_LEVEL` | `POSTGRES_PASSWORD`, `S3_ACCESS_KEY/SECRET_KEY`, `INTERNAL_API_TOKEN` |
| research-runner | `CONTROL_PLANE_BASE_URL`, `RESEARCH_MODE_ENABLED`, `RESEARCH_APPLICATION_ID`, `RESEARCH_POSTGRES_HOST/PORT/DB/USER`, `RESEARCH_S3_ENDPOINT_URL/REGION/BUCKET`, `BACKUP_TIMEOUT_SECONDS`, `VERIFICATION_TIMEOUT_SECONDS`, `LOG_LEVEL` | `RESEARCH_INTERNAL_TOKEN`, `RESEARCH_POSTGRES_PASSWORD`, `RESEARCH_S3_ACCESS_KEY/SECRET_KEY` |
| postgres, recovery-postgres, research-postgres | `POSTGRES_DB`, `POSTGRES_USER` | `POSTGRES_PASSWORD` (plus `RECOVERY_RESTORE_PASSWORD`, `RECOVERY_APP_PASSWORD` or `RESEARCH_APP_PASSWORD` for the init scripts) |
| seaweedfs, recovery-seaweedfs | bucket names | every identity's access and secret key |
| storage-init | `S3_ENDPOINT_URL`, `S3_REGION`, bucket names, `STORAGE_INIT_TIMEOUT` | `S3_ACCESS_KEY/SECRET_KEY` |
| frontend | build args `VITE_API_BASE_URL`, `VITE_DEMO_API_BASE_URL` | none |

`.env.example` documents all 95 variables that `compose.yaml` references; a
consistency check (no undocumented and no unused variable) passes.

## 5. Persistent volumes and storage paths

| Volume | Mounted in | Path | Holds |
|---|---|---|---|
| `control_plane_data` | backend | `/var/lib/recoverabilitylab` | `control_plane.db`: applications, backups, jobs, verifications, research records, models registry, predictions, policies, plans |
| `backup_work` | backend | `/var/lib/recoverabilitylab/work` | temporary `pg_dump` output during a capture |
| `research_data` | backend | `/var/lib/recoverabilitylab/research` | `datasets/<version>/`, `scheduling_evaluations/<id>/`, `experiment_reports/<id>/` |
| `ml_models` | backend | `/var/lib/recoverabilitylab/models` | model artifacts; the only directory the artifact loader reads |
| `postgres_data` | postgres | `/var/lib/postgresql/data` | demo database |
| `seaweedfs_data` | seaweedfs | `/data` | `company-invoices`, `recoverability-backups`, `research-invoices` |
| `verifier_work` | verifier | `/var/lib/recoverabilitylab/verify` | temporary restore downloads |
| `recovery_postgres_data` | recovery-postgres | `/var/lib/postgresql/data` | per-run restore databases (dropped after each run) |
| `recovery_seaweedfs_data` | recovery-seaweedfs | `/data` | per-run restore buckets (deleted after each run) |
| `research_postgres_data` | research-postgres | `/var/lib/postgresql/data` | research workload database |

Bind mounts (read-only configuration): `./infra/seaweedfs`,
`./infra/recovery_seaweedfs`, `./infra/recovery_postgres`,
`./infra/research_postgres`.

## 6. Connection references (why the API never holds a URL)

An application record stores `database_connection_ref: "demo_postgres"`, not
a connection string. The control plane resolves references server-side from
environment configuration, so a secret can never leak through an API
response, a caller cannot point the lab at an arbitrary host, and rotating a
credential is an environment change.

| Reference | Resolves to | Available when |
|---|---|---|
| `demo_postgres` | demo PostgreSQL | always |
| `research_postgres` | research PostgreSQL | research mode on and a research password configured |
| `demo_s3` | demo object storage | always |
| `research_s3` | research bucket | research mode on and a research secret configured |
| `demo_app_health` | demo app health and write-pause endpoints | always |
| `research_app_health` | research app health and write-pause endpoints | research mode on |

The backup repository and the recovery environment are deliberately **not**
registrable references.

## 7. Object storage identities

| Identity | Permissions | Used by |
|---|---|---|
| `lab_dev` | read, write, list on the demo bucket | demo_app, storage-init |
| `backup_repository` | read/write/list on the repository bucket; read/list on the demo and research buckets | backend backup engine and fixture builder |
| `research_workload` | read, write, list, tagging on the research bucket only | research_app, research-runner |
| `verifier_reader` | read and list on the repository bucket only | verifier |
| recovery identity | the recovery SeaweedFS instance only | verifier |

## 8. Database roles

| Role | Grants |
|---|---|
| demo DB user | full access to `invoicedb` |
| `recovery_admin` | creates and drops per-run databases on recovery-postgres |
| `recovery_restore` | non-superuser, `NOCREATEDB NOCREATEROLE`; owns each per-run database and runs `pg_restore` |
| `recovery_app` | `SELECT` only, granted per run, used by the restored application |
| `research_app` | `USAGE, CREATE` on `public` in `researchdb`; owns that schema; no rights elsewhere |

## 9. Who holds what

| Component | Demo DB | Demo bucket | Repository | Recovery env | Research DB | Research bucket | Control plane API |
|---|---|---|---|---|---|---|---|
| backend (incl. scheduler threads) | yes | read | read/write | **no** | research mode only | research mode only | n/a |
| demo_app | yes | yes | no | no | no | no | no |
| verifier | **no** | **no** | read only | yes | no | no | token-protected inbound |
| research-runner | **no** | **no** | **no** | **no** | yes | yes | yes (token) |
| research_app | **no** | **no** | **no** | no | yes | yes | no |
| frontend / browser | no | no | no | no | no | no | yes (loopback) |

## 10. Model artifact access path

Inference and evaluation load artifacts only from `ML_MODELS_DIR`
(`/var/lib/recoverabilitylab/models`, fixed in `compose.yaml`), only for a
registered model id, only after resolving the path inside that directory and
re-checking the SHA-256 recorded at training time. Joblib executes code when
it loads, so there is no upload endpoint and no request field that accepts a
path.

## 11. Verification scheduler

A thread in `backend` (`rlab-verification-scheduler`). Configuration:
`VERIFICATION_SCHEDULER_ENABLED`, `VERIFICATION_SCHEDULER_POLL_SECONDS`,
`SCHEDULING_AUTOMATIC_EXECUTION_ALLOWED` (false by default),
`SCHEDULING_DEFAULT_COST_SECONDS`, `SCHEDULING_SETUP_OVERHEAD_SECONDS`,
`SCHEDULING_THROUGHPUT_BYTES_PER_SECOND`, `SCHEDULING_PER_OBJECT_SECONDS`,
`SCHEDULING_MIN_HISTORY_SAMPLES`, `SCHEDULING_HISTORY_WINDOW`,
`SCHEDULING_MAX_BUDGET_SECONDS`, `SCHEDULING_MAX_TESTS_PER_PLAN`,
`SCHEDULING_MAX_CANDIDATES`. It dispatches only through the existing Phase 3
verification path and holds no credential of its own.

## 12. API endpoints

74 method-and-path routes under `/api/v1` on `backend:8000`
(<http://localhost:8000/docs> lists them all). Groups: `system` and `health`;
`applications` (+ `connection-options`, `test-connection`, `health`,
`backups`, `backup-policy`); `backups` (+ `statistics`, `manifest`, `logs`,
`verify`, `verifications`, `predict`, `predictions`); `jobs`;
`verifications` (+ `statistics`, `environment`, `checks`, `report`);
`research/*` (20 endpoints; mutations need research mode and
`X-Internal-Token`); `ml/*` (status, models, compare, metrics, activate,
deactivate, predictions); `verification-policies`; `scheduling/*` (status,
candidates, evaluations, plans and their items, approve, execute, cancel,
report). The verifier's `/internal/*` endpoints are not published and require
`VERIFIER_INTERNAL_TOKEN`; the demo app's `/internal/write-pause` and
`/internal/write-resume` require `INTERNAL_API_TOKEN`.

## 13. Credential boundaries that must not be weakened

- The verifier has no production database or production storage credential.
- The research runner has no repository and no demo credential.
- The backup identity is read-only on the source bucket.
- Research mutations require research mode and a token compared in constant
  time; with no token configured they refuse rather than run unauthenticated.
- The browser talks only to the control plane and the demo app, never to a
  database or object store.

If something cannot reach a resource, the question is whether it should be
able to. Do not widen a permission as a troubleshooting shortcut.

## 14. Rotating a credential

1. Change the value in `.env`.
2. `docker compose up -d --force-recreate backend verifier` (and every other
   service that reads the variable).
3. For storage identities, also recreate `seaweedfs` (or
   `recovery-seaweedfs`) so the gateway reloads its identity file.
