# Architecture

RecoverabilityLab is a backup and recovery verification lab. It protects a
demonstration application, captures coordinated backups of it, restores those
backups into an isolated environment to find out whether they actually work,
since Phase 4 generates a labelled research dataset from those real outcomes,
since Phase 5 estimates restore-failure risk, and since Phase 6 decides which
backups to verify within a budget.

## End-to-end data flow

```mermaid
flowchart TB
    subgraph capture["Backup and evidence"]
        bk["Coordinated backup<br/>Phase 2"]
        meta[("Control plane DB<br/>backups, runs, plans")]
        bk --> meta
    end
    subgraph predict["Risk estimation, Phase 5"]
        feat["Pre-test features"]
        inf["Inference<br/>active research model"]
        feat --> inf
    end
    subgraph schedule["Verification scheduling, Phase 6"]
        pol["Verification policy"]
        cand["Candidate discovery"]
        cost["Cost estimation"]
        util["Scheduling utility"]
        plan["Budget-constrained plan"]
        exec["Plan execution<br/>one at a time"]
        pol --> cand
        cand --> cost
        cost --> util
        util --> plan
        plan --> exec
    end
    subgraph verify["Isolated recovery, Phase 3"]
        worker["Existing verification worker"]
        lab["Recovery environment"]
        worker --> lab
    end
    subgraph offline["Offline research"]
        ds["Phase 4 dataset"]
        train["Training, Phase 5"]
        evalh["Scheduling evaluation<br/>harness"]
        ds --> train
        ds --> evalh
    end
    meta --> cand
    meta --> feat
    inf --> util
    exec --> worker
    lab -->|"verdict, measured duration"| meta
    meta -->|"execution history<br/>feeds cost estimates"| cost
    train -->|"explicit activation"| inf
    train -->|"model id"| evalh
```

The feedback loop is deliberate: measured verification durations become the
history the cost estimator reads, and conclusive verdicts can become future
labels. A prediction never feeds back into a verdict.

The central distinction the whole system exists to draw:

> A backup that was **created** is not the same as a backup that is
> **restorable**, which is not the same as an application that **recovered**.

## Services

```mermaid
graph TB
    subgraph host["Developer machine (loopback only)"]
        browser["Browser :5173"]
    end

    subgraph rlab["Network: rlab"]
        frontend["frontend<br/>nginx + React"]
        backend["backend<br/>control plane API :8000"]
        demo["demo_app<br/>invoice application :8001"]
        pg[("postgres<br/>invoicedb")]
        s3[("seaweedfs<br/>company-invoices<br/>recoverability-backups")]
    end

    subgraph research["Profile: research"]
        runner["research-runner<br/>dataset generator"]
        rapp["research_app<br/>synthetic workload :8003"]
        rpg[("research-postgres<br/>researchdb")]
    end

    subgraph recovery["Network: rlab-recovery"]
        rcvpg[("recovery-postgres")]
        rcvs3[("recovery-seaweedfs")]
    end

    verifier["verifier<br/>verification worker"]

    browser --> frontend
    frontend --> backend
    backend --> pg
    backend --> s3
    backend --> demo
    demo --> pg
    demo --> s3

    backend -.->|queues verification| verifier
    verifier -->|read only| s3
    verifier --> rcvpg
    verifier --> rcvs3

    runner -->|control plane API only| backend
    runner --> rpg
    runner --> rapp
    rapp --> rpg
    rapp --> s3
```

`verifier` is the only service attached to both networks. `research-runner`
sits on `rlab` and reaches the backup repository only indirectly, through the
control plane API.

Only four services publish a port, and every published port is bound to
`127.0.0.1`.

| Service | Host port | Purpose |
| --- | --- | --- |
| `frontend` | 5173 | The React UI. |
| `backend` | 8000 | The control plane API. |
| `demo_app` | 8001 | The protected demonstration application. |
| `research_app` | 8003 | The synthetic research workload (research profile only). |

## Network and credential boundaries

```mermaid
flowchart TB
    subgraph host["Windows host, 127.0.0.1 only"]
        browser["Browser"]
    end
    subgraph rlab["Network rlab"]
        fe["frontend"]
        be["backend<br/>control plane + scheduler threads"]
        demo["demo_app"]
        pg[("postgres<br/>invoicedb")]
        s3[("seaweedfs<br/>company-invoices<br/>recoverability-backups")]
        subgraph research["Profile research"]
            rr["research-runner"]
            ra["research_app"]
            rpg[("research-postgres")]
        end
    end
    subgraph recovery["Network rlab-recovery"]
        rcpg[("recovery-postgres")]
        rcs3[("recovery-seaweedfs")]
    end
    ver["verifier<br/>on both networks"]
    browser --> fe
    browser --> be
    browser --> demo
    be -->|"demo DB user"| pg
    be -->|"backup_repository identity:<br/>read source, write repository"| s3
    be -->|"INTERNAL_API_TOKEN"| demo
    be -->|"VERIFIER_INTERNAL_TOKEN"| ver
    ver -->|"verifier_reader: read only"| s3
    ver -->|"recovery roles"| rcpg
    ver -->|"recovery identity"| rcs3
    rr -->|"RESEARCH_INTERNAL_TOKEN"| be
    rr --> rpg
    rr --> ra
    ra --> rpg
```

What each boundary prevents: the verifier cannot touch production data (no
credential for it); the research runner cannot touch production data or the
repository (no credential for either); the backup engine cannot modify source
objects (read-only identity); nothing outside the verifier can reach the
recovery network; the browser reaches only the control plane and the demo
application. [CONNECTIONS.md](CONNECTIONS.md) lists every credential role.

## Volumes

| Volume | Holds |
| --- | --- |
| `postgres_data` | The demonstration application's database. |
| `seaweedfs_data` | Production objects and the backup repository. |
| `control_plane_data` | The control plane SQLite database. |
| `backup_work` | Scratch space for `pg_dump` output during a capture. |
| `recovery_postgres_data` | The isolated recovery database. |
| `recovery_seaweedfs_data` | The isolated recovery object store. |
| `verifier_work` | Scratch space for restoration. |
| `research_postgres_data` | The research database (research profile only). |
| `research_data` | Exported datasets (research profile only). |
| `ml_models` | Trained model artifacts. Also the only directory the artifact loader will read from. |

## The backup path (Phase 2)

```mermaid
sequenceDiagram
    participant API as Control plane
    participant W as Worker
    participant App as demo_app
    participant PG as postgres
    participant S3 as Object storage
    participant R as Backup repository

    API->>W: queue backup job
    W->>App: acquire write pause (leased)
    App-->>W: gate closed
    W->>PG: pg_dump --format=custom
    W->>S3: list and copy objects
    W->>App: release write pause
    W->>R: upload archive, objects, checksums
    W->>R: upload manifest LAST
    W->>API: record COMPLETED
```

Two properties matter here and are preserved by Phase 4:

- **The write pause is leased.** A worker that dies cannot leave the
  application paused indefinitely; the lease expires and writes resume.
- **The manifest is uploaded last.** A package with a manifest is a package
  whose every other artifact already landed.

## The verification path (Phase 3)

```mermaid
sequenceDiagram
    participant API as Control plane
    participant V as verifier
    participant R as Backup repository
    participant RPG as recovery-postgres
    participant RS3 as recovery-seaweedfs

    API->>V: queue verification
    V->>R: read manifest and artifacts (read only)
    V->>V: L1 package integrity
    V->>RPG: L2 database restore
    V->>RS3: L3 object restore
    V->>V: L4 cross-system consistency
    V->>V: L5 application-level checks
    V->>API: PASSED/FAILED/ERROR
    V->>RPG: drop its own recovery database
    V->>RS3: delete its own recovery prefix
```

The verifier holds **no production database credentials** and **no write
permission on production object storage**. It cannot modify a completed backup
package. Cleanup is restricted to resources the run itself created.

`ERROR` means the lab failed. `FAILED` means the backup is bad. Collapsing the
two would corrupt every conclusion drawn from the system.

## The research path (Phase 4)

```mermaid
sequenceDiagram
    participant CLI as research.cli
    participant RN as research-runner
    participant API as Control plane
    participant RPG as research-postgres
    participant RS3 as research bucket
    participant V as verifier

    CLI->>RN: generate --config smoke.json
    RN->>API: create run (plan materialised up front)
    loop per scenario, one at a time
        RN->>RPG: reset and regenerate the group workload
        RN->>RS3: write synthetic invoice documents
        RN->>RPG: inject the scenario's fault, if any
        RN->>API: request a real backup
        API-->>RN: COMPLETED backup id
        opt fixture-derived scenarios
            RN->>API: POST /research/scenarios/{id}/fixture
            API->>API: derive a damaged package from the real one
        end
        RN->>API: POST /research/scenarios/{id}/verify
        API->>API: capture the feature snapshot, then queue
        API->>V: verification request
        V-->>API: real outcome
        RN->>API: record the actual outcome
    end
    RN->>API: finish run
    CLI->>API: export dataset version
```

### Why the snapshot and the verification are one call

`POST /research/scenarios/{id}/verify` captures the feature snapshot, commits
it, requests the verification, then binds the two. Ordering a model's inputs
before its label is therefore structural, not a convention the runner has to
remember. Labelling re-checks it anyway and excludes any row where the
snapshot timestamp is later than the verification start.

### Why fixture construction lives in the control plane

A fixture is derived from a real backup package, which means reading and
writing the backup repository. Giving the runner repository credentials would
undo the credential isolation that makes the lab trustworthy. Instead the
control plane builds the fixture on request, confined to the
`research/fixtures/` and `research/faults/` prefixes, and the runner holds only:

- the research database,
- the research object storage bucket,
- a control plane API token.

That is the same credential shape as the Phase 3 verifier, for the same
reason.

### Workload lineage and groups

Every scenario in a workload group regenerates the same workload from
`derive_seed(run_seed, group_id, "workload")`. The group is therefore a real
lineage: its rows are not independent, and the splitter keeps them together.

### Genuine ERROR outcomes without Docker control

The `VERIFICATION_INFRASTRUCTURE_ERROR` scenario needs a real infrastructure
failure, not a simulated one. Rather than mounting the Docker socket or
stopping containers, the verifier takes a `RESEARCH_FAULT_PREFIX` setting,
empty by default. A package stored under that prefix raises a real
`InfrastructureFailure`, producing a genuine ERROR, which the labeller then
excludes. The package itself is an undamaged copy.

## The prediction path (Phase 5)

Training is offline and operator-driven. Inference is online, advisory, and
writes nothing but its own record.

```mermaid
sequenceDiagram
    participant Op as Operator
    participant CLI as app.ml.cli (in backend)
    participant DS as research_data volume
    participant REG as ml_models volume
    participant DB as Control plane
    participant API as Control plane API
    participant UI as Frontend

    Op->>CLI: train --dataset-version v1
    CLI->>DS: read dataset export
    CLI->>CLI: validate, or refuse with a reason
    CLI->>CLI: fit, select on validation, calibrate, read test once
    CLI->>REG: write artifacts + SHA-256
    CLI->>DB: register model as READY
    Op->>API: POST /ml/models/{id}/activate
    API->>REG: verify checksum
    API->>DB: mark ACTIVE (refuses a FIXTURE model)

    UI->>API: POST /backups/{id}/predict
    API->>DB: load active model record
    API->>REG: load artifact, checksum re-verified
    API->>DB: extract features from existing records
    API->>DB: INSERT ml_predictions
    API-->>UI: probability, risk, uncertainty, flags
    Note over API,DB: The backup row is never written to.
```

## The scheduling path (Phase 6)

The verification scheduler is a third daemon thread in the backend,
`rlab-verification-scheduler`, beside the backup worker and the backup
scheduler. It adds no service. [SCHEDULING.md](SCHEDULING.md) is the full
reference.

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant API as Control plane API
    participant PL as Planner
    participant INF as Inference
    participant DB as Control plane DB
    participant SCH as Scheduler thread
    participant W as Backup and verification worker
    participant V as verifier
    Op->>API: POST scheduling/plans
    API->>PL: generate
    PL->>DB: discover candidates, read history
    PL->>INF: fresh or new predictions (one model)
    PL->>DB: INSERT DRAFT plan and items
    Op->>API: approve, then execute
    API->>DB: reserve, mark RUNNING
    loop each tick
        SCH->>DB: record finished item, check budget, recheck eligibility
        SCH->>DB: request_verification SCHEDULED (item linked)
        W->>V: run the verification job
        V-->>W: verdict
        W->>DB: finalise run, backup readiness
    end
```

Separation of responsibilities:

| Thread | Decides | Never does |
| --- | --- | --- |
| `rlab-backup-scheduler` | when backups are created | anything about verification |
| `rlab-verification-scheduler` | which completed backups are verified, and dispatch order | create backups, restore anything itself, change a verdict |
| `rlab-backup-worker` | executes queued BACKUP and VERIFICATION jobs, one at a time | choose what to verify |

## Research evaluation (Phase 7)

All offline: nothing is restored, and no result exists until a real dataset
and a research model do.

```mermaid
flowchart TB
    ds[("Exported dataset<br/>research_data volume")] --> score["Score held-out rows<br/>registered model artifact"]
    ds --> replay["Replay builder<br/>ONLINE_PARITY features"]
    score --> replay
    replay --> cand["Label-free candidates<br/>estimated cost from training split"]
    replay --> hidden["Hidden outcomes<br/>labels, observed costs"]
    cand --> strategies["Six strategies and ablations<br/>equal pools and budgets"]
    strategies --> planned["Planned metrics"]
    strategies --> dispatch["Live-dispatch replay"]
    hidden --> planned
    hidden --> dispatch
    planned --> report[("scheduling_evaluations/id")]
    dispatch --> report
    report --> exp["app.experiments report<br/>Markdown, JSON, CSV"]
    db[("Control plane DB<br/>scenarios, runs, models, plans")] --> exp
```

## Operations console

React 18 and Vite 6 with TypeScript, styled by Tailwind CSS 4 on CSS-variable
design tokens (dark default, light theme), shadcn-style primitives built on
Radix UI, TanStack Table for inventories, Recharts for charts drawn only from
API data, and Lucide icons. Routes are code-split. The shell polls
`GET /api/v1/health` every 30 seconds for the connection indicator; pages
poll only while work is active. The console holds no credentials and calls
only the control plane and the demo application.

## Data model

```mermaid
erDiagram
    APPLICATIONS ||--o{ BACKUPS : protects
    APPLICATIONS ||--o{ BACKUP_POLICIES : schedules
    BACKUPS ||--o{ VERIFICATION_RUNS : verified_by
    VERIFICATION_RUNS ||--o{ VERIFICATION_CHECKS : records
    RESEARCH_RUNS ||--o{ RESEARCH_SCENARIOS : plans
    RESEARCH_SCENARIOS ||--o| BACKUPS : produced
    RESEARCH_SCENARIOS ||--o{ FEATURE_SNAPSHOTS : captured
    BACKUPS ||--o{ FEATURE_SNAPSHOTS : describes
    DATASET_VERSIONS }o--o{ RESEARCH_RUNS : built_from
    ML_MODELS ||--o{ ML_PREDICTIONS : produced
    BACKUPS ||--o{ ML_PREDICTIONS : estimated_for
    VERIFICATION_POLICIES ||--o{ VERIFICATION_PLANS : generates
    VERIFICATION_PLANS ||--o{ VERIFICATION_PLAN_ITEMS : decides
    BACKUPS ||--o{ VERIFICATION_PLAN_ITEMS : candidate
    VERIFICATION_RUNS ||--o| VERIFICATION_PLAN_ITEMS : executes
```

Migration `0006_verification_scheduling` is purely additive: three new
tables, nothing added to `backups`. A plan item's decision is a reason to
test, not a verdict, and there is no column through which it could become
one. A partial unique index on `verification_plan_items(backup_id) WHERE
reservation_active` makes concurrent reservations of one backup impossible.

Migration `0004_research_dataset` is purely additive: four new tables, no
existing table altered.

Migration `0005_ml_models_and_predictions` is also purely additive: two new
tables and no change to `backups`. A prediction cannot alter a backup's
verification status because there is nowhere for it to write one.

## Security boundaries

| Boundary | Enforced by |
| --- | --- |
| No credentials in API responses | Connection references; the control plane stores named refs, never URLs or secrets. |
| Verifier cannot touch production | No production credentials issued; repository access is read only. |
| Runner cannot touch production | No repository or demo credentials issued; positive ownership assertions on every destructive call. |
| Fault injection is scoped | `assert_research_bucket`/`_database`/`_application`, plus a blocklist backstop. |
| Research mode is opt-in | `RESEARCH_MODE_ENABLED`, false by default; every mutation refuses with HTTP 409 when off. |
| Research mutations are authenticated | `X-Internal-Token`, compared with `secrets.compare_digest`; refused outright when unconfigured. |
| No arbitrary file download | A fixed 14-name allowlist; the dataset version is pattern-checked. |
| No arbitrary SQL | Schema damage comes from a fixed statement table keyed by severity. |
| No arbitrary shell execution | `subprocess` with argument lists, `shell=False`. |
| No Docker socket, no privileged containers | Neither appears anywhere in `compose.yaml`. |
| No arbitrary model loading | Artifacts load only from `ML_MODELS_DIR`, after the path is resolved and confirmed inside it and the recorded SHA-256 re-verified. Joblib executes code on load. |
| No model upload, no training over HTTP | Training is a CLI operation inside the backend container; no endpoint accepts a path or an artifact. |
| A fixture model cannot go operational | The dataset's `is_research_data` flag becomes the model origin; activation refuses FIXTURE. |
| A prediction cannot mark a backup verified | No column on `backups` is written by the inference path. |
| The scheduler cannot restore anything itself | It only creates ordinary Phase 3 verification requests; the worker holds the recovery credentials. |
| A plan never dispatches a backup twice, or one backup from two plans | Item linked to its run in the run's own transaction; process lock on the tick; partial unique index on active reservations. |
| Automatic execution is opt-in twice | Policy `execution_mode = AUTOMATIC` **and** `SCHEDULING_AUTOMATIC_EXECUTION_ALLOWED=true`; both off by default. |
| A fallback plan is never presented as AI-generated | `actual_strategy`, `model_status`, `fallback_reason` and `ai_assisted` are stored and shown; no probability is stored on a fallback plan. |
| Research fixtures never enter operational plans | Always excluded by id prefix and repository prefix; research workload backups need an explicit policy flag and research mode. |
| Scheduling evaluation cannot see labels | Strategies receive label-free candidate records; outcomes are read only after selection. |

## Technology

| Layer | Choice |
| --- | --- |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2.0, Alembic |
| Control plane store | SQLite |
| Protected database | PostgreSQL 16 |
| Object storage | SeaweedFS, S3-compatible, accessed with boto3 |
| Frontend | React 18, Vite 6, TypeScript 5.7 strict, Tailwind CSS 4, Radix UI, TanStack Table 8, Recharts 3, Lucide, pnpm; Vitest for isolated tests |
| Risk prediction | scikit-learn 1.6, pandas, numpy, joblib. CPU only, no GPU, no deep-learning runtime |
| Verification scheduling | Python standard library: greedy utility-per-cost selection and an optional integerised 0/1 knapsack. No reinforcement learning, broker or extra service |
| Orchestration | Docker Compose with profiles |
