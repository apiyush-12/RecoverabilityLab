# Testing

## Current state (Phase 7, executed 2026-12-15)

Every suite below was **executed in Phase 7 on 2026-12-15** on Windows,
Python 3.13.14 (uv virtualenv in `backend/.venv`), Node 24, pnpm 9.15.2 via
Corepack. No figure is carried over from an earlier phase. **No Docker
command was run.**

| Suite | Command (directory) | Result | Needs Docker |
| --- | --- | --- | --- |
| backend | `python -m pytest` (`backend`, `PYTHONPATH=.;../shared`) | **880 passed** | no |
| verifier | `python -m pytest` (`verifier`) | **109 passed** | no |
| research runner | `python -m pytest` (`research`) | **117 passed** (1 warning) | no |
| demo application | `python -m pytest` (`demo_app`) | **24 passed, 10 skipped** | the 10 skipped integration tests do |
| frontend (Vitest) | `pnpm test` (`frontend`) | **39 passed** | no |
| **Total** | | **1169 passed, 10 skipped** | |

The verifier, research and demo suites ran from the backend virtualenv after
adding their only two extra pinned packages (`pypdf==5.1.0`,
`reportlab==4.2.5`); every other shared pin is identical across the four
`requirements.txt` files.

Other Phase 7 checks executed:

| Check | Result |
| --- | --- |
| Frontend `tsc -b` + `vite build` | passed; route-level code splitting, largest chunk the lazily loaded charts library (489 kB) |
| Alembic: `upgrade head`, `check`, `downgrade base`, `upgrade head`, `current` on a fresh SQLite file | all passed; `0006 (head)`, no model drift |
| pyflakes over changed backend modules, new tests and `scripts/verify_all.py` | clean |
| Frontend-to-backend contract: every API call in `controlPlane.ts` matched against the FastAPI route table | 59 calls, all matched (query strings excluded) |
| `compose.yaml` parse and inventory | 12 services, 2 networks, 10 volumes; no privileged container; no socket; loopback ports only |
| `.env.example` against `compose.yaml` | 95 declared, 95 referenced, no gap |
| Live console check (no Docker): backend run with uvicorn on a scratch SQLite database, workers disabled; Vite dev server; browser | shell, overview, scheduler and research evaluation pages rendered real API responses (1 application, 0 backups, MODEL_UNAVAILABLE, honest empty states); infrastructure correctly reported degraded because PostgreSQL, SeaweedFS and the demo app were not running |
| `python scripts/verify_all.py --help`, `python -m app.experiments config` | run (usage and configuration only; no verification executed) |
| Documentation consistency (`python scripts/check_docs.py`): CLI subcommands, script paths and relative links across README, PROJECT_CONTEXT and docs | 222 references, 0 problems |
| Documentation encoding | all Markdown and `.env.example` valid UTF-8, no BOM, no mojibake |

New tests in Phase 7:

| File | Tests | Covers |
| --- | --- | --- |
| `backend/tests/test_phase7_integration.py` | 16 | grouped out-of-fold calibration estimate and its absence with too few groups; `ONLINE_PARITY` withholding manifest-derived signals; PERIODIC proxy label and replay-difference notes; live-dispatch simulation; planned and dispatch metrics side by side; exploration-heuristic wording; planning duration recorded; experiment report marking every empty section PENDING and writing no CSV for it; recorded durations used; name validation; bundled config is a template |
| `frontend/src/api/controlPlane.test.ts` | 30 | TEST-ONLY mocked `fetch`: method and path of every consequential binding (page-to-endpoint contract), identifier encoding, unreachable backend reported as an error |
| `frontend/src/App.test.tsx` | 9 | TEST-ONLY unreachable backend: shell and grouped navigation render; seven pages show error states instead of crashing; no chart rendered from missing data |

### Not executed, and why

| Item | Reason |
| --- | --- |
| Every Docker-dependent check | Docker Desktop unavailable; see [FINAL_CHECKLIST.md](FINAL_CHECKLIST.md) |
| The 10 `demo_app` integration tests | need the running stack; skip automatically |
| `scripts/verify_phase1.py` … `verify_phase6.py`, `scripts/verify_all.py` | need the running stack |
| Research dataset generation, model training on research data, scheduling experiments | need the running stack and its outputs |
| Frontend against the full stack | backend ran locally without PostgreSQL, SeaweedFS, demo app or verifier |

## Historical results (earlier phases, as recorded at the time)

These are kept as history. They are not re-executions and are not added to the
current total.

### Phase 6 checks actually executed

Executed 2026-12-15 on Windows, Python 3.13.14 (uv), Node 24, pnpm 9.15.2 via
Corepack. **No Docker command was run.**

| Check | Result |
| --- | --- |
| `pytest` in `backend/` | **864 passed** (670 before Phase 6, 194 added) |
| Scheduler suites alone | 194 passed |
| `alembic upgrade head` through `0006` on a fresh database | passed |
| `alembic check` | "No new upgrade operations detected" |
| `alembic downgrade 0005` then `upgrade head` | passed |
| `pyflakes` over `app/scheduling`, `app/api`, `app/schemas/scheduling.py`, `app/models`, `app/services`, the scheduler tests, `scripts/verify_phase6.py`, migration `0006` | clean |
| Frontend `tsc -b` + `vite build` | passed, 55 modules, 276.26 kB JS |
| `compose.yaml` parse | 12 services, 2 networks, 10 volumes; no privileged container, no socket, loopback ports only |
| `.env.example` against `compose.yaml` | 95 declared, 95 referenced, no gap |
| Route enumeration | 74 under `/api/v1`, up from 59 |
| `python -m app.scheduling.cli --help` | runs |

Fixture-only evaluations: `test_scheduling_evaluation.py` runs the offline
harness on the synthetic Phase 5 fixture dataset with a synthetic
observed-duration column and synthetic, feature-derived predictions. Those
numbers prove the harness computes what it claims and say nothing about any
strategy's real performance; the reports they produce are marked
`results_are_research_evidence: false`.

### Earlier Docker-independent checks (Phase 5)

- `alembic upgrade head` through `0005`, then `alembic check` (no model
  drift), then `downgrade 0004` and `upgrade head` again.
- `pyflakes` over `backend/app`, `verifier/app`, `shared/rlab_shared`,
  `research`, `demo_app/app`, `scripts` and the test suites.
- Frontend: `tsc -b` clean, `vite build` successful.
- `compose.yaml` parsed and checked: 12 services, 2 networks, 9 volumes, no
  privileged container, no mounted socket, every published port bound to
  `127.0.0.1`.
- `.env.example` against `compose.yaml`: 83 variables declared, 83
  referenced, no discrepancy in either direction.
- The complete Phase 5 training pipeline, end to end on a synthetic fixture
  dataset: load, validate, preprocess, fit four candidates, select on
  validation, calibrate, fit the uncertainty ensemble, explain, and read the
  test split once. This is how the pipeline is known to work at all; it says
  nothing about recovery failure, because the fixture is invented.
- 59 control plane routes registered under `/api/v1`, up from 49 in Phase 4.

**Not executed:** anything that requires Docker. See
[Pending runtime verification](#pending-runtime-verification).

## Running the suites

```bash
cd backend && PYTHONPATH=".:../shared" python -m pytest
cd verifier && python -m pytest -q
cd research && python -m pytest -q
cd demo_app && python -m pytest -q
```

`backend/pytest.ini` already sets `-q`; passing `-q` again hides the summary
line.

```powershell
cd backend; $env:PYTHONPATH=".;../shared"; .\.venv\Scripts\python.exe -m pytest
cd ../verifier; python -m pytest -q
cd ../research; python -m pytest -q
cd ../demo_app; python -m pytest -q
```

## What the Phase 4 suites cover

### `backend/tests/test_research_features.py` (11)

Feature extraction produces exactly the declared columns and no forbidden
one. History is bounded strictly by the snapshot timestamp, a backup's own
verification is excluded from its history, and a missing history is null
rather than an invented zero. Percentage changes handle a zero denominator.
Deterministic rule outputs are kept out of the predictor set.

### `backend/tests/test_research_labeling.py` (16)

PASSED maps to 0, FAILED to 1, and ERROR, INTERRUPTED, incomplete and
self-contradictory runs are excluded with the right reason. Infrastructure
noise is ignored in favour of real evidence. The latest eligible run wins and
disagreement is recorded. A backup verified many times yields one decision.
A snapshot captured after the verification started is excluded. An expected
outcome never overrides an observed one.

### `backend/tests/test_research_leakage.py` (24)

The declared predictor list is itself clean. Every outcome column and every
identifier is rejected; `sample_id` is allowed as a trace column. A perfect
separator is reported as a warning, not a structural failure. Group overlap
between splits is detected and raises. Predictor and outcome column sets do
not intersect.

### `backend/tests/test_research_splitting.py` (14)

No workload group spans two splits. Every row is assigned exactly once. The
same seed reproduces the same split, row order does not affect it, and a
different seed can change it. Holdout by scenario type and by workload
profile take whole groups. Reserving every group is refused. Too few groups
is flagged rather than split silently.

### `backend/tests/test_research_export.py` (20)

A twelve-row dataset over six groups is built, labelled, split, audited and
written. Every expected file appears. `features.csv` carries no outcome
column. CSV and JSONL agree. The split files partition the dataset. The
dataset version is registered and checksummed. Re-exporting a version
requires `--overwrite`. Traversal-shaped version strings are refused.
Infrastructure errors and incomplete scenarios land in `excluded_cases.csv`.
A backup used by two scenarios contributes one row.

### `backend/tests/test_research_quality.py` (14)

Totals, class distribution and group counts. A single-class or leaking
dataset is UNUSABLE. A tiny or skewed dataset produces warnings rather than
silence. Exclusions are counted by reason, missing values per column,
duplicates and expectation mismatches are surfaced. A feature correlated with
the label is reported.

### `backend/tests/test_research_service.py` (28)

Research mode is off by default and every operation refuses when it is. Run
creation materialises the whole plan and is reproducible for a seed. Expected
outcomes come from the scenario type and no actual outcome is pre-filled. Two
concurrent runs are refused. Seven kinds of invalid configuration are
rejected. Start, finish, cancel and resume transitions, including the refusal
to restart a completed run. Counters are derived, not incremented, so a retry
cannot double-count. A restart marks in-flight work INTERRUPTED, never FAILED.

### `backend/tests/test_research_api.py` (38)

Status and feature schema are readable in any mode. Nine mutation endpoints
each refuse with 409 when research mode is off, 401 without the token, 401
with a wrong token, and 503 when no token is configured. Run creation,
listing, start and cancel. Unknown runs and datasets are 404. Scenario
patches cannot change the expected outcome or scenario type. Four
traversal-shaped download filenames are refused with 400. The existing
Phase 1 to 3 endpoints still respond.

### `backend/tests/test_research_fixtures.py` (29)

Writing, registering or deleting outside `research/fixtures/` and
`research/faults/` is refused. Unsafe scenario identifiers are refused.
Corruption is length-preserving, deterministic for a seed, scaled by severity
and leaves the leading bytes intact. A file too small to corrupt is an error.

### `research/tests/test_research_config.py` (42)

Sixteen kinds of invalid configuration are refused, including anything above
the absolute ceiling or the caller's hard limit, and more than one concurrent
scenario. Distribution expansion hits the exact count and the right
proportions. `derive_seed` is stable across processes, so reproducibility does
not depend on `PYTHONHASHSEED`. Plans are reproducible for a seed and differ
across seeds. Workload shapes stay inside their profile ranges.

### `research/tests/test_research_safety.py` (42)

The owned research bucket, database and application are accepted; everything
else is refused, including a production name that a misconfiguration had
made "owned". Object keys outside `invoices/` are refused. Configured
secrets, URL credentials and credential-shaped text are redacted from logs.
The runner has no production credential settings at all.

### `research/tests/test_research_faults.py` (17)

Schema damage comes from a fixed table with no interpolation point and
targets only the invoice tables. Ownership is checked before the engine is
touched at all. Invalid PDFs keep a header, cannot be parsed, and contain no
JavaScript, launch action, embedded file or executable signature.

### `research/tests/test_research_control_plane.py` (16)

Requests go to the versioned research prefix. Mutations carry the token,
reads do not, and a mutation without a configured token is refused locally.
409 maps to a conflict, other failures to a control plane error, transport
failures are reported as infrastructure. Error details are sanitised. A
backup or verification timeout raises rather than returning a partial result.

## What the Phase 5 suites cover

| File | Tests | Covers |
| --- | --- | --- |
| `test_ml_dataset.py` | 41 | Loading, every refusal (missing files, bad labels, schema mismatch, too few rows, groups or positives, single-class splits, group overlap, unknown sample ids), blank cells loading as null rather than zero, and the forbidden-column list |
| `test_ml_preprocessing.py` | 17 | Column order, missing indicators, the explicit missing category, unseen categories encoding to zeros, and that the preprocessor is fitted on training rows only |
| `test_ml_evaluation.py` | 18 | Metric arithmetic, and that an undefined metric is `None` rather than `0.0` |
| `test_ml_uncertainty.py` | 16 | Whole-group bootstrap resampling, seed reproducibility, bounded scores, the refusal with too few groups, and that ambiguity is a separate signal from disagreement |
| `test_ml_calibration.py` | 14 | Method selection and downgrade, that the base model is not refitted, and the refusals with too little or single-class data |
| `test_ml_explainability.py` | 20 | Importance for both families, one-hot columns folding back to their source feature, permutation importance, the "not causation" wording, and per-prediction indicators |
| `test_ml_training.py` | 29 | Both families plus both baselines, that baselines cannot be selected, that accuracy is not a selection metric, that candidates are scored on validation, seed reproducibility, and the fixture warning |
| `test_ml_registry.py` | 45 | Artifact writing, checksums, tamper and traversal refusals, caching by checksum, and every activation rule including the fixture refusal and one-active-model invariant |
| `test_ml_inference.py` | 38 | The exact empty-state wording, null probability on every failure path, input quality flags, and that a prediction changes neither the backup status nor the verification status |
| `test_ml_api.py` | 39 | Every endpoint, the 409 on refused activation, that an unavailable prediction is a 200 with a reason, and that no training endpoint or path parameter exists |
| `test_ml_cli.py` | 22 | Argument parsing, the bundled training configuration, and that a missing dataset fails with a non-zero exit instead of inventing data |

Every one of these uses the fixture dataset from `tests/ml_helpers.py`. It is
synthetic, it is labelled from a planted signal, and it is loaded with
`is_research_data=False`. **No test in this repository measures how well
recovery failure can be predicted**, because no data exists that could.

## What the Phase 6 suites cover

| File | Tests | Covers |
| --- | --- | --- |
| `test_scheduling_scoring.py` | 23 | Criticality normalisation and the unknown policy; the utility formula exactly as documented; missing probability flagged and carried by maximal uncertainty, never silent zero risk; missing uncertainty; unfamiliar-input floor; unknown dependency; risk-only ignoring criticality; zero-cost safety; non-finite inputs and weights refused; bounded components; dependency indicator over known parts only; urgency bounds and the overdue rule; rule findings and rule score |
| `test_scheduling_algorithms.py` | 42 | Candidates carry no outcome fields; RANDOM reproducible per seed and seed-sensitive; NEWEST_FIRST, PERIODIC, RULE_BASED, RISK_ONLY and UNCERTAINTY_AWARE orderings; cost in utility ranking; deterministic tie-breaking under input reordering; unscored candidates; **estimated budget never exceeded** across randomised pools for every strategy and both selection methods; empty pool; oversized candidate; greedy continues after a misfit; test limit; selection order; overdue-first for every strategy; knapsack beating greedy where greedy strands budget; knapsack rounding cannot overrun; invalid costs, limits and duplicate ids refused |
| `test_scheduling_cost.py` | 11 | Application median, global median, size-based development estimate, conservative default; policy floor; hard-timeout cap; future runs never used; ERROR runs excluded; invalid history ignored and flagged; replay estimate from training durations; measured duration and its fallback |
| `test_scheduling_candidates.py` | 17 | Untested eligible; incomplete backups counted; no manifest; currently verifying; recently verified excluded; stale evidence eligible; failed and inconclusive retest intervals; research fixtures always excluded; research workload excluded from normal plans and included only with policy flag plus research mode; reserved backups; scope; candidate cap keeps the most stale; planning inputs; application recent failure rule; dispatch re-check ignores the plan's own reservation |
| `test_scheduling_planning.py` | 21 | Explicit fallback without a model; no probabilities on fallback plans; fallback plans still budget-constrained; configured fallback; FIXTURE and schema-incompatible models refused; non-ML strategies skip the model; fresh stored predictions used; stale predictions not used; other models' predictions never mixed; partial availability keeps the ML strategy with documented unscored handling; unavailable status recorded not invented; planning never changes verification status; every candidate persisted with a decision and reasons; planning-time evidence and snapshot; fallback explanations never claim AI reasons; explanations reflect actual inputs; no template asserts corruption; empty pool; a policy edit does not rewrite an existing plan |
| `test_scheduling_execution.py` | 27 | Approval reserves; empty plan refused; only DRAFT approvable; two plans cannot reserve one backup (code and database index); reserved backups excluded from later plans; one active plan per policy; execute requires approval; dispatch through the real Phase 3 path with `SCHEDULED` trigger; sequential, no duplicate dispatch; outcome and measured cost recorded and reservation released; a full plan completing; inconclusive gives PARTIALLY_COMPLETED; **overrun reported and later items skipped**; ineligible-at-dispatch skipped with reason; busy recovery environment waits; cancel releases; cancelling mid-run still records the running verification; restart interrupts and resume continues; **full worker job against a test-double verifier client**; periodic generation: disabled, DRAFT by default, AUTOMATIC needs the deployment switch, open plan suppresses the next cycle, interval, nothing eligible |
| `test_scheduling_evaluation.py` | 18 | Replay candidates contain no labels or observed costs, and estimated cost is the training median; **selections unchanged when labels are permuted**; same pools for every strategy, RANDOM repeated; metrics on a hand example; undefined metrics null; fixture data refused without explicit test permission and labelled not research evidence; non-research model refused; model from another dataset refused; training split refused; tuning only on validation; missing observed-cost column refused; rows without cost excluded and counted; grouped resampling needs enough groups and reports intervals; ablations; report paths confined to the research directory; scoring held-out rows with a registered (fixture) model artifact |
| `test_scheduling_api.py` | 35 | Policy CRUD; a PATCH with the full editable body the console sends; eleven invalid policy shapes refused with 422; all-zero weights; unknown scope; duplicate names 409; 404s; status reports MODEL_UNAVAILABLE honestly; candidate preview writes nothing; evaluations empty state; the plan lifecycle over HTTP with 201/200/202/409; default-policy fallback plan; invalid plan requests; unknown plans; status filter; no credential in any response; Phase 1-5 routes still mounted; CLI plan, explain and error handling |

### Phase 6 acceptance criteria and their evidence

| Criterion | Implementation evidence | Runtime evidence |
| --- | --- | --- |
| Candidate discovery with exclusion reasons | `test_scheduling_candidates.py` | pending (#22) |
| Verification policies, validated, disabled by default | `test_scheduling_api.py` | pending |
| ML inference integration, freshness, single model | `test_scheduling_planning.py` | pending (#30) |
| Cost estimation with provenance, floor and cap | `test_scheduling_cost.py` | pending (#25) |
| Criticality and dependency indicators | `test_scheduling_scoring.py`, `test_scheduling_candidates.py` | pending |
| Risk- and uncertainty-aware scoring | `test_scheduling_scoring.py`, `test_scheduling_algorithms.py` | pending (#30) |
| Six strategies through one interface | `test_scheduling_algorithms.py` | n/a |
| Budget never exceeded at planning | `test_scheduling_algorithms.py` (randomised) | pending (#23) |
| Explainability | `test_scheduling_planning.py` | pending |
| Non-ML fallback | `test_scheduling_planning.py`, `test_scheduling_api.py` | pending (#23) |
| Persistence, reservations, lifecycle | `test_scheduling_execution.py` | pending |
| Worker integration | `test_scheduling_execution.py` (test-double verifier client) | pending (#24) |
| Actual budget accounting and overruns | `test_scheduling_execution.py` | pending (#26) |
| Periodic scheduling | `test_scheduling_execution.py` | pending (#28) |
| Evaluation harness, leakage prevention | `test_scheduling_evaluation.py` (fixture only) | pending (#33) |
| Frontend | build passes | pending (#29) |

Implementation completion is not runtime acceptance, and neither is
experimental validation. No claim of scheduler superiority is made anywhere.

## Pending runtime verification

Everything below requires Docker and has **not** been executed. Docker
Desktop was unavailable throughout Phase 2 to 6 development.

| # | Check | Command |
| --- | --- | --- |
| 1 | The stack builds and starts | `docker compose up --build -d` |
| 2 | The research profile builds and starts | `docker compose --profile research up --build -d` |
| 3 | Migrations apply to a real database | `docker compose exec backend alembic upgrade head` |
| 4 | Phase 1 acceptance | `python scripts/verify_phase1.py` |
| 5 | Phase 2 acceptance | `python scripts/verify_phase2.py` |
| 6 | Phase 3 acceptance | `python scripts/verify_phase3.py` |
| 7 | Research workload generation against a real database and bucket | `research.cli generate` |
| 8 | Real backups captured through the Phase 2 engine for the research application | same |
| 9 | Real verifications producing PASSED, FAILED and ERROR | same |
| 10 | Fixture construction against real packages (corrupted, temporal, environment) | same |
| 11 | Schema damage and repair across scenarios in a group | same |
| 12 | Dataset export from real outcomes | `research.cli export` |
| 13 | Phase 4 acceptance | `python scripts/verify_phase4.py` |
| 14 | The 10 skipped `demo_app` integration tests | `cd demo_app && python -m pytest -q` with services up |
| 15 | Research cleanup removes only research-owned resources | `research.cli cleanup --run-id RR-0001` |
| 16 | The backend image builds with scikit-learn, pandas, numpy, joblib and scipy | `docker compose build backend` |
| 17 | A dataset validates for training against the real export | `app.ml.cli dataset --version v1` |
| 18 | A model trains on real research data | `app.ml.cli train --dataset-version v1` |
| 19 | A research model activates, and a fixture model is refused | `app.ml.cli activate --model-id ML-0001` |
| 20 | A prediction is produced for a real backup | `app.ml.cli predict --backup-id BK-0001` |
| 21 | Phase 5 acceptance | `python scripts/verify_phase5.py` |
| 22 | Real completed backups appear as eligible candidates with positive cost estimates | `GET /api/v1/scheduling/candidates` |
| 23 | A fallback plan without a model: MODEL_UNAVAILABLE, RULE_BASED, no probabilities, estimate within budget | `POST /api/v1/scheduling/plans` |
| 24 | The fallback plan executes through the real recovery worker, one verification at a time | approve, execute, watch `/verifications` |
| 25 | Measured durations and verdicts recorded per item; reservations released | `GET .../report` |
| 26 | An overrun is reported and later items skipped with `INSUFFICIENT_EXECUTION_BUDGET` | small budget, low cost floor |
| 27 | Backend restart mid-plan gives INTERRUPTED and a working resume | `docker compose restart backend` |
| 28 | An enabled policy generates a DRAFT on schedule; AUTOMATIC stays DRAFT without the switch | wait one interval |
| 29 | The scheduler page and plan page show real state, fallback labelling and history | browser |
| 30 | An ML-ranked plan after training and activating a research model | `POST /api/v1/scheduling/plans` |
| 31 | The ML-ranked plan executes, recording actual durations and outcomes | approve, execute |
| 32 | Phase 6 acceptance | `python scripts/verify_phase6.py` (then `--expect-model`) |
| 33 | Baselines compared on held-out research data (Phase 7) | `app.scheduling.cli evaluate --split test` |

Until #7 to #13 have run, **no research dataset exists**. The framework is
implemented; the data is not generated.

Until #17 to #21 have run, **no model has been trained on research data and
none has been activated**. The pipeline is implemented and tested on
fixtures; no operational model exists, and no performance result does
either.

Until #22 to #29 have run, **no verification plan has executed**. Until #30
to #32 have run, **no ML-ranked plan exists**. Until #33 has run, **no
scheduling experiment has been conducted**.

### Full research evaluation prerequisites

1. #7 to #13: a real exported dataset whose quality report is not UNUSABLE,
   with observed verification durations and enough workload groups (at least
   10 for grouped intervals).
2. #17 to #19: a research-trained model on **that** dataset version,
   reviewed and activated (activation is not strictly needed for offline
   evaluation, but training on the same version is).
3. Weights chosen with `app.scheduling.cli tune` on the validation split.
4. One `evaluate --split test` run per budget configuration, with RANDOM
   repeated over seeds, reported with its warnings and group count.

## Environment notes

- Tests were executed on Python 3.13. The containers run Python 3.12. The
  suites use no version-specific behaviour, but the container runtime has not
  been exercised.
- `backend` tests need `PYTHONPATH` to include `../shared`; `research` sets
  its paths in `research/pytest.ini`.
- The test control plane uses a temporary SQLite file and is cleaned between
  tests, child tables first.
- Fixture datasets created by the export tests are written to pytest's
  `tmp_path`. They are unit-test fixtures and are not research data.
- The ML tests write model artifacts to a temporary `ML_MODELS_DIR`, emptied
  between tests. No test reads or writes a real model directory.
- The Phase 6 tests build backups, runs, model rows and predictions directly
  in the temporary database (`tests/scheduling_helpers.py`). Model rows there
  have no artifact; any relabelled to RESEARCH exist only inside a test.
  Fixture timestamps use the real clock, because dispatch-time re-checks do.
- In Phase 6 the backend virtualenv was found empty and was repopulated from
  `backend/requirements-dev.txt` with `uv pip install`; `pnpm` was not on
  `PATH` and was run through Corepack at the pinned 9.15.2.
- `scikit-learn` 1.6.1, `pandas` 2.2.3, `numpy` 2.2.1, `joblib` 1.4.2 and
  `scipy` 1.15.1 are required for the Phase 5 suites. SciPy is pinned
  alongside scikit-learn because newer releases make the lbfgs solver emit an
  `OptimizeWarning` about an unknown `iprint` option.
