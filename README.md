# RecoverabilityLab

**Uncertainty-aware intelligent cloud backup verification and recovery** — a
research prototype and operations console.

RecoverabilityLab asks a different question from a backup tool. Not "did the
backup job succeed?" but **"can this recovery point restore a working
application?"** It captures coordinated backups of a protected application
(PostgreSQL plus S3-compatible object storage), restores selected backups into
an isolated lab, validates them up to the application level, estimates which
untested backups are most likely to fail, and spends a limited verification
budget on the ones most worth testing.

> **Status (2026-12-15): implementation complete through Phase 7; runtime
> verification and research experiments pending.** All Docker-independent
> tests pass (see [Testing](#testing)). Docker Desktop has been unavailable
> throughout development, so **no container has been built or run**, **no
> research dataset exists**, **no model has been trained on research data or
> activated**, **no verification plan has executed**, and **no scheduling
> experiment has been run**. Nothing in this repository claims a research
> result. [`docs/FINAL_CHECKLIST.md`](docs/FINAL_CHECKLIST.md) lists every
> pending runtime check.

## The problem

A backup can complete, every artifact can pass its checksum, and the
application can still be unrecoverable: the restored database references an
invoice PDF that was never captured. Full restore testing of every recovery
point is too expensive, and conventional schedules (random, newest-first,
periodic) do not target the recovery points most likely to be broken.

Research hypothesis (not a result): under equal verification budgets, a
scheduler using predicted failure risk, model uncertainty, application
criticality, dependency indicators and estimated cost finds more
unrecoverable backups than those baselines. See
[`docs/RESEARCH_METHODOLOGY.md`](docs/RESEARCH_METHODOLOGY.md).

## Core features

| Area | What is implemented |
|---|---|
| Protected workload | A synthetic invoice application (customers, orders, real PDF invoices) — the thing being protected, not RecoverabilityLab itself. |
| Coordinated backup | Leased application write pause, `pg_dump` custom archives, streamed object copies with SHA-256, manifest written last, scheduled backup policies. |
| Isolated verification | Separate recovery PostgreSQL and SeaweedFS on a recovery-only network; five validation levels from byte integrity to the restored application serving real requests. `ERROR` (lab failed) is never `FAILED` (backup bad). |
| Research dataset | Seeded scenario generator with eight controlled fault types; labels come only from executed verifications; group-aware, leakage-checked export. |
| Risk prediction | Logistic regression and random forest against majority and rule baselines, calibrated probabilities, group-bootstrap uncertainty, a registry that refuses fixture-trained models. |
| Verification scheduling | Six strategies (RANDOM, NEWEST_FIRST, PERIODIC, RULE_BASED, RISK_ONLY, UNCERTAINTY_AWARE) under a budget, explicit non-ML fallback, explainable decisions, durable execution through the real verification worker. |
| Research evaluation | Offline replay harness, ablations, live-dispatch cost accounting, experiment report compiler. |
| Operations console | React console with grouped navigation, dark and light themes, live connection status, data tables, real-data charts and honest empty states. |

## Technology

Python 3.12, FastAPI, SQLAlchemy 2, Alembic, SQLite (control plane), PostgreSQL
16, SeaweedFS (S3-compatible), Boto3, scikit-learn, pandas, NumPy; React 18,
Vite 6, TypeScript 5.7, Tailwind CSS 4, Radix UI (shadcn-style primitives),
TanStack Table, Recharts, Lucide; pnpm; Docker Compose; pytest and Vitest.

## Architecture at a glance

```mermaid
flowchart LR
    ui["Operations console"] --> api["Control plane API<br/>backup, scheduling, ML"]
    api --> demo["Demo invoice app"]
    api --> repo[("Backup repository")]
    api --> verifier["Verification worker"]
    verifier --> repo
    verifier --> lab[("Isolated recovery lab")]
    runner["Research runner<br/>optional profile"] --> api
```

Twelve Compose services on two networks; every published port is bound to
`127.0.0.1`. Details: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and
[`docs/CONNECTIONS.md`](docs/CONNECTIONS.md).

## Quick start (Windows PowerShell, repository root)

```powershell
Copy-Item .env.example .env          # then set every password, key and token
docker compose config --quiet         # validate configuration
docker compose up --build -d          # build and start the core stack
docker compose ps                     # wait until healthy
Start-Process http://localhost:5173   # open the console
python scripts/verify_all.py          # optional: core runtime verification
```

The complete, ordered runbook (39 steps, from a fresh machine to research
experiments and safe shutdown) is [`docs/SETUP_AND_RUN.md`](docs/SETUP_AND_RUN.md).

## Documentation

| Document | Covers |
|---|---|
| [`docs/SETUP_AND_RUN.md`](docs/SETUP_AND_RUN.md) | The operational runbook |
| [`docs/DEMO_GUIDE.md`](docs/DEMO_GUIDE.md) | Short and extended demonstration scripts |
| [`docs/FINAL_CHECKLIST.md`](docs/FINAL_CHECKLIST.md) | Implementation status and the 30-item runtime checklist |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Services, networks, credential boundaries, workflows |
| [`docs/CONNECTIONS.md`](docs/CONNECTIONS.md) | Every service, port, variable, volume and permission |
| [`docs/TESTING.md`](docs/TESTING.md) | Test commands and results, pending runtime checks |
| [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) | Symptoms and fixes |
| [`docs/DATASET.md`](docs/DATASET.md) | Research dataset: features, labels, leakage, splitting |
| [`docs/ML.md`](docs/ML.md) | Risk prediction pipeline, calibration, uncertainty, registry |
| [`docs/SCHEDULING.md`](docs/SCHEDULING.md) | Verification scheduling and its evaluation |
| [`docs/RESEARCH_METHODOLOGY.md`](docs/RESEARCH_METHODOLOGY.md) | Research design, experiments and results template |
| [`docs/PROJECT_LIMITATIONS.md`](docs/PROJECT_LIMITATIONS.md) | What is not claimed and why |
| [`docs/REFERENCE.md`](docs/REFERENCE.md) | Detailed phase-by-phase reference (former README) |
| [`docs/progress.md`](docs/progress.md) | Implementation log for all seven phases |
| [`PROJECT_CONTEXT.md`](PROJECT_CONTEXT.md) | Project contract, roadmap and status |

## Testing

Docker-independent results from 2026-12-15: backend 880 passed; verifier 109
passed; research runner 117 passed; demo application 24 passed and 10 skipped
(the skipped tests need the running stack); frontend 39 passed; production
build, migration round trip from base to `0006`, and configuration checks
passed. See [`docs/TESTING.md`](docs/TESTING.md).

## Research status

The research framework, models, scheduler and evaluation harness are
implemented and tested on clearly marked synthetic fixtures. **No experiment
has been run on real data.** Results will be recorded with
`python -m app.experiments report` and the template in
[`docs/RESEARCH_METHODOLOGY.md`](docs/RESEARCH_METHODOLOGY.md), including
negative or inconclusive findings.

## Known limitations

Runtime behaviour is unverified; one synthetic workload; faults from a fixed
catalogue; a long-lived shared recovery stack rather than per-run containers;
one verification at a time; soft execution budget; single backend replica; no
authentication beyond loopback binding. Full list:
[`docs/PROJECT_LIMITATIONS.md`](docs/PROJECT_LIMITATIONS.md).

## Scope and safety

Local, trusted development machine only. All data is synthetic. No Docker
socket is mounted and no container is privileged. The verification worker
holds no production credentials. Research mode, automatic plan execution and
model activation are all off until explicitly enabled. AWS integration,
production recovery and multi-tenancy are future scope.
