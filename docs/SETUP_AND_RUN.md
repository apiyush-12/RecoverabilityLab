# Setup and run: the operational runbook

This runbook takes a fresh Windows 11 machine from nothing to a running
RecoverabilityLab, through backups, verification, research data, model
training, intelligent verification plans and research experiments, to a safe
shutdown. Commands are PowerShell. Each step says **where** it runs:

- **Host** — a PowerShell window on Windows, in the directory shown.
- **Container `<name>`** — through `docker compose exec <name> ...`, typed on
  the host from the repository root. The command itself runs inside that
  container.

Steps are **Required** for a working lab or **Optional**. Research steps are
optional for operating the product but required for the research results.

> **Not yet executed.** Docker Desktop was unavailable throughout
> development, so the Docker commands below are written against the committed
> `compose.yaml` but have never been run. Record what happens in
> [FINAL_CHECKLIST.md](FINAL_CHECKLIST.md). Test commands that do not need
> Docker have been run (see [TESTING.md](TESTING.md)).

`<repo>` below means your clone, for example `D:\RecoverabilityLab`.

---

## Part A — Prerequisites and configuration

### 1. Required software (Required)

| Software | Version | Needed for |
|---|---|---|
| Windows 11 with WSL 2 | current | Docker Desktop's Linux engine |
| Docker Desktop | 4.x with Compose v2 (`docker compose`) | running the stack |
| Git | any recent | cloning |
| Python | 3.12 (3.11+ works for host scripts) | host-side verification scripts |
| Node.js | 22 LTS (20+ works) | optional host-side frontend development |
| pnpm | 9.15.2 via Corepack | optional host-side frontend development |

About 8 GB free disk is enough for images, volumes and a pilot dataset.

### 2. Docker Desktop and Compose (Required)

Host, any directory:

```powershell
docker version            # both Client and Server must be listed
docker compose version    # must print v2.x
```

If `Server` is missing, start Docker Desktop and wait for "Engine running".
If your organisation enforces sign-in, sign in first. See
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#docker).

### 3. Python for host scripts (Required for verification)

Host, any directory:

```powershell
py -3.12 --version
py -3.12 -m pip install --user httpx==0.28.1
```

Only `httpx` is needed by `scripts/verify_*.py`. Everything else runs in
containers.

### 4. Node.js and pnpm (Optional, host-side frontend development only)

Host, any directory:

```powershell
node --version
corepack enable
corepack prepare pnpm@9.15.2 --activate
pnpm --version
```

If `corepack enable` is not permitted, prefix pnpm commands with `corepack`
(for example `corepack pnpm install`). Use pnpm only, never npm or Yarn.

### 5. Repository setup (Required)

Host:

```powershell
git clone <repository-url> <repo>
Set-Location <repo>
```

### 6. Environment file (Required)

Host, `<repo>`:

```powershell
Copy-Item .env.example .env
```

`.env` is git-ignored. Never commit it.

### 7. Required configuration values (Required)

Every credential in `.env.example` ships with a development-only default, so
the lab starts as-is on a disposable machine. For anything else, replace every
`*_PASSWORD`, `*_SECRET_KEY`, `*_ACCESS_KEY` and `*_TOKEN` value. Generate
tokens on the host:

```powershell
py -3.12 -c "import secrets; print(secrets.token_urlsafe(32))"
```

| Must match between services | Variable |
|---|---|
| backend and demo application | `INTERNAL_API_TOKEN` |
| backend and verifier | `VERIFIER_INTERNAL_TOKEN` |
| backend and research runner | `RESEARCH_INTERNAL_TOKEN` |

Defaults that matter: `RESEARCH_MODE_ENABLED=false`,
`SCHEDULING_AUTOMATIC_EXECUTION_ALLOWED=false`,
`VERIFICATION_SCHEDULER_ENABLED=true`. Change host ports (`*_HOST_PORT`) only
if they clash. The full variable inventory is in
[CONNECTIONS.md](CONNECTIONS.md).

---

## Part B — Start the stack

### 8. Validate the configuration (Required)

Host, `<repo>`:

```powershell
docker compose config --quiet
```

No output means the file and `.env` are valid.

### 9. Build and start (Required)

Host, `<repo>`:

```powershell
docker compose up --build -d
docker compose ps
```

Repeat `docker compose ps` until `postgres`, `demo_app`, `backend`,
`recovery-postgres` are `healthy`, `seaweedfs`, `recovery-seaweedfs`,
`verifier` and `frontend` are `running`, and `storage-init` has `exited (0)`.
The first build downloads images and takes several minutes.

### 10. Database migrations (Required, automatic)

The backend entrypoint runs `alembic upgrade head` on every start. To confirm,
from the host in `<repo>`:

```powershell
docker compose exec backend alembic current      # expect: 0006 (head)
docker compose exec backend alembic check        # expect: No new upgrade operations detected
```

### 11. Object-storage initialisation (Required, automatic)

`storage-init` creates the buckets once and exits. Confirm, host, `<repo>`:

```powershell
docker compose logs storage-init
```

The log must list `company-invoices` and `recoverability-backups` (and
`research-invoices`).

### 12. Demo application initialisation (Required, automatic)

The demo app seeds 10 customers, 20 orders and 20 invoice PDFs on start
(idempotent). To re-run the seed, host, `<repo>`:

```powershell
docker compose exec demo_app python -m seed.seed_data
```

It must report `all_invoices_have_objects: true`.

### 13. Browser URLs

| What | Local URL (host) |
|---|---|
| Operations console | <http://localhost:5173> |
| Control plane API docs | <http://localhost:8000/docs> |
| Demo invoice application API | <http://localhost:8001/docs> |
| SeaweedFS S3 endpoint | <http://localhost:8333> |
| Research workload API (research profile only) | <http://localhost:8003> |

The header of the console shows `Control plane: healthy` when the API answers.

---

## Part C — Operate the product

### 14. Register the protected application (Required)

Console: **Applications → Register application**, choose the connection
references `demo_postgres`, `demo_s3`, `demo_app_health`, bucket
`company-invoices`. Or host, `<repo>`:

```powershell
$app = @{ application_id = "invoice-management"; name = "Invoice Management";
          description = "Demo company invoice workload"; environment = "development";
          criticality = "high"; database_type = "postgresql";
          database_connection_ref = "demo_postgres"; storage_type = "s3_compatible";
          storage_connection_ref = "demo_s3"; storage_bucket = "company-invoices";
          health_check_ref = "demo_app_health" } | ConvertTo-Json
Invoke-RestMethod -Method Post -ContentType 'application/json' -Body $app `
  -Uri http://localhost:8000/api/v1/applications
```

### 15. Test database and storage connections (Required)

Console: **Applications → Test connection** and **App health**. Or host:

```powershell
Invoke-RestMethod -Method Post http://localhost:8000/api/v1/applications/invoice-management/test-connection
Invoke-RestMethod http://localhost:8000/api/v1/system/status
```

Every service must report `healthy`.

### 16. Manual backup (Required)

Console: **Backups → Create backup**. Or host:

```powershell
$accepted = Invoke-RestMethod -Method Post -ContentType 'application/json' `
  -Body '{"backup_type": "FULL"}' `
  -Uri http://localhost:8000/api/v1/applications/invoice-management/backups
Invoke-RestMethod "http://localhost:8000/api/v1/jobs/$($accepted.job_id)"
```

Repeat a few times (one backup per application at a time) so later steps have
several candidates.

### 17. Scheduled backups (Optional)

Console: **Backups → Backup policy**. Or host:

```powershell
$policy = @{ enabled = $true; schedule_interval_minutes = 60; retention_days = 30;
             rpo_minutes = 60; rto_minutes = 30 } | ConvertTo-Json
Invoke-RestMethod -Method Put -ContentType 'application/json' -Body $policy `
  -Uri http://localhost:8000/api/v1/applications/invoice-management/backup-policy
```

RPO and RTO are targets, not guarantees; retention deletes nothing.

### 18. Inspect a backup package (Required)

Console: **Backups → backup id** shows metadata, manifest, checksums, object
inventory, logs, prediction history and verification history. Or host:

```powershell
Invoke-RestMethod http://localhost:8000/api/v1/backups/BK-0001
Invoke-RestMethod http://localhost:8000/api/v1/backups/BK-0001/manifest
```

### 19. Recovery verification (Required)

Console: **Backups → Verify**. Or host:

```powershell
Invoke-RestMethod http://localhost:8000/api/v1/verifications/environment
Invoke-RestMethod -Method Post http://localhost:8000/api/v1/backups/BK-0001/verify
```

One verification runs at a time (a second request returns 409).

### 20. Verification report (Required)

Console: **Recovery Verification → run** shows the five validation levels and
every check's evidence. Or host:

```powershell
Invoke-RestMethod http://localhost:8000/api/v1/verifications/VR-0001/report
```

Optional demonstration scenarios (healthy, missing file, corrupted artifact,
infrastructure failure), host, `<repo>`:

```powershell
py -3.12 scripts\scenarios.py --list
py -3.12 scripts\scenarios.py --scenario B
```

### 21. Verification scheduler fallback (Required)

With no model active, a model-based strategy falls back explicitly. Console:
**Verification Scheduler → Generate plan**, then open the plan. Or host:

```powershell
$plan = Invoke-RestMethod -Method Post -ContentType 'application/json' `
  -Body '{"scheduling_strategy": "UNCERTAINTY_AWARE", "verification_budget_seconds": 3600, "maximum_tests_per_plan": 2}' `
  -Uri http://localhost:8000/api/v1/scheduling/plans
$plan | Select-Object plan_id, requested_strategy, actual_strategy, model_status, selected_count
Invoke-RestMethod -Method Post "http://localhost:8000/api/v1/scheduling/plans/$($plan.plan_id)/approve"
Invoke-RestMethod -Method Post "http://localhost:8000/api/v1/scheduling/plans/$($plan.plan_id)/execute"
Invoke-RestMethod "http://localhost:8000/api/v1/scheduling/plans/$($plan.plan_id)/report"
```

Expect `actual_strategy: RULE_BASED`, `model_status: MODEL_UNAVAILABLE`, no
probabilities, and the estimate within the budget.

---

## Part D — Research data and models

### 22. Activate the research environment (Optional; required for research)

Host, `<repo>`: set in `.env`

```ini
RESEARCH_MODE_ENABLED=true
```

and make sure `RESEARCH_INTERNAL_TOKEN`, `RESEARCH_INTERNAL_APP_TOKEN`,
`RESEARCH_POSTGRES_PASSWORD`, `RESEARCH_S3_ACCESS_KEY` and
`RESEARCH_S3_SECRET_KEY` have values. Then, host, `<repo>`:

```powershell
docker compose --profile research up --build -d
docker compose --profile research ps
Invoke-RestMethod http://localhost:8000/api/v1/research/status
```

`research_mode_enabled` must be `true`. The research services use their own
database, bucket and identity and cannot reach the demo data.

### 23. Smoke dataset (Optional; required for research)

Container `research-runner`, typed on the host in `<repo>`:

```powershell
docker compose exec research-runner python -m research.cli validate-config --config research/configs/smoke.json
docker compose exec research-runner python -m research.cli plan --config research/configs/smoke.json
docker compose exec research-runner python -m research.cli generate --config research/configs/smoke.json
docker compose exec research-runner python -m research.cli status --scenarios
```

16 scenarios over 6 workload groups. Each one is a real backup and a real
verification, one at a time.

### 24. Dataset quality validation (Optional; required for research)

```powershell
docker compose exec research-runner python -m research.cli export --dataset-version smoke-v1 --run-id RR-0001
docker compose exec research-runner python -m research.cli validate --dataset-version smoke-v1
```

Read the quality report: both outcome classes present, expected-versus-actual
mismatches investigated, groups disjoint across splits. The smoke run is too
small for research conclusions; it checks the pipeline.

### 25. Full research dataset (Optional; required for research)

Generate the pilot (120 scenarios, 30 workload groups, about 850 MB):

```powershell
docker compose exec research-runner python -m research.cli generate --config research/configs/pilot.json
docker compose exec research-runner python -m research.cli status
```

If interrupted: `python -m research.cli resume --run-id RR-0002` in the same
container. Generate anything larger only after reading the pilot's quality
report (class balance, group count, coverage, storage).

### 26. Dataset export (Optional; required for research)

```powershell
docker compose exec research-runner python -m research.cli export --dataset-version v1 --run-id RR-0002
docker compose exec research-runner python -m research.cli validate --dataset-version v1
```

### 27. Model training (Optional; required for research)

Container `backend`:

```powershell
docker compose exec backend python -m app.ml.cli dataset --version v1
docker compose exec backend python -m app.ml.cli train --dataset-version v1
docker compose exec backend python -m app.ml.cli models
```

Training registers the model as READY, never ACTIVE. It refuses a dataset
that cannot support a defensible model and says why.

### 28. Model evaluation (Optional; required for research)

```powershell
docker compose exec backend python -m app.ml.cli evaluate --model-id ML-0001
docker compose exec backend python -m app.ml.cli compare
```

Compare held-out test metrics against the majority and rule baselines before
activating anything. The console's **Model Management** page shows the same.

### 29. Explicit model activation (Optional; required for ML plans)

```powershell
docker compose exec backend python -m app.ml.cli activate --model-id ML-0001
```

Or **Model Management → Activate** (with a confirmation). Fixture-trained
models are refused.

### 30. Risk prediction (Optional)

```powershell
docker compose exec backend python -m app.ml.cli predict --backup-id BK-0001
```

Or **AI Risk Analysis**. A prediction never changes a verification status.

### 31. Intelligent verification plan (Optional)

Console: **Verification Scheduler → New policy**, then **Generate plan**. Or
host:

```powershell
$body = @{ name = "nightly"; scheduling_strategy = "UNCERTAINTY_AWARE";
           verification_budget_seconds = 3600; maximum_tests_per_plan = 3 } | ConvertTo-Json
Invoke-RestMethod -Method Post -ContentType 'application/json' -Body $body `
  -Uri http://localhost:8000/api/v1/verification-policies
Invoke-RestMethod -Method Post -ContentType 'application/json' -Body '{"policy_id": "VPOL-0001"}' `
  -Uri http://localhost:8000/api/v1/scheduling/plans
```

Expect `ai_assisted: true`, the model version, and per-item probabilities,
uncertainty and explanations.

### 32. Plan approval and execution (Optional)

```powershell
Invoke-RestMethod -Method Post http://localhost:8000/api/v1/scheduling/plans/VP-0002/approve
Invoke-RestMethod -Method Post http://localhost:8000/api/v1/scheduling/plans/VP-0002/execute
Invoke-RestMethod http://localhost:8000/api/v1/scheduling/plans/VP-0002/report
```

The scheduler thread dispatches one verification at a time. A running
verification is never stopped to honour an estimate; overruns are reported.

### 33. Research baseline comparison (Optional; research)

Container `backend`. Choose weights on validation, then evaluate once on test:

```powershell
docker compose exec backend python -m app.scheduling.cli tune --dataset-version v1 --model-id ML-0001
docker compose exec backend python -m app.scheduling.cli evaluate --dataset-version v1 --model-id ML-0001 --split test --evaluation-id eval-v1-test --resampling GROUP_BOOTSTRAP
docker compose exec backend python -m app.scheduling.cli evaluations
```

Default `--feature-availability ONLINE_PARITY` uses only what the live planner
can see. Results appear on **Research Evaluation**.

### 34. Experiment report (Optional; research)

```powershell
docker compose exec backend python -m app.experiments config
docker compose exec backend python -m app.experiments report --report-id pilot-v1
```

Writes `report.md`, `report.json` and CSVs to
`/var/lib/recoverabilitylab/research/experiment_reports/pilot-v1/` in the
backend container. Sections without data are marked PENDING.

---

## Part E — Monitoring, maintenance and shutdown

### 35. Service logs

Host, `<repo>`:

```powershell
docker compose logs -f backend verifier
docker compose logs --tail 200 demo_app
docker compose --profile research logs -f research-runner
docker compose logs backend | Select-String "verification-scheduler|Plan item"
```

The console's **Jobs and Logs** page shows each job's sanitised log.

### 36. Troubleshooting commands

Host, `<repo>`:

```powershell
docker compose ps
docker compose config --quiet
Invoke-RestMethod http://localhost:8000/api/v1/health
Invoke-RestMethod http://localhost:8000/api/v1/system/status
Invoke-RestMethod http://localhost:8000/api/v1/verifications/environment
Invoke-RestMethod http://localhost:8000/api/v1/scheduling/status
Get-NetTCPConnection -LocalPort 8000 -ErrorAction SilentlyContinue
py -3.12 scripts\verify_all.py
```

`scripts/verify_all.py` runs the phase checks in order and writes a summary to
`verification-reports/`; add `--execute-plans`, `--include-research` or
`--include-ml --allow-model-activation` only when you mean them. Symptoms and
fixes: [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

### 37. Safe shutdown

Cancel or let finish any RUNNING verification plan first (a plan stopped
mid-run becomes INTERRUPTED and keeps its reservations). Host, `<repo>`:

```powershell
docker compose --profile research stop
```

or remove containers while keeping every volume:

```powershell
docker compose --profile research down
```

**Never** add `-v` unless you intend to delete every database, object, backup,
dataset and model in the lab.

### 38. Restart without data loss

Host, `<repo>`:

```powershell
docker compose up -d                       # core stack
docker compose --profile research up -d    # if you use research
```

Named volumes keep registrations, backups, verification history, plans,
datasets and models. On start the backend marks work left mid-flight as
INTERRUPTED (never as succeeded) and interrupted plans wait for `execute` or
`cancel`.

### 39. Data preservation and export

Host, `<repo>`, with the stack running:

```powershell
New-Item -ItemType Directory -Force exports | Out-Null
docker compose cp backend:/var/lib/recoverabilitylab/control_plane.db exports/control_plane.db
docker compose cp backend:/var/lib/recoverabilitylab/research/datasets exports/datasets
docker compose cp backend:/var/lib/recoverabilitylab/research/scheduling_evaluations exports/scheduling_evaluations
docker compose cp backend:/var/lib/recoverabilitylab/research/experiment_reports exports/experiment_reports
docker compose cp backend:/var/lib/recoverabilitylab/models exports/models
```

Copy `control_plane.db` while no job is running, so the SQLite file is
consistent. `exports/` is yours to archive; keep it out of Git (datasets and
model artifacts are reproducible from configurations and seeds, which are
committed).

---

## Host-side development (no Docker)

Backend tests, host, `<repo>\backend`:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:PYTHONPATH = ".;../shared"
.\.venv\Scripts\python.exe -m pytest
```

Verifier, research and demo application suites: in each directory, install
its `requirements-dev.txt` and run `python -m pytest`. Frontend, host,
`<repo>\frontend`:

```powershell
corepack pnpm install --frozen-lockfile
corepack pnpm run build
corepack pnpm test
corepack pnpm dev        # http://localhost:5173, expects the API at http://localhost:8000
```

Migrations against a scratch database, host, `<repo>\backend`:

```powershell
$env:CONTROL_PLANE_DATABASE_URL = "sqlite:///./scratch.db"
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic check
Remove-Item Env:CONTROL_PLANE_DATABASE_URL
```

## Command reference

| CLI (container) | Subcommands |
|---|---|
| `python -m research.cli` (research-runner) | `validate-config`, `plan`, `generate`, `status`, `resume`, `export`, `split`, `validate`, `cleanup` |
| `python -m app.ml.cli` (backend) | `status`, `dataset`, `train`, `models`, `evaluate`, `compare`, `activate`, `deactivate`, `predict`, `verify-artifact` |
| `python -m app.scheduling.cli` (backend) | `status`, `policies`, `candidates`, `plan`, `plans`, `explain`, `approve`, `execute`, `report`, `cancel`, `tune`, `evaluate`, `evaluations` |
| `python -m app.experiments` (backend) | `config`, `report` |
| `python scripts/verify_all.py` (host) | runs `verify_phase1.py` … `verify_phase6.py` in order |
