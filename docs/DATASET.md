# Research dataset

This document describes the dataset the Phase 4 framework produces: what a row
is, where its label comes from, what is deliberately excluded, and how to split
it without leaking.

> **No research dataset has been generated yet.** Phase 4 delivers the
> generation framework. Producing an actual dataset requires the running
> research infrastructure, because every label comes from an executed backup
> and an executed recovery verification. See [Generating a dataset](#generating-a-dataset).

## The research question

> Can machine learning and uncertainty-aware verification scheduling identify
> more unrecoverable backups within a limited verification budget than
> conventional test-selection strategies?

The dataset supports two downstream tasks, neither of which is implemented in
Phase 4:

- **Task A, restore-failure prediction.** Binary classification from
  pre-restore metadata. `0` means the backup was verified recoverable, `1`
  means recovery was confirmed to fail.
- **Task B, verification scheduling evaluation.** Given a budget of *k*
  verifications, how many unrecoverable backups does a strategy find? The
  outcome file carries the observed verification cost each strategy would have
  spent.

## What one row is

One row is **one backup**, described exactly as it looked **before** anyone
tried to restore it, paired with what actually happened when the Phase 3
verification worker did try.

A backup verified several times still produces one row. The row's label comes
from the most recently completed PASSED or FAILED verification; earlier runs
that disagree are recorded in `conflicting_outcomes` rather than averaged away.

## Files

A dataset version is a directory under the research data root containing:

| File | Contents |
| --- | --- |
| `features.csv` | The predictor matrix. `sample_id` plus the approved predictors. No label. |
| `features.jsonl` | The same rows, one JSON object per line. |
| `outcomes.csv` | The label and every post-restore measurement, joined on `sample_id`. |
| `provenance.jsonl` | How each row came to exist: scenario, run, seed, timestamps, expected versus actual. |
| `excluded_cases.csv` | Every candidate that produced no row, with the reason. |
| `deterministic_rules.csv` | Cheap pre-restore rule outcomes, for use as a baseline, never as model input. |
| `train.csv`, `validation.csv`, `test.csv`, `holdout.csv` | The split files. These are the one place the target sits beside the features. |
| `split_manifest.json` | The seed, the strategy, the realised counts and the group assignments. |
| `schema.json` | The machine-readable feature contract. |
| `dataset_report.json` | The quality report. |
| `dataset_card.md` | A human-readable summary of this version. |

## Predictor features

Feature schema version **1.0**. Every column below is available before the
backup is restored. Nothing that becomes known only during or after a
restoration appears here.

| Column | Kind | Group | Nullable | Description |
| --- | --- | --- | --- | --- |
| `backup_size_bytes` | numeric | backup | no | Total package size recorded by the backup engine. |
| `database_size_bytes` | numeric | backup | yes | Size of the PostgreSQL archive in the package. |
| `object_storage_size_bytes` | numeric | backup | yes | Combined size of the captured objects. |
| `backup_duration_seconds` | numeric | backup | yes | Wall-clock time the capture took. |
| `file_count` | numeric | backup | no | Number of objects captured. |
| `warning_count` | numeric | backup | no | Warnings the backup engine recorded during capture. |
| `backup_age_hours` | numeric | backup | yes | Hours between the backup completing and this snapshot being captured. |
| `size_change_pct` | numeric | backup | yes | Percentage change in total size against the previous completed backup. |
| `file_count_change_pct` | numeric | backup | yes | Percentage change in object count against the previous completed backup. |
| `backup_duration_change_pct` | numeric | backup | yes | Percentage change in capture duration against the previous completed backup. |
| `backup_method` | categorical | backup | no | How the archive was produced. |
| `database_type` | categorical | backup | no | Protected database engine. |
| `consistency_mode` | categorical | backup | no | How the capture boundary was established. |
| `previous_backup_count` | numeric | historical | no | Completed backups of the same application that finished strictly before this snapshot. |
| `previous_verification_count` | numeric | historical | no | Verifications of the same application that reached a verdict before this snapshot. |
| `previous_verification_failure_rate` | numeric | historical | yes | Share of those earlier verifications that FAILED. |
| `hours_since_last_verification` | numeric | historical | yes | Hours since the application's most recent earlier verification verdict. |
| `previous_backup_size_bytes` | numeric | historical | yes | Total size of the previous completed backup. |
| `number_of_protected_services` | numeric | dependency | no | Distinct services the package depends on. |
| `expected_object_count` | numeric | dependency | yes | Objects the application's own records imply should exist. |
| `manifest_object_count` | numeric | dependency | yes | Object entries actually listed in the manifest. |
| `application_schema_version` | categorical | dependency | yes | Schema fingerprint recorded at capture time. |
| `schema_version_changed` | boolean | dependency | yes | Whether the fingerprint differs from the previous completed backup. |
| `dependency_metadata_mismatch_count` | numeric | dependency | no | Disagreements between independent pre-restore metadata sources. |
| `application_criticality` | categorical | policy | no | Business criticality of the protected application. |
| `configured_rpo_minutes` | numeric | policy | yes | Configured recovery point objective. |
| `configured_rto_minutes` | numeric | policy | yes | Configured recovery time objective. |

The three policy columns are kept separate from the 24 predictors. They
describe how much a failure would matter, not whether one is likely, and a
scheduling experiment may legitimately want them while a pure failure
predictor may not.

### Missing values

A value that was not observed is `null`. It is never imputed, and never
replaced with zero. `previous_verification_failure_rate` over zero
observations is unknown, not 0.0, and recording it as 0.0 would teach a model
that an untested application has a perfect record. `dataset_report.json`
counts the nulls per column so a consumer can decide what to do about them.

## Historical features and the time boundary

Historical features are computed strictly as of the snapshot timestamp:

- only backups that **completed before** `feature_captured_at` are counted;
- only verifications that **reached a verdict before** `feature_captured_at`
  are counted;
- the backup's **own** verification is always excluded, whenever it ran.

The labelling step re-checks this: a row whose snapshot was captured after its
verification started is excluded with `SNAPSHOT_AFTER_VERIFICATION` rather than
silently kept.

## Labels

| Verification outcome | Label | Meaning |
| --- | --- | --- |
| `PASSED` | `0` | The backup was restored and the application recovered. |
| `FAILED`, non-infrastructure category | `1` | Recovery was attempted and confirmed to fail. |
| `ERROR` | excluded | The lab failed, not the backup. |
| `INTERRUPTED` | excluded | The outcome is unknown. |
| `QUEUED`, `RUNNING` | excluded | No verdict yet. |
| `FAILED` with an infrastructure category | excluded | Self-contradictory; the reading is not guessed. |

The ERROR versus FAILED distinction is the heart of the dataset. A
verification that could not run says nothing about the backup it was testing.
Recording it as a failure would put a fabricated signal into the training data,
so it goes to `excluded_cases.csv` instead.

### Expected outcomes are not labels

Each scenario records an `expected_outcome`, which is an assertion about what
the injected fault should cause. It is never used as a label. When the
observed outcome differs, both values are kept, `outcome_matched_expectation`
is set to false, and the quality report lists the mismatch. A healthy scenario
that failed, or an injected fault that verified clean, is a finding worth
chasing, not a number to correct.

## Exclusion reasons

| Reason | When |
| --- | --- |
| `SCENARIO_NOT_COMPLETED` | The scenario failed, was skipped or was cancelled. |
| `NO_VERIFICATION` | The backup was never verified. |
| `VERIFICATION_INCOMPLETE` | The verification has not reached a verdict. |
| `INFRASTRUCTURE_ERROR` | The lab failed, not the backup. |
| `INTERRUPTED` | A restart cut the verification short. |
| `NO_FEATURE_SNAPSHOT` | No pre-verification features were captured. |
| `SNAPSHOT_AFTER_VERIFICATION` | The snapshot could already reflect the result. |
| `DUPLICATE_BACKUP` | The backup is already represented by another sample. |
| `AMBIGUOUS_OUTCOME` | The evidence does not support one reading. |

## Leakage prevention

The export **raises** rather than warns when any of the following is true:

- a forbidden column is present in the feature matrix;
- an identifier is used as a feature;
- a workload group appears in more than one split.

Columns that may never be predictors: `scenario_type`, `injected_fault_type`,
`fault_severity`, `expected_outcome`, `actual_outcome`, `restore_failed`,
`verification_status`, `failure_category`, post-restore checksum results,
post-restore missing-file counts, the actual verification duration, any
verification error message, scenario or backup identifiers, future historical
statistics, and the split label itself.

A column that perfectly separates the classes is reported as a **warning**, not
a fatal error. It is a research weakness to explain, and the right response is
to publish it in `dataset_report.json` rather than refuse to export the data.

### What the generator deliberately does not do

- It does not raise `warning_count` on faulty backups. A registered fixture
  inherits its source's warning count unchanged.
- It does not give faulty backups a distinguishable identifier pattern.
- It does not encode the injected fault in any predictive metadata.
- It includes healthy backups with unusual metadata (the
  `UNUSUAL_BUT_HEALTHY` scenario) so a model cannot learn that "unusual means
  broken".
- It includes faulty backups with entirely ordinary metadata (the
  `MISSING_REFERENCED_OBJECT` scenario, whose backup is a *correct* backup of a
  broken state).
- It does not resample or rebalance. Any oversampling must happen inside the
  training split after the split, never across the whole dataset.

## Splitting

Splits are **group-aware**, never row-level random. The group column is
`workload_group_id`: every scenario generated from the same workload lineage
shares one group, and a group is assigned whole.

Default ratios are 70/15/15. Because groups are assigned whole, the
realised counts differ from the requested ratios; `split_manifest.json` records
the realised counts, which are the truth. Groups are sorted deterministically,
shuffled with the split seed, then assigned largest-first to whichever split is
furthest below its target, breaking ties toward the split holding fewer
positives.

An optional holdout reserves whole groups by scenario type or workload profile,
for testing generalisation to a fault the model never saw.

Splitting fewer than six groups is refused as unusable, and the result says so.

## Deterministic rule baseline

`deterministic_rules.csv` records five cheap pre-restore checks:
`rule_manifest_unreadable`, `rule_manifest_invalid`, `rule_artifact_missing`,
`rule_recorded_size_mismatch` and `rule_any_finding`.

These are the baseline any model must beat. They are shipped separately from
the feature matrix precisely so that a model cannot be credited with
rediscovering "the manifest lists a file that is not there".

## Scenario types

| Type | Expected | What it does |
| --- | --- | --- |
| `HEALTHY` | PASSED | A clean workload, captured and verified normally. |
| `UNUSUAL_BUT_HEALTHY` | PASSED | A large, legitimate burst of oversized valid invoices. Alarming metadata, sound backup. |
| `MISSING_REFERENCED_OBJECT` | FAILED | Invoice documents deleted while their rows remain. The backup is correct; the state is not. |
| `INVALID_PDF` | FAILED | Documents replaced with structurally invalid, inert content. |
| `CORRUPTED_BACKUP_ARTIFACT` | FAILED | A fixture derived from a real package, with bytes flipped in place. |
| `TEMPORAL_MISMATCH` | FAILED | A newer database archive paired with older objects. |
| `SCHEMA_INCOMPATIBILITY` | FAILED | Controlled schema damage from a fixed statement table. |
| `VERIFICATION_INFRASTRUCTURE_ERROR` | ERROR | The lab itself is made to fail, producing a genuine ERROR that must be excluded. |

All generated customers, invoices and documents are fictional. No ransomware,
executable or macro content is produced anywhere in this project.

## Generating a dataset

```bash
# 1. Enable research mode in .env
#    RESEARCH_MODE_ENABLED=true
#    RESEARCH_INTERNAL_TOKEN=<a value you choose>

# 2. Start the research profile
docker compose --profile research up --build -d

# 3. Validate the configuration offline first
docker compose exec research-runner python -m research.cli validate-config \
    --config research/configs/smoke.json
docker compose exec research-runner python -m research.cli plan \
    --config research/configs/smoke.json

# 4. Generate
docker compose exec research-runner python -m research.cli generate \
    --config research/configs/smoke.json

# 5. Export and inspect
docker compose exec research-runner python -m research.cli export \
    --dataset-version v1 --run-id RR-0001
docker compose exec research-runner python -m research.cli validate \
    --dataset-version v1
```

PowerShell uses a backtick for line continuation:

```powershell
docker compose exec research-runner python -m research.cli generate `
    --config research/configs/smoke.json
```

Two configurations ship with the project:

| Config | Scenarios | Groups | Estimated storage |
| --- | --- | --- | --- |
| `research/configs/smoke.json` | 16 | 6 | about 63 MB |
| `research/configs/pilot.json` | 120 | 30 | about 852 MB |

The smoke configuration exists to prove the pipeline end to end. A dataset
useful for Task A needs the pilot configuration or larger.

## Reproducibility

A run is reproducible from its configuration plus its seed. Per-scenario seeds
are derived with SHA-256 over the run seed, the group id and a purpose string,
never with Python's `hash()`, which is randomised per process. Re-running the
same configuration produces the same plan: the same scenario ordering, the same
group assignments and the same workload shapes.

The *outcomes* are not guaranteed identical, because they come from real
executions. That is the point.

## How the dataset is consumed

Phase 5 reads these exports directly. `app.ml.dataset` loads
`features.csv`, `outcomes.csv`, `provenance.jsonl`, the split files and
`deterministic_rules.csv`, then refuses to train unless the dataset meets
the eligibility rules in [ML.md](ML.md#dataset-validation).

Two details of this format matter to the loader:

- A **blank cell loads as null, never as zero.** The distinction between
  "not measured" and "measured as zero" is preserved all the way to the
  imputer, which adds an indicator column recording that the value was
  missing.
- **The split files are authoritative.** Group disjointness is re-checked
  at load time rather than trusted, and a sample appearing in two splits
  stops training.

The predictor allowlist in `backend/app/research/schema.py` is the single
source of truth for both phases. A column is used because it is on that
list, not because it is present in the file.

## Requirements for scheduling evaluation (Phase 6 harness, Phase 7 use)

`app.scheduling.evaluation` replays held-out rows through every scheduling
strategy. It reads the same export, and needs more from it than training
does:

| Need | Where it comes from | Used by |
| --- | --- | --- |
| Ground-truth label | `outcomes.csv` `label` (executed verification only) | metrics, after selection |
| Observed verification cost | `outcomes.csv` `total_verification_duration_seconds` | metrics (held-out rows); estimated cost (training rows only) |
| Workload group | `provenance.jsonl` `workload_group_id` | grouped bootstrap resampling |
| Pre-test candidate features | `features.csv`, **with policy columns** (`application_criticality`) | strategies |
| Deterministic pre-test findings | `deterministic_rules.csv` | the RULE_BASED baseline |
| Splits | `train.csv`, `validation.csv`, `test.csv`, optional `holdout.csv` | train for cost estimates, validation for weights, test for the comparison |

Leakage rules the harness enforces:

- **Labels and observed costs never reach a strategy.** Each row becomes a
  label-free candidate and a hidden outcome; strategies only receive
  candidates.
- **Estimated costs come from the training split** (its median observed
  duration). A held-out row's own duration is an evaluation measurement only.
- **Budgets are fractions of the pool's total estimated cost**, never of
  observed cost.
- **The model must be research-trained on the same dataset version**, so its
  test split is genuinely held out. The training split is refused; the
  validation split is accepted only for choosing weights and is flagged
  optimistic.
- Rows without an observed cost or label are excluded and counted; if more
  than half of the split is affected, the evaluation is refused.
- Grouped resampling and intervals are computed only with at least 10
  independent workload groups.

A dataset whose `is_research_data` is false produces only reports marked "NOT
research evidence", and the CLI refuses it outright.

Phase 7: replay defaults to `ONLINE_PARITY`, which ignores
`dependency_metadata_mismatch_count` and `deterministic_rules.csv` when
building candidates, because the live planner cannot see them. The export has
no per-backup verification history, so offline PERIODIC is an oldest-first
proxy. `python -m app.experiments report` compiles Experiments 1-6 from the
control plane and saved reports, marking any section without data PENDING. The Phase 4 export
already writes every column above; nothing new is required of the generator.

## Honest limitations

- The dataset comes from one synthetic application on one lab, so a model
  trained on it should not be presented as generalising to real production
  estates.
- Faults are injected from a fixed catalogue of eight scenario types. Real
  backup failures are more varied.
- Class balance is a property of the configuration, not of reality. The
  observed ratio of unrecoverable backups says nothing about the base rate in
  any real system.
- Historical features are thin early in a run, because there is little history
  to compute them from. They are null, and the report counts them.
- Group count, not row count, bounds how much a split can tell you. A dataset
  with 120 rows over 6 groups has 6 independent observations for splitting
  purposes.
