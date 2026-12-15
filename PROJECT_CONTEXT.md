# RecoverabilityLab — Project Context & Implementation Roadmap

> **Project:** RecoverabilityLab: Uncertainty-Aware Intelligent Cloud Backup Verification and Recovery  
> **Purpose of this file:** Persistent project context and implementation contract for Claude Code.  
> **Status:** Phases 1-7 implemented (Phase 7 runtime validation prepared, not executed). Docker-independent tests, migrations and the frontend build pass. All Docker-dependent runtime behaviour, the research dataset, any trained operational model, any executed verification plan and any scheduling experiment remain unverified. See Section 13 and `docs/FINAL_CHECKLIST.md`.  
> **Development strategy:** Backend first, basic functional UI alongside each phase, feature-by-feature delivery, modern UI only after the core workflow is complete.

## 1. Project overview

RecoverabilityLab is a research-oriented cloud backup and recovery verification platform. It manages coordinated backups of application databases and files, estimates the risk that a recovery point will fail, prioritizes actual restore tests within a limited resource budget, and verifies selected backups in an isolated environment.

The project is not simply another file backup tool. Its central question is whether a backup can restore a **working application**, including the relationships between databases, stored files, and application services.

Example: An invoice-management application stores order records in PostgreSQL and invoice PDFs in S3-compatible object storage. A backup of both storage systems may complete successfully, yet the restored database may reference a missing invoice. Individual backup operations and checksums can pass while the application is unusable for a required function. RecoverabilityLab must expose that problem with evidence.

### 1.1 Problem statement

Enterprise backup systems can create and store backups without necessarily establishing application-level recoverability. Full restore testing across numerous recovery points and dependent services can consume significant compute, storage, and time. Conventional verification schedules may not select the most informative or high-risk recovery points under resource constraints.

The proposed research problem is to design and evaluate an AI-assisted framework that prioritizes recovery verification using pre-test backup metadata, estimated failure risk, prediction uncertainty, application dependencies and a limited testing budget, then verifies application-level recovery in an isolated environment.

### 1.2 Research contribution

The proposed contribution is **uncertainty-aware, resource-constrained restore-test selection** for multi-service application backups. Automated restore testing, backup storage, dependency mapping, and AI-assisted recovery already exist in research and commercial products; do not claim to invent these individually. The novelty of the proposed selection policy must be established through a focused prior-art review and reproducible comparison with baselines.

Research hypothesis: under equal verification resources, a risk-and-uncertainty-aware scheduler with application-aware features can identify more unrecoverable backups than random, periodic/newest-first, or risk-only test selection. This is a hypothesis, not a promised result. Report negative results honestly.

### 1.3 Objectives

1. Create real coordinated PostgreSQL and object-storage backup packages with manifests and integrity metadata.
2. Restore selected backups into disposable, isolated environments and validate file integrity, database consistency and application functions.
3. Generate a reproducible dataset using controlled faults and real restore outcomes.
4. Train and evaluate a classifier that estimates restore-failure probability from pre-test metadata; estimate uncertainty separately.
5. Schedule restore tests under explicit budgets using risk, uncertainty, application importance, dependency information and estimated cost.
6. Provide an operational web console with real job controls, results and audit history.
7. Measure the proposed scheduling method against fair baselines and document its limitations.

## 2. Product scope and users

### 2.1 Primary user and usage

The primary user is an IT administrator, backup engineer, or cloud operations engineer. They register a protected application, configure authorized storage connections and a backup policy, initiate or schedule backups, inspect metadata, request restore verification, and review recovery readiness. They can inspect verified recovery points for a later approved recovery operation.

For the college implementation, one local lab organization and one invoice-management workload are sufficient initially. A second simulated application can be introduced for research generalization. Do not connect to any actual company infrastructure, use employer data, or request real enterprise credentials for the MVP.

### 2.2 MVP scope

- Demo invoice application: PostgreSQL, object storage, lightweight API; sample orders and PDF invoices, with synthetic data only.
- Real local cloud-style backup repository, backup inventory, manifests and checksums.
- Coordinated backups via an application write gate; manual trigger first, then scheduled backup jobs.
- Isolated restoration of PostgreSQL and arbitrary stored objects; restored application instance and read-only validation checks.
- Job lifecycle, logs, verification reports, and clear distinction between prediction and evidence.
- Controlled fault injection in lab copies, labeled dataset generation, ML training and inference.
- Budget-aware verification planner, actual execution of selected jobs, and reproducible evaluation.
- Basic React UI integrated incrementally with the backend. The interface is an operational console, not a mock-only dashboard.

### 2.3 Explicit non-goals until the MVP is complete

No real production failover, arbitrary company integrations, production-grade multi-tenant SaaS, multi-cloud orchestration, Kubernetes, distributed queues, enterprise agents, ransomware removal, incremental backup chains, autonomous LLM recovery agents, billing, or elaborate design system. No automatic destructive recovery actions. A lab-only recovery to a newly created target is supported by the isolated restore workflow; an approved production recovery path is a future integration, not a feature to pretend is implemented. AWS S3 integration and modern UI redesign are optional after the research MVP works. Docker on one host provides lab separation, not a claim of enterprise-grade isolation or disaster resilience.

## 3. Architecture and data boundaries

```mermaid
flowchart TD
    A[IT Administrator] --> UI[React Operations Console]
    UI --> API[FastAPI Control Plane]
    API --> J[Persistent Job Worker and History]
    API --> C[(Control Metadata DB)]
    subgraph Source[Customer Lab - Source Environment]
        APP[Invoice Application API]
        DB[(PostgreSQL)]
        OBJ[(S3-compatible Object Storage)]
        APP --> DB
        APP --> OBJ
        AG[Authorized Backup Connector]
        DB --> AG
        OBJ --> AG
    end
    J --> AG
    AG --> V[(Separate Backup Repository)]
    AG -. pre-test metadata .-> C
    C --> ML[ML Risk and Uncertainty Estimator]
    ML --> S[Budget-aware Test Planner]
    S --> J
    subgraph Sandbox[Disposable Recovery Environment]
        W[Restore Verification Worker]
        RDB[(Test PostgreSQL)]
        ROBJ[(Test Object Storage)]
        RAPP[Restored Application API]
        T[Integrity and Application Tests]
        W --> RDB
        W --> ROBJ
        RDB --> RAPP
        ROBJ --> RAPP
        RAPP --> T
        RDB --> T
        ROBJ --> T
    end
    J --> W
    V --> W
    T -. redacted evidence .-> C
    C --> REPORT[Reports and Audit History]
    REPORT --> API
    C -. offline labeled data .-> TRAIN[Train and Evaluate Candidate Models]
    TRAIN -. approved model artifact .-> ML
```

**Data plane:** original application data travels through the authorized connector to the backup repository, and from there to the recovery worker. Do not route raw files or database dumps through the control API or ML model. In a future enterprise edition, run the data plane inside an approved customer environment using restricted identities and customer-controlled storage.

**Control plane:** receives application configuration, backup metadata, job instructions, risk predictions and redacted verification evidence. The browser only talks to FastAPI; no direct database or object-store access from UI. The operational scheduler executes jobs; the research test planner chooses which backups should be verified. Keep these responsibilities separate.

**Recovery environment:** each test gets a unique run ID, new PostgreSQL instance/volume, separate object storage instance or adequately restricted namespace/credentials, and a test copy of the compatible invoice API. Restrict production access and outbound side effects. Never restore into the source database or bucket. Test resources are cleaned up on success/failure with bounded timeouts; retain evidence, not restored customer data by default.

## 4. End-to-end workflow

1. Administrator registers the application, storage dependencies and validation policy (configured demo connector in the first phase).
2. Administrator initiates a backup or configures a schedule and recovery objectives. RPO = acceptable data-loss window; RTO = acceptable recovery duration. These are policy goals, not guaranteed results.
3. Backup worker establishes a consistent capture boundary. Block relevant demo application writes and wait for in-flight writes to finish; take PostgreSQL dump and copy object data; release the write gate in a `finally` path. No external writes are assumed for the controlled lab.
4. Worker creates a backup manifest, checksums, inventory, timing information and completion marker. An incomplete backup is never eligible for restore testing.
5. Repository stores backup artifacts separately from source storage. Control metadata records status and pre-test features.
6. Model estimates failure probability and uncertainty for eligible backups. When no validated model exists, clearly display unavailable predictions and use an explicitly labeled deterministic fallback planner.
7. Planner selects a set of backups within a defined verification budget. The operator can also manually request a verification subject to policy.
8. Worker restores the selected backup in an isolated environment, validates integrity, restores PostgreSQL, restores object data and starts the test application.
9. Validator runs required application-specific checks; records per-check evidence, elapsed time, failures and actual resource usage.
10. Dashboard shows verified, failed, inconclusive, or untested states separately from backup-job status and predicted risk.
11. Completed, conclusive verification results may be used as ground-truth labels in offline ML training. Deploy a new model only after evaluation; never update weights automatically on each job.
12. Operators can review verified recovery points. A production recovery would require a separate target, impact review, explicit approval and post-recovery validation; it is outside the MVP.

## 5. Technology stack (implementation baseline)

| Layer | Technology | Purpose |
|---|---|---|
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic | Typed APIs, orchestration and validation |
| Operational metadata | SQLite, SQLAlchemy, Alembic | Persistent job, backup, report and experiment records; single lab controller |
| Demo application | Separate small FastAPI service | Invoice CRUD and file retrieval; source and restored instances |
| Source database | PostgreSQL, `pg_dump`, `pg_restore` | Real database backup/restore |
| Object storage | SeaweedFS S3-compatible service, Boto3 | Source objects, dedicated backup repository and test object storage |
| Job execution | Dedicated Python worker using durable DB-backed job records | Background operations, logging, timeouts, retries where safe |
| Scheduling | Simple periodic worker/CLI or lightweight scheduler | Backup timing and verification execution; avoid a broker initially |
| Lab infrastructure | Docker, Docker Compose, Docker CLI or SDK | Repeatable source environment and ephemeral recovery environments |
| Frontend | React, Vite, TypeScript, plain CSS initially; pnpm | Simple usable operations console, API integration |
| ML | pandas, NumPy, scikit-learn, joblib | Dataset preparation, logistic regression, Random Forest, model artifacts |
| Tests | pytest; focused API/integration tests; frontend build check | Verify each phase with minimal sufficient tests |
| Version control | Git | Incremental reviewable changes |
| Optional after MVP | AWS S3 via Boto3; Tailwind/shadcn UI | Cloud-backed storage demo and visual redesign |

Use compatible pinned dependency versions and supported container images at setup time. Do not use floating `latest` tags in the committed Compose configuration. Prefer Python 3.12 to reduce library compatibility risk; verify availability before initializing. A root `.env.example` documents settings; actual `.env`, credentials, data, backup packages and model artifacts should be ignored by Git. Store credentials locally with restricted access, never in frontend code or logs.

Run the job worker on the local host initially if that simplifies safe Docker orchestration. Avoid mounting the host Docker socket into the internet-facing API; Docker access is highly privileged. The Compose stack and worker are for a trusted development machine only. Use loopback-bound services by default. Add local admin access control or restrict to a single trusted local user; do not claim multi-tenant authentication is implemented if it is not.

## 6. Suggested repository layout

This structure is a guide, not a mandate to create empty files or future modules in Phase 1. Introduce modules only when they are needed. Preserve existing conventions if a repository already exists.

```text
recoverabilitylab/
  PROJECT_CONTEXT.md
  README.md
  .env.example
  .gitignore
  compose.yaml
  backend/
    pyproject.toml
    app/
      main.py
      config.py
      db/
      api/
      services/             # Backup, verification, scheduling as phases progress
      workers/
    tests/
  demo_app/
    app/
    seed/                   # Synthetic orders and invoice files
  frontend/
    package.json
    src/
      api/
      pages/
      components/
  research/                 # Introduce from Phase 4
    scenarios/
    datasets/               # Generated outputs excluded from Git
    training/
    experiments/
  docs/
    progress.md             # Phase status and test evidence
  scripts/                  # Only scripts needed to run the current implementation
```

Use separate source/demo DB credentials and controller DB settings. Persist job state in SQLite with transaction-safe claiming (one worker initially, WAL/busy timeout if concurrent access requires it). Do not treat HTTP request completion or an in-memory background task as durable backup completion. Use clear state transitions and handle interrupted jobs. Avoid unnecessary microservices, generic plugin frameworks, or complex abstractions.

## 7. Data and API contracts

### 7.1 Minimal domain records

| Record | Essential fields |
|---|---|
| Application | id, name, source type, configured dependency references, criticality, validation policy version, compatible app image/version |
| Backup | id, application_id, created_at, capture boundary, repository reference, manifest digest, bytes, object_count, duration, backup_status |
| Backup feature snapshot | backup_id, feature_timestamp, feature_schema_version, pre-test features (historical signals as of that time only) |
| Job | id, type, target_id, state, created_at, started_at, finished_at, sanitized error, idempotency key where useful |
| Verification run | id, backup_id, job_id, policy version, restore environment ID, verdict, elapsed time, per-check evidence, measured cost |
| Prediction | backup_id, model_version, prediction_timestamp, failure_probability, uncertainty_score, feature_snapshot_id |
| Verification plan | id, budget and units, policy/version, candidate set, ranked decisions, selected backup IDs, estimated costs, actual consumption |

Use UTC timestamps, stable IDs, explicit units, and documented schemas. No raw credentials or file contents in metadata. A backup may have multiple verification runs; keep historical evidence and its validation policy version rather than overwriting it. Expose latest relevant verification status in inventory.

### 7.2 Separate status concepts

- Backup state: `PENDING`, `RUNNING`, `COMPLETED`, `FAILED`.
- Job state: `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED` (only expose cancellation once implemented).
- Verification verdict: `UNTESTED` (derived if no runs), `PASSED`, `FAILED`, `INCONCLUSIVE`. A worker outage, timeout or missing test infrastructure may be inconclusive, not proof of a bad backup.
- AI prediction: probability/uncertainty with model version, or `UNAVAILABLE`.

A successful verification job may produce a `FAILED` verification verdict: the job itself ran successfully and found a real application problem. A passing test is evidence for the specific backup, environment and required policy at the test time, not a permanent guarantee.

### 7.3 API outline (add incrementally)

| Phase | Endpoint | Purpose |
|---|---|---|
| 1 | `GET /health`, `GET /applications`, `POST /applications` | Health and demo application registration |
| 2 | `POST /backups`, `GET /backups`, `GET /backups/{id}` | Start and inspect real backup jobs |
| 2 | `GET /jobs/{id}`, `GET /jobs/{id}/logs` | Job status and sanitized logs |
| 3 | `POST /backups/{id}/verify`, `GET /backups/{id}/verifications`, `GET /verifications/{id}` | Execute and inspect isolated verification |
| 5 | `GET /backups/{id}/risk` | Versioned ML predictions or unavailable state |
| 6 | `POST /verification/plans`, `GET /verification/plans/{id}`, `POST /verification/plans/{id}/execute` | Preview and execute a verification plan |
| 7 | `GET /experiments/results` | Read reproducible research results |

These are proposed interfaces. Implement only the current phase. Validate inputs and IDs; long-running jobs should return a job identifier (e.g., HTTP 202) rather than block until completion. Poll job status in the basic UI. Return real results and meaningful errors; never simulate successful operations or display invented ML probabilities as live data.

## 8. Backup, restore and validation technical specification

### 8.1 Backup artifact format

```text
backups/<application-id>/<backup-id>/
  database.dump
  objects/<encoded-safe-object-key> ...
  manifest.json
  completion.json
```

Use a consistent, reversible object-key representation; do not join untrusted keys directly into filesystem paths. The manifest records backup ID, capture timestamps, app/schema version, backup tool version, DB archive checksum and size, object inventory (original key, stored location, size, SHA-256), and required dependencies. Use streamed hashing and transfers. Preserve original object keys and relevant metadata for the supported connector; do not promise preservation of arbitrary filesystem permissions or attributes. Record manifest digest in control metadata, verify it on read, and commit the completion marker only after artifact upload and integrity checks succeed. A protected manifest is essential: a checksum is not proof against an attacker who can change both data and manifest. Enterprise-grade encryption, immutable vaults and cryptographically signed manifests are future hardening unless actually implemented; do not mislabel a local bucket as an encrypted immutable vault.

### 8.2 Isolated restore execution

- Validate the completed backup manifest and its recorded digest before use; enforce expected application and test policy versions and limits.
- Provision uniquely named test resources and verify readiness. Use pinned compatible PostgreSQL and demo API versions; generate isolated credentials and routes. Use run-specific Docker labels and cleanup only resources owned by the current run.
- Download/stream and verify the DB archive; execute `pg_restore` against the empty test DB with appropriate error handling, e.g., `--exit-on-error`. Do not interpolate credentials or commands into shell strings. Check exit code and sanitized logs.
- Restore objects into test storage with original object keys, then independently read back and hash restored bytes and compare with the manifest. Verify expected sizes and counts. Record missing objects and mismatches.
- Start the isolated test API against the restored dependencies. Keep real external side effects disabled. Use read-only test endpoints and restricted network access.
- Execute checks, save per-check evidence and measured durations, derive verdict, and tear down resources even after errors. On infrastructure failure return `INCONCLUSIVE` where appropriate. A missing expected artifact or deterministic application failure attributable to the backup yields `FAILED`.

### 8.3 Validation layers

| Layer | Checks |
|---|---|
| L1: Byte integrity | Manifest integrity, file existence, SHA-256 and size of restored objects, expected object inventory |
| L2: Format and database validity | PostgreSQL restore, expected schema and constraints, optional bounded PDF/image parsing, safe ZIP validation if later added |
| L3: Application consistency | Query invoice records, check each required object reference, verify expected object contents/versions when specified, call restored API to read orders and invoices |

Any ordinary binary object can be copied and checked byte-for-byte, including PDF, images, videos and unknown formats. Deep content validity requires a supported parser; application semantics require workload-specific validation. Do not execute untrusted restored programs, macros or unsafe archives. Protect test jobs against path traversal, oversized input, excessive decompression, and unbounded execution; keep arbitrary database dumps outside the trusted demo scope.

### 8.4 Real lab example (illustrative)

The source invoice application has orders 101, 102, 103 and matching invoice PDFs. Create healthy recovery point BK-001. Then introduce a controlled missing-reference fault in a separate lab copy: a new order 104 references `invoices/104.pdf`, but that object was never uploaded. Capture recovery point BK-002. All *present* objects and the database archive have valid checksums. The restore operation can succeed, but the application consistency check discovers the missing PDF and marks BK-002 as `FAILED`. This fault must not be introduced into real company infrastructure.

Example report (illustrative, not a measured result):

```json
{
  "backup_id": "BK-002",
  "verification_run_id": "VR-002",
  "verdict": "FAILED",
  "checks": [
    {"name": "database_restore", "status": "PASS"},
    {"name": "object_integrity", "status": "PASS"},
    {"name": "invoice_reference_consistency", "status": "FAIL", "missing_count": 1},
    {"name": "application_invoice_retrieval", "status": "FAIL"}
  ],
  "duration_seconds": 42
}
```

## 9. AI/ML research specification

### 9.1 Task and model

Binary supervised classification: estimate `P(verification_failure | information available before testing)` for a specific recovery point and validation policy. Start with logistic regression as a baseline and Random Forest as the primary candidate. Use calibrated probabilities where appropriate; compare candidates on held-out data rather than assuming Random Forest wins. Uncertainty is an additional estimate (e.g., disagreement among independently resampled models); it is not an automatic calibrated confidence interval from Random Forest. Document the chosen method and limitations. Optional later: gradient boosting and out-of-distribution detection if justified by evidence.

### 9.2 Example input and output

```json
{
  "backup_size_mb": 520.0,
  "size_change_pct": 12.1,
  "backup_duration_sec": 34.2,
  "object_count": 150,
  "object_count_change_pct": -8.0,
  "backup_age_hours": 6.0,
  "job_warning_count": 1,
  "prior_verified_failure_rate": 0.15,
  "schema_version_changed": true,
  "dependency_count": 2,
  "capture_time_skew_sec": 3.0
}
```

```json
{
  "backup_id": "BK-002",
  "model_version": "rf-v1",
  "failure_probability": 0.72,
  "uncertainty_score": 0.21,
  "recommended_action": "CONSIDER_FOR_VERIFICATION"
}
```

All values above are fictional examples. Backup ID, fault-injection category, dataset split, post-restore failure counts, test result, and any information unavailable before selection must not become predictive features. Historical aggregates must use only earlier outcomes. Unknown history should be explicitly represented, not silently imputed as known-good. Do not send source customer documents to the model. Probability of failure is distinct from uncertainty and operational status.

### 9.3 Dataset strategy

No suitable public dataset with complete multi-service restore outcomes has been established in the project context. Public datasets such as Backblaze Drive Stats (https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data), Alibaba Cloud Block Traces (https://github.com/alibaba/block-traces) and Alibaba Cluster Data (https://github.com/alibaba/clusterdata) can inform secondary workload simulations, but do not supply the required recovery labels. They are not required for the first implementation.

Build a reproducible custom benchmark: generate realistic synthetic workloads, create real backup packages, capture metadata before testing, introduce controlled failures, and run actual restore validation for ground truth. Start with 50–100 scenarios for pipeline debugging, then aim for 1,000–2,000 only if runtime and storage permit; justify actual sample size and report class balance, coverage, runtime and limitations. Use seed-controlled scenario generation and clean up artifacts after retaining needed evidence. Keep both healthy and failed cases with overlapping metadata, including healthy anomalies and failures with normal-looking metadata.

Fault scenarios: normal, missing referenced object, corrupted archive, broken reference, mismatched database/object capture versions, incompatible application/schema version, invalid supported file format. A stale but internally consistent recovery point may pass recoverability checks yet violate a separate freshness policy; do not conflate these labels. Include infrastructure failures separately as inconclusive; exclude them from binary training labels unless resolved. Never manufacture labels solely from injection settings; run the validator.

Use grouped workload/scenario and/or chronological splits with train, validation/calibration, and final held-out sets. Related variants must not leak across splits. Hold out unfamiliar fault patterns for a separate generalization experiment. Save scenario seeds, feature schema, dataset version, model parameters, split IDs and test outcomes. Only load trusted locally produced model artifacts.

### 9.4 Intelligent scheduling

Inputs: candidate backup IDs, predicted risk `p`, uncertainty `u`, criticality `I`, estimated verification cost `c`, budget `B`, dependency-related features, eligibility and policy constraints. Start with a transparent heuristic:

```text
priority_i = (p_i * I_i + lambda * u_i) / max(c_i, epsilon)
```

This is a proposed testable heuristic, not a proven optimum. Define `I` on a documented scale, normalize uncertainty, set positive cost in seconds or compute-seconds, and tune `lambda` on validation data only. Choose dependency-aware features such as capture-time skew, dependency count and known configuration changes, not restore outcomes. Compare dependency-aware and feature-ablated variants. Include mandatory policy checks and aging/fairness rules if needed so low-risk backups are not permanently starved; enforce the same mandatory constraints across comparison methods.

Select feasible candidates within the configured total estimated budget with a deterministic tie-breaker. Initially run serially to simplify measurement. Recompute remaining budget from actual execution cost; apply per-job time limits and do not start jobs that cannot fit according to policy. Record budget overruns separately (estimates are not guarantees). Plan preview must identify selected, skipped and reason/cost for each candidate. Missing ML predictions trigger a labeled fallback or explicit unavailable response, never fabricated scores. Actual restore tests, not ML, determine verification verdicts.

### 9.5 Evaluation protocol

- **Baselines:** random (multiple seeds), newest-first or fixed periodic selection, risk-only selection, and proposed uncertainty-aware policy; optional transparent rules baseline. Use the same candidates, test evidence, eligibility rules, budgets and test-cost accounting for all methods.
- **Prediction metrics:** PR-AUC, ROC-AUC where meaningful, precision/recall, confusion matrix, Brier score and calibration plots. Evaluate uncertainty behavior on unseen fault patterns; use confidence intervals where sample size permits.
- **Scheduling metrics:** number/recall of genuine restore failures found within budget, failures per compute-minute, total measured test cost, test coverage, high-criticality failures found, and overrun rate. Compare at multiple equal time/compute budgets; optionally report equal test-count results as a secondary comparison.
- **Restore metrics:** per-stage elapsed time, success rate and consistency violations. Sandbox recovery duration is not a measured production RTO. Record inconclusive tests separately.
- Use pre-labeled held-out recovery cases for reproducible offline policy comparisons. Perform live verification of at least representative selected cases to validate end-to-end behavior. Do not reveal the held-out outcomes to the ranking algorithms. Keep test outcomes hidden until evaluation, and use the same measured costs for fair replay. Report actual findings, including failure to outperform baselines and limited synthetic-to-enterprise generalization.

## 10. Frontend requirements (backend-first)

Keep React minimal and functional. Use a sidebar, compact tables, forms, status badges and job detail panels. Do not spend early phases on design systems, custom animation, bento-grid layouts, or mock dashboard cards. Every visible action must call a working backend endpoint. Add loading, empty, error and pending states; poll running jobs; disable duplicate actions where needed. Label unimplemented features as unavailable or omit them. Never substitute hardcoded metrics for real data.

| Phase | Basic UI added |
|---|---|
| 1 | Application inventory, connection/health status and simple demo data view |
| 2 | Create Backup, backup inventory, job details and logs |
| 3 | Verify Backup, verification history, per-check report and elapsed time |
| 4 | Minimal lab-only scenario/dataset progress or report view if useful; CLI is sufficient for bulk research jobs |
| 5 | Risk probability, uncertainty, model version and unavailable state in inventory |
| 6 | Budget form, plan preview, selection reasons and execute/monitor controls |
| 7 | Experiment comparison, final usability fixes and optional modern UI redesign |

Illustrative final screen (not actual system data):

```text
RecoverabilityLab                         Local lab | API connected
Applications | Backups | Verification | Research | Reports
------------------------------------------------------------------
Invoice Management          [Create Backup]  [Plan Verification]
Backup      Backup status   Verification    Predicted risk   Action
BK-001      COMPLETED       PASSED          0.12             Report
BK-002      COMPLETED       FAILED          0.72             Report
BK-003      COMPLETED       UNTESTED        Unavailable      Verify
------------------------------------------------------------------
Selected: BK-002 / VR-002
Database restore      PASS
Object integrity      PASS
Application reference FAIL: 1 missing invoice
Final verdict         FAILED
------------------------------------------------------------------
```

## 11. Implementation roadmap — seven phases

Complete one phase at a time. Each phase must include working code, only the UI needed for its features, focused checks, and a progress update. Do not automatically proceed to the next phase. The phase-specific prompt from the project owner will be the implementation authority.

### Phase 1 — Foundation and demo application

**Goal:** Create a small working source application and a functional controller/UI connection. No backup engine or ML yet.

- Initialize the repository, Python backend, React/Vite/TypeScript frontend and Compose dependencies (PostgreSQL, S3-compatible service).
- Implement the demo application: synthetic orders and real sample PDF objects, DB schema and seed script, API to list orders and retrieve associated invoices. Make seeding safe to repeat; avoid destructive defaults.
- Configure the controller's persistent metadata DB and health/application endpoints. A configured local application record links the known demo dependencies. Do not accept arbitrary connection URLs from untrusted users.
- Connect a basic UI to the real controller endpoints and show actual health/application information; optionally link to the demo UI/API.
- Document install, start, stop and seed commands for Windows/PowerShell and Docker Desktop; verify service readiness.

**Definition of done:** source DB and object store healthy; at least 20 synthetic orders with accessible invoice files; controller health responds; registered app persists across restart; frontend shows real API data; relevant API/integration checks and frontend build pass. No empty future modules or fake backup data.

### Phase 2 — Real backup engine and backup inventory

**Goal:** Create a consistent backup package and manage durable backup jobs.

- Implement the application write gate and drain in-flight writes for coordinated capture. For the controlled lab, document that all source writes use the demo app. Record capture boundary and release the gate on failure.
- Implement PostgreSQL dump and object streaming into dedicated repository storage, manifest and SHA-256 integrity checks, completion marker, metadata and explicit failures.
- Add DB-backed job worker, log retrieval, status polling and manual backup trigger. Add simple scheduled backups only after the manual path passes (persist schedule and prevent overlapping captures).
- Add backup list/details, Create Backup and running-job view to basic UI. Protect the source from accidental writes by backup jobs beyond the authorized application gate.

**Definition of done:** create a real backup of the Phase 1 workload; confirm DB archive, object count, manifest and checksums; a failed backup is not marked completed; source writes resume even on failure; job history survives restart; UI lists and initiates actual jobs. No restore engine or ML yet.

### Phase 3 — Isolated restore and application-level verification

**Goal:** Actually restore a backup and distinguish data integrity from application recoverability.

- Provision per-run isolated Docker resources; restore DB and objects; start compatible test application API with sandbox credentials.
- Run L1/L2/L3 checks as specified in Section 8. Record per-check outcomes, report status, measured duration and cleanup evidence.
- Support manual verification endpoint and UI; display verification separately from backup status. A lab recovery can be demonstrated by a temporary restored target; no production overwrite.
- Add a deliberately inconsistent lab backup (missing invoice reference) and a byte-corruption case. Faults must be scoped to lab fixtures/copies; do not mutate healthy reference backups.

**Definition of done:** healthy backup passes required checks; logically inconsistent backup fails L3 despite L1 passing; corrupted backup fails integrity; infrastructure failure yields inconclusive; source remains unchanged; resources cleaned up after tests; real report available via UI. No ML yet.

### Phase 4 — Recovery-failure benchmark and dataset

**Goal:** Generate trustworthy, reproducible ground truth for model training and research.

- Build seed-controlled scenario generator for healthy and varied faulty backups. Capture feature snapshots before testing. Use real verification pipeline for outcomes, not assumed labels.
- Define feature schema and label rules; retain per-run metadata, scenario group/seed, pre-test snapshots, verdict and measured cost. Exclude inconclusive runs from binary labels and document exclusions.
- Implement CLI to run small batches with resource/time caps, resume safely, export CSV/Parquet or CSV plus JSON metadata, and summarize coverage and class balance. CLI is preferred over complex UI for research batch generation.
- Split data into grouped/chronological training, calibration/validation and held-out evaluation sets; include unseen fault variants. Detect leakage and unrealistic shortcuts.

**Definition of done:** a reproducible initial benchmark (target 50–100 cases, reduce only with justification), schema documented, both healthy and faulty actual outcomes, non-leaking split, real durations, and a dataset quality report. Scale only when useful; do not claim enterprise representativeness.

### Phase 5 — ML risk prediction and uncertainty

**Goal:** Produce validated, versioned risk predictions for untested backups.

- Create offline preprocessing/training pipelines for logistic regression and Random Forest; preserve transforms and feature order.
- Calibrate probabilities on separate data when feasible. Implement an explicit uncertainty estimator and evaluate its behavior; document that uncertainty scores are not guaranteed confidence intervals.
- Evaluate held-out metrics, save trusted artifacts and metadata; choose the candidate model based on validation criteria. Do not tune on the final held-out test.
- Integrate inference into the backend, persist versioned predictions, handle missing features/model unavailable safely, add real risk and uncertainty columns/details in the UI.

**Definition of done:** reproducible training command, saved model/version and evaluation report, real inference from pre-test snapshots, no target leakage, clear unavailable fallback and basic UI displays real outputs. No claim of superior accuracy until supported by results.

### Phase 6 — Intelligent verification scheduling

**Goal:** Turn ML predictions into an executable budget-aware selection policy.

- Implement transparent scoring and deterministic selection under a defined budget, plus random, newest-first/periodic and risk-only policies for comparison.
- Track application criticality, dependency-aware features, cost estimates, actual job cost, eligibility and skip reasons. Handle uncertain cases and missing predictions according to Section 9.
- Add plan preview, explicit execute action, persistent plan state and worker integration; execute selected restore jobs without exceeding policy limits where possible; report overruns and skipped work.
- Add basic verification queue UI with editable budget, policy selection for lab evaluation, priority reasoning, planned versus actual cost and real job progress.

**Definition of done:** a plan includes selected/skipped candidates, reasons and valid estimated cost within budget; execute starts real restore jobs; actual usage is recorded; deterministic tests verify ties, no-candidate, tiny-budget, missing-model and job-failure paths. Prediction never marks a backup verified.

### Phase 7 — End-to-end evaluation, product completion and UI polish

**Goal:** Complete and demonstrate the research product with verified results, not just a dashboard.

- Run repeatable experiments on held-out data at several equal budgets, including risk-only and uncertainty/dependency ablations; report metrics, uncertainty, class balance and limitations. Validate representative live scheduled jobs.
- Add experiment results and comparison views using real run outputs, finalize operational reports and audit evidence, and fix integration defects.
- Run a complete demo: create healthy and faulty recovery points, show metadata and risk predictions, configure a limited budget, execute a plan, verify application consistency, and inspect the measured results.
- Finish README, reproducibility instructions, architecture, project report and demo guide. Check local secret handling, cleanup, failure paths and access boundaries.
- Only after the core acceptance criteria pass, optionally modernize the UI (Tailwind/shadcn if desired; dense, utilitarian operations console). AWS S3 repository integration is a stretch goal using an authorized personal lab account and scoped credentials, with explicit cost and cleanup controls; not a dependency for completing the research.

**Definition of done:** reproducible end-to-end workflow, stored evaluation artifacts and comparison metrics, functioning integrated console, documented startup/demo/cleanup, no placeholder results or unfinished critical flows. State clearly which enterprise features and hypotheses remain unproven.

## 12. Instructions for Claude Code — working agreement

1. Read this file at the start of every phase and inspect the existing repository, README and `docs/progress.md` before making changes. A later explicit phase prompt may refine this context; surface contradictions instead of silently changing architecture.
2. Implement only the phase and features requested. Do not scaffold every future module, do not redesign the UI early, and do not automatically start the next phase. Preserve working behavior and existing repo conventions. Use the simplest implementation that meets acceptance criteria.
3. Before coding, state a brief implementation plan, files affected, material assumptions and the checks that will verify success. Resolve critical ambiguity before dangerous/destructive actions; use safe defaults for ordinary decisions.
4. Build real backend functionality first, then connect the smallest usable UI for that functionality. Never use dummy endpoints or invented metrics to make a feature appear complete. Clearly mark examples and test fixtures.
5. Use the existing stack unless a blocker justifies a change; document it before introducing a new dependency or architectural layer. Prefer simple modules over speculative interfaces. Keep changes surgical and avoid unrelated refactors.
6. Use safe local-only defaults and synthetic data. Never expose secrets, access real companies, delete unrelated Docker resources, overwrite source data, or deploy external services without explicit approval. Fault injection stays inside designated lab data; cleanup must be scoped by IDs/labels. Do not run destructive Git or Docker commands against unrelated work.
7. Check the phase's relevant tests and real integration path. Run frontend build if UI changed. Do not repeat unrelated expensive test suites every phase unless an affected shared component or regression warrants it. If a command cannot run in the current environment, report the actual blocker and exact verification steps; do not claim it passed.
8. Update README and `docs/progress.md` with what is complete, how to run/test it, changed interfaces, known limitations and unfinished tasks. Keep actual phase status honest (not started/in progress/verified/blocked). Provide a concise completion summary: changes, commands, test results, how to manually verify, blockers and recommended commit message. Do not automatically commit, push, merge, create worktrees, or move to another phase unless requested.

### 12.1 Phase completion gate

A phase is complete only when its acceptance criteria have been demonstrated, affected services integrate, the basic UI is functional where required, and verification commands/results are recorded. If blocked, stop at the last working state, describe the blocker and next minimal action. Do not postpone a broken foundation to a later phase. Avoid polishing a feature beyond the research MVP requirements.

### 12.2 Prompt protocol for the project owner

Keep `PROJECT_CONTEXT.md` in the project root and supply a focused implementation prompt for the active phase. Each prompt should contain the phase goal, in-scope changes, explicit exclusions, required acceptance tests and reporting instructions. After Claude Code returns its completion report, manually verify the feature, share any errors with the prompting assistant, and approve the next phase only when the current one works.

### 12.3 Initial Claude Code prompt (copy after adding this file to the repository)

```text
Read PROJECT_CONTEXT.md fully and inspect the existing repository. Treat it as
our agreed project context. We are building RecoverabilityLab using a backend-
first, phase-wise approach with a basic functional React UI alongside the API.

Start Phase 1 only: foundation and demo application, as defined in Section 11.
Do not implement backup/restore engines, dataset generation, ML, intelligent
scheduling, enterprise features, or modern UI styling yet. Do not create empty
future modules just to match the suggested repository tree.

Before changing files, outline a concise implementation plan and material
assumptions. Build the PostgreSQL + S3-compatible source environment, seeded
synthetic invoice application, persistent controller metadata, health and
application APIs, and a minimal frontend connected to real APIs. Use compatible
pinned dependencies, local-only defaults, and the project's documented stack.
If an existing repository is present, preserve working code and conventions.

Run the Phase 1 acceptance checks, including actual order/PDF retrieval, API
persistence, UI API integration and frontend build. Document setup commands,
test results, any blockers, and actual completion status in README and
docs/progress.md. If Docker or another dependency is unavailable, report what
was not verified and provide exact reproduction steps; do not fake results.

Stop after Phase 1. Do not commit, push, create worktrees, or begin Phase 2.
Return a concise summary with changed files, commands to run the application,
verified results, unresolved issues, and a suggested Git commit message.
```

## 13. Implementation status

Maintained by Claude Code as each phase completes, with the project owner's
explicit authorization. The problem statement, objectives, research question
and the Section 11 roadmap are unchanged.

### 13.1 Phase status

| Phase | Status | What is verified | What is not |
| --- | --- | --- | --- |
| 1. Foundation and demo application | Implemented | Unit and API tests, frontend build | Docker runtime, live PostgreSQL and S3 |
| 2. Backup engine and inventory | Implemented | Unit and API tests, migrations | Real pg_dump, real object streaming, a real backup package |
| 3. Isolated restore and verification | Implemented | Unit and API tests | Real restore into the recovery environment, L1/L2/L3 against restored data |
| 4. Recovery-failure benchmark and dataset | Implemented | Unit tests, offline config validation and scenario planning | **No research dataset has been generated.** No scenario has been executed |
| 5. ML risk prediction and uncertainty | Implemented | Unit tests, full pipeline end to end on a synthetic fixture, migrations, frontend build | **No model has been trained on research data. No operational model has been activated.** No prediction has been made against a real backup |
| 6. Intelligent verification scheduling | Implemented | 194 unit, integration-with-test-double and API tests; fixture-only evaluation-harness tests; migration `0006` round trip; frontend build | **No verification plan has executed against a live stack.** No ML-ranked plan has run (no operational model). **No scheduling experiment has been run**, so no strategy comparison exists |
| 7. End-to-end evaluation and UI polish | Implemented (7A-7D); runtime validation (7E) prepared | Integration review and fixes; 880 backend, 109 verifier, 117 research, 24 demo (10 skipped), 39 frontend tests passed on 2026-12-15; migration round trip from base; production build; live console check against a locally run backend without Docker | **Every Docker-dependent check, every experiment.** `scripts/verify_all.py` has not been run. No dataset, no research model, no executed plan, no comparison result |

The gap in every row has one cause: Docker Desktop has been unavailable on
the development machine since Phase 2, so no container has been built or
started and no end-to-end run has happened. Each phase ships a verification
script (`scripts/verify_phase1.py` through `verify_phase6.py`) that checks
its acceptance criteria against a running stack. **None of those scripts has
been executed.**

### 13.2 Approved architecture decisions

Decisions taken during implementation and recorded here as the agreed
design. Each follows from this file's constraints rather than changing them.

**Phases 1-3**

- Connection **references**, not URLs or credentials, are stored in the
  control plane database. Secrets stay in server-side environment
  configuration and are never returned by an API.
- A coordinated **write gate with a bounded lease**, so a worker crash
  cannot leave the demo application paused indefinitely.
- **Manifest-last** writes: a backup package is only complete when its
  manifest lands, so a partial capture can never read as finished.
- **ERROR is not FAILED.** A verification that could not complete because
  the lab broke is inconclusive, and is kept out of every binary judgement.
- The verification worker holds **no production credentials** and cannot
  write to production object storage or modify completed backup packages.
- **No Docker socket mounting and no privileged containers.** The recovery
  environment is a statically declared set of compose services.

**Phase 4**

- Research mode is **disabled by default**; every research endpoint refuses
  unless it is explicitly enabled.
- Research work uses a **separate database, bucket and application
  registration**, with their own restricted credentials.
- Feature snapshots are captured **before** verification starts, and the
  ordering is re-checked at labelling time. A snapshot taken late is
  excluded rather than quietly used.
- Expected outcomes are **assertions, not labels**. Labels come from
  executed verification evidence, and mismatches are recorded rather than
  reconciled.
- Splitting is **grouped by workload**, never by row.

**Phase 5**

- The ML pipeline lives **inside the backend package** (`backend/app/ml/`),
  not in a separate microservice. The backend already mounts the dataset
  volume and owns the control plane database; a separate service would need
  both.
- **Training is a CLI operation**, not an HTTP endpoint. It reads a dataset
  from disk, runs for minutes, and writes artifacts that execute code when
  later loaded.
- **Model selection is on average precision**, never accuracy. Restore
  failures are the minority class.
- **Calibration is fitted on the validation split** with the base model
  frozen, and **the test split is read exactly once**, after selection.
- **Uncertainty resamples whole workload groups**, and is reported as model
  disagreement, explicitly not as a confidence interval.
- **A fixture-trained model can never be activated.** The dataset's
  `is_research_data` flag becomes the model's origin, and activation
  refuses FIXTURE.
- **Activation is explicit and manual.** Nothing activates a model because
  it scored well.
- **Artifacts load only from the configured models directory**, after a
  SHA-256 check. No endpoint accepts a path, and there is no model upload.
- **A prediction never changes a verification.** Migration `0005` is purely
  additive and adds no column to `backups`.

**Phase 6**

- The verification scheduler lives **inside the backend** (`backend/app/scheduling/`)
  as one more daemon thread, `rlab-verification-scheduler`, separate from the
  backup scheduler. No new container, broker or queue.
- **Two schedulers, two policy tables.** `backup_policies` decide when backups
  are created; `verification_policies` decide which completed backups are
  restored and tested. A scheduled backup never implies a scheduled test.
- **Plans dispatch through Phase 3 unchanged.** Each selected backup becomes an
  ordinary `request_verification(trigger_type="SCHEDULED")`, executed by the
  existing worker under the existing single-run rule. No second restore engine.
- **Execution is a durable, tick-driven state machine** with a single owner
  (the scheduler thread). The API and CLI only change plan state. The plan
  item is linked to its run in the transaction that creates the run, and a
  partial unique index prevents two plans reserving one backup.
- **Plans are frozen at generation**: every input, the effective configuration
  and a configuration digest are copied onto the plan and its items, so a
  policy edit or model activation cannot change an existing plan.
- **Explicit fallback.** Without an active, schema-compatible, research-trained
  model, ML strategies fall back to a configured non-ML strategy (default
  RULE_BASED); the plan records requested and actual strategy and the reason,
  stores no probabilities, and is labelled not AI-generated.
- **Missing information is never converted to confidence.** No prediction
  means maximal uncertainty, not low risk; unknown dependency information
  contributes nothing and is labelled unknown; an overdue rule stops any
  untested backup being deferred forever.
- **The estimated budget is a hard planning bound; the execution budget is
  soft.** Selection never exceeds the budget in estimated seconds. A running
  verification is never killed to honour an estimate; overruns are reported.
- **AUTOMATIC execution needs two switches**: the policy mode and the
  deployment-wide `SCHEDULING_AUTOMATIC_EXECUTION_ALLOWED`, which is false by
  default. Policies are created disabled.
- **The offline evaluation harness hides labels structurally**: strategies
  receive label-free candidate records; estimated costs come from the training
  split; weights may be tuned on validation only.
- Migration `0006` is purely additive.

**Phase 7**

- **No new service, no new migration.** Phase 7 completed and corrected
  existing components rather than adding features.
- **Calibration boundary:** the deployed calibrator is still fitted on the
  validation split; a grouped out-of-fold estimate on validation is recorded
  as the independent validation-side figure; the test split stays read-once.
- **Replay parity:** offline scheduling evaluation defaults to the
  information the live planner can see (`ONLINE_PARITY`); offline PERIODIC is
  labelled an oldest-first proxy; every report lists its differences from live
  scheduling and reports live-dispatch cost accounting beside planned metrics.
- **Experiments are compiled, never generated:** `python -m app.experiments
  report` reads recorded outcomes and saved reports and marks absent sections
  PENDING; the central configuration is a template with no results.
- **Frontend redesign:** Tailwind CSS 4 design tokens (dark and light), a
  collapsible grouped shell with live connection status, shadcn-style Radix
  primitives, TanStack Table and Recharts; every page still calls only real
  endpoints, charts render only from real data, and consequential actions
  confirm. The detailed former README is preserved as `docs/REFERENCE.md`.
- **Unified runtime verification** (`scripts/verify_all.py`) orchestrates the
  existing phase scripts in dependency order; dataset export, model activation
  and real plan execution are opt-in flags; nothing trains or deletes.

**Final technology stack:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic,
SQLite, PostgreSQL 16, SeaweedFS, Boto3, scikit-learn, pandas, NumPy, joblib;
React 18, Vite 6, TypeScript 5.7, Tailwind CSS 4, Radix UI, TanStack Table,
Recharts, Lucide; pnpm; Docker Compose; pytest and Vitest.

### 13.3 Implementation limitations

- No container has been built or run. Every Docker-dependent claim in this
  repository is a claim the code makes, not one that has been observed.
- No research dataset exists. The ML pipeline has been exercised only on
  synthetic fixtures, which are marked as such and produce models that
  cannot be activated.
- No model has been trained on research data, so the repository contains no
  performance result of any kind. Nothing here says how well recovery
  failure can be predicted.
- Risk thresholds are development defaults, reported as provisional.
- The demo application is a single synthetic workload, so even once a
  dataset exists it will not be representative of a real estate.
- The verification scheduler (Phase 6) is implemented, but with no
  operational model every real plan today uses the non-ML fallback. No plan
  has executed against a live stack, and no scheduling experiment has been
  run, so nothing here says whether the proposed method beats any baseline.
- Scheduler weights and cost-estimation constants are development defaults.
- The online planner does not read manifests, so metadata-mismatch counts and
  deterministic pre-test findings are unavailable online; offline replay now
  withholds them by default to match.
- The redesigned console has been checked against a locally run backend and
  an unreachable backend, not against the full stack.
- The complete list is `docs/PROJECT_LIMITATIONS.md`.

### 13.4 Documentation map

| Document | Covers |
| --- | --- |
| `README.md` | Concise project overview and quick start |
| `docs/SETUP_AND_RUN.md` | The 39-step operational runbook (PowerShell) |
| `docs/FINAL_CHECKLIST.md` | Implementation status and the 30-item runtime checklist |
| `docs/DEMO_GUIDE.md` | Short, extended and fallback demonstrations |
| `docs/RESEARCH_METHODOLOGY.md` | Research design, experiments, results template |
| `docs/PROJECT_LIMITATIONS.md` | What is not claimed and why |
| `docs/REFERENCE.md` | Detailed phase-by-phase reference (former README) |
| `docs/ARCHITECTURE.md` | Services, networks, credential boundaries, workflows |
| `docs/CONNECTIONS.md` | Full service, port, variable, volume and permission inventory |
| `docs/DATASET.md` | Feature schema, labelling, splitting, dataset quality |
| `docs/ML.md` | Risk prediction: pipeline, calibration, uncertainty, registry, API |
| `docs/SCHEDULING.md` | Verification scheduling: eligibility, utility, strategies, budgets, execution, evaluation |
| `docs/TESTING.md` | What is tested, what is not, and how to run each suite |
| `docs/TROUBLESHOOTING.md` | Known failure modes and what they mean |
| `docs/progress.md` | Per-phase implementation log |

---

**Central rule:** ML predicts potential failure; the isolated restore validator establishes actual verification evidence. The project is successful as a research prototype when the complete workflow runs and the proposed selection method is honestly evaluated against appropriate baselines.
