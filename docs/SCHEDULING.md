# Verification scheduling (Phase 6)

RecoverabilityLab can verify a backup by actually restoring it into the
isolated recovery environment and testing the restored application (Phase 3).
That is expensive: one verification at a time, minutes each. Phase 6 decides
**which completed backups deserve that test** within a limited verification
budget, runs the selected ones through the existing Phase 3 worker, and
records what actually happened.

> **Status.** The scheduler is implemented and covered by Docker-independent
> tests. **No verification plan has been executed against a live stack**,
> **no operational model exists**, and **no scheduling experiment has been
> run**. Every plan generated in this repository today uses the explicit
> non-ML fallback. Nothing here claims the proposed method beats any
> baseline; that is what Phase 7 must measure.

Contents:

1. [Research motivation](#1-research-motivation)
2. [Two schedulers, kept apart](#2-two-schedulers-kept-apart)
3. [Candidate eligibility](#3-candidate-eligibility)
4. [Prediction integration](#4-prediction-integration)
5. [Application criticality](#5-application-criticality)
6. [Dependency indicators](#6-dependency-indicators)
7. [Verification urgency and anti-starvation](#7-verification-urgency-and-anti-starvation)
8. [Cost estimation](#8-cost-estimation)
9. [The utility function](#9-the-utility-function)
10. [Strategies and baselines](#10-strategies-and-baselines)
11. [Budget-constrained selection](#11-budget-constrained-selection)
12. [Fallback without a model](#12-fallback-without-a-model)
13. [Explainability](#13-explainability)
14. [Plan lifecycle and execution](#14-plan-lifecycle-and-execution)
15. [Runtime budget accounting](#15-runtime-budget-accounting)
16. [Verification policies and periodic scheduling](#16-verification-policies-and-periodic-scheduling)
17. [Research evaluation methodology](#17-research-evaluation-methodology)
18. [API, CLI and configuration](#18-api-cli-and-configuration)
19. [Known limitations](#19-known-limitations)

## 1. Research motivation

The project's hypothesis (PROJECT_CONTEXT.md, section 1.2) is that under
equal verification resources, a scheduler that combines predicted failure
risk, model uncertainty, application importance, dependency information and
estimated cost can find more unrecoverable backups than random, periodic,
newest-first or risk-only selection. Phase 6 builds that scheduler and every
baseline behind one shared interface, so Phase 7 can compare them fairly. It
does not test the hypothesis.

## 2. Two schedulers, kept apart

| | Backup scheduler (Phase 2) | Verification scheduler (Phase 6) |
|---|---|---|
| Decides | When a backup is **created** | Which completed backups are **restored and tested** |
| Policy table | `backup_policies` | `verification_policies` |
| Thread | `rlab-backup-scheduler` | `rlab-verification-scheduler` |
| Produces | `Backup` + `Job` | `VerificationPlan` + items, then Phase 3 verification jobs |

A scheduled backup never implies a scheduled restore test. The two never
share a policy, a table or a thread.

## 3. Candidate eligibility

`app/scheduling/candidates.py`. A backup is an **eligible candidate** when all
of the following hold:

| Rule | Exclusion reason when it fails |
|---|---|
| Backup status is `COMPLETED` | `BACKUP_NOT_COMPLETED` (incomplete backups are counted, not listed) |
| A manifest is recorded | `NO_MANIFEST_REFERENCE` |
| Its application is registered | `APPLICATION_NOT_REGISTERED` |
| Not a research fixture (`BK-RSC-` id or `research/` prefix) | `RESEARCH_FIXTURE` (always) |
| Not a research workload backup, unless the policy includes them and research mode is on | `RESEARCH_WORKLOAD_BACKUP` |
| No verification in progress | `CURRENTLY_VERIFYING` |
| Not reserved by an approved, running or interrupted plan | `RESERVED_BY_ACTIVE_PLAN` |
| Inside the policy's application scope | counted as out of scope |
| Retest rules, below | `RECENTLY_VERIFIED`, `FAILED_RETEST_NOT_DUE`, `INCONCLUSIVE_RETEST_NOT_DUE` |

Retest rules, by the backup's current readiness:

| Readiness | Eligible when | Eligibility reason |
|---|---|---|
| `UNTESTED` | always | `NEVER_VERIFIED` |
| `VERIFIED` | last successful verification older than `verified_backup_retest_interval_hours` (default 720) | `STALE_VERIFICATION_EVIDENCE` |
| `VERIFICATION_FAILED` | last run older than `failed_backup_retest_interval_hours` (default 24) | `RETEST_AFTER_FAILURE` |
| `INCONCLUSIVE` | last run older than `inconclusive_retest_interval_hours` (default 6) | `RETEST_AFTER_INCONCLUSIVE` |

A recently verified backup is excluded rather than retested every cycle.

**One snapshot per plan.** Discovery reads every backup once, classifies it,
and the result is frozen into the plan's items. Execution never rediscovers.
If the pool exceeds `maximum_candidate_count`, the most stale candidates are
kept (overdue first) *before* any strategy sees the pool, so every strategy
receives the same candidates. The excess is recorded as
`CANDIDATE_LIMIT_REACHED`.

**Re-checked before dispatch.** Immediately before each verification is
dispatched, the same eligibility function runs again (ignoring the plan's own
reservation). A backup that became ineligible, for example because an
operator verified it manually in the meantime, is skipped with
`BECAME_INELIGIBLE: <reason>`.

## 4. Prediction integration

`app/scheduling/planning.py` reuses the Phase 5 inference service; it trains
nothing and activates nothing.

1. **Resolve one model.** The active model must exist, have origin `RESEARCH`
   (a test-only `FIXTURE` model is refused even if it were active), and match
   the build's feature schema. Otherwise the model is unavailable, with the
   reason recorded.
2. **Reuse fresh predictions.** For each eligible candidate, the newest
   `AVAILABLE` prediction **by that same model**, under the same schema and no
   older than `prediction_max_age_minutes` (default 1440), is used.
   Predictions by any other model, or stale ones, are ignored. One plan never
   mixes models.
3. **Otherwise generate.** `inference.predict_backup(..., model=<resolved>)` is
   called, which persists a normal prediction row. At most `ML_MAX_BATCH_SIZE`
   predictions are generated per plan; the rest are recorded as
   `NOT_GENERATED_BATCH_LIMIT`.
4. **Keep unavailable answers honest.** When inference cannot predict, its
   actual status (`MODEL_UNAVAILABLE`, `INSUFFICIENT_DATA`,
   `INCOMPATIBLE_FEATURE_SCHEMA`, `INFERENCE_ERROR`) is stored on the item with a
   null probability. Nothing is substituted.

Used fields: calibrated `failure_probability`, `uncertainty_score`,
`input_quality_flags`, `model_version`, `predicted_at`, `feature_schema_version`.

**Input-quality flags.** `UNSEEN_CATEGORY`, `NUMERIC_OUT_OF_TRAINING_RANGE` and
`MANY_MISSING_FEATURES` mark a candidate as *unfamiliar*. That raises its
effective uncertainty to at least 0.5 (more reason to test), and the
explanation says it is not evidence of failure. `NO_HISTORICAL_FEATURES` alone
does not count as unfamiliar.

**A prediction never changes verification status.** Planning writes plan rows
and, through the inference service, prediction rows. Nothing else.

## 5. Application criticality

Business impact, not failure likelihood. The application schema has four
levels, so the suggested scale is extended evenly:

| `applications.criticality` | Normalised weight |
|---|---|
| `low` | 0.25 |
| `medium` | 0.50 |
| `high` | 0.75 |
| `critical` | 1.00 |
| unknown | 0.50, flagged unknown (documented missing-data policy) |

## 6. Dependency indicators

`scoring.dependency_indicator()` averages only the sub-indicators that are
genuinely known before restoration:

| Sub-indicator | Value | Online plan | Offline replay |
|---|---|---|---|
| Schema fingerprint changed since previous backup | 1 changed, 0 unchanged | from `backups.application_schema_version` and the previous backup | `schema_version_changed` |
| Pre-restore metadata disagreements | 0, 0.5, 1 for two or more | **unknown**: the planner does not read manifests | `dependency_metadata_mismatch_count` |
| Protected services | 1 service 0, 2 services 0.5, 3+ 1 | from the backup's object count | `number_of_protected_services` |

Unknown sub-indicators are left out of the mean, never guessed. If none is
known the indicator is null, contributes nothing to utility, and is reported
as `DEPENDENCY_UNKNOWN`. It is an indicator of structural exposure, not a
probability. Deterministic findings that *prove* a package broken are a
separate thing (section 10, RULE_BASED); the model is never credited with
them.

## 7. Verification urgency and anti-starvation

`scoring.verification_urgency()`, bounded to [0, 1], separate from failure
probability:

```text
staleness       = hours since this backup was last verified,
                  or since it was created if it never was
reference       = retest interval for its readiness
                  (maximum_deferral_hours when untested)
backup_urgency  = min(1, staleness / reference)
app_urgency     = min(1, hours since the application's last verdict / maximum_deferral_hours)
                  (1.0 when the application has no verdict at all)
urgency         = 0.75 * backup_urgency + 0.25 * app_urgency
```

**Overdue rule.** A backup that has never been proven recoverable (`UNTESTED`
or `INCONCLUSIVE`) and has waited at least `maximum_deferral_hours` (default
168) is **overdue**. Every strategy considers overdue candidates first, in
its own order, before anything else. This is the anti-starvation mechanism:
a backup with a low predicted risk cannot be deferred forever. It is still
subject to the budget: an overdue backup that does not fit is deferred with
the budget reason, never forced through.

## 8. Cost estimation

`app/scheduling/cost_estimation.py`. Budget unit: **seconds of sandbox
verification time**. This is not a production RTO.

| Order | Method | When |
|---|---|---|
| 1 | `HISTORICAL_MEDIAN_APPLICATION` | at least `SCHEDULING_MIN_HISTORY_SAMPLES` (3) conclusive runs for the application |
| 2 | `HISTORICAL_MEDIAN_ALL_APPLICATIONS` | enough conclusive runs across all applications |
| 3 | `SIZE_BASED_DEVELOPMENT_ESTIMATE` | `overhead + total_bytes / throughput + objects * per_object` with development constants (120 s, 20 MB/s, 0.25 s) |
| 4 | `CONSERVATIVE_DEVELOPMENT_DEFAULT` | size unknown: `SCHEDULING_DEFAULT_COST_SECONDS` (600) |

- History is the newest `SCHEDULING_HISTORY_WINDOW` (20) **conclusive**
  (`PASSED`/`FAILED`) runs that **completed before the estimate time**. A
  backup's own future verification cannot inform its estimate. `ERROR` and
  `INTERRUPTED` runs are excluded because a run that stopped early would make
  estimates optimistic. Non-finite or non-positive durations are ignored and
  flagged.
- Every estimate is raised to the policy's
  `minimum_estimated_test_cost_seconds` (`RAISED_TO_POLICY_MINIMUM`) and capped
  at `VERIFICATION_TIMEOUT_SECONDS + 120` (`CAPPED_AT_HARD_TIMEOUT`), since no
  verification can run longer.
- Each estimate carries `estimated_duration_seconds`, `estimation_method`,
  `relevant_historical_sample_count`, `cost_quality_flags` and
  `estimation_timestamp`. Development-constant estimates are flagged
  `DEVELOPMENT_DEFAULT_CONSTANTS` and `INSUFFICIENT_HISTORY`.
- After execution each item records its **measured** duration
  (`actual_cost_seconds`), and the report shows estimate error per item, for
  later evaluation of the estimator.

## 9. The utility function

`app/scheduling/scoring.py`. This is the project's research hypothesis, not
an established optimum.

```text
risk_component        = failure_probability * criticality          in [0, 1]
uncertainty_component = effective uncertainty                       in [0, 1]
dependency_component  = dependency_indicator, or 0 when unknown     in [0, 1]
urgency_component     = verification urgency                        in [0, 1]

utility  = w_risk * risk + w_unc * uncertainty + w_dep * dependency + w_urg * urgency
priority = utility / max(estimated_cost_seconds, 1)
```

| Item | Rule |
|---|---|
| Weights | finite, 0 to 10; at least one positive for UNCERTAINTY_AWARE. Development defaults: risk 1.0, uncertainty 0.5, dependency 0.25, urgency 0.25. **Not empirically tuned.** |
| Normalisation | components are each in [0, 1]; weights are used as given, because scaling all weights by one positive constant does not change the ranking. Normalised weights are reported for readability. |
| Missing probability | risk term is 0 **and flagged** `PREDICTION_UNAVAILABLE`; the uncertainty term is then 1.0 ("unknown is maximally uncertain"). Never silently zero risk. |
| Missing uncertainty estimate | treated as 1.0, flagged |
| Unfamiliar input | uncertainty at least 0.5, flagged |
| Finite values | non-finite inputs raise; a non-finite result raises |
| Division | cost floored at 1 s |
| Tie-breaking | higher priority, then lower cost, then backup id |

Each item stores every component, the utility, the priority, the strategy,
the configuration version and the scheduler version.

Weights may later be chosen on **validation** data only (section 17). The
held-out test split must never be used to tune them.

## 10. Strategies and baselines

`app/scheduling/algorithms.py`. All six take the same label-free
`SchedulingCandidate` records and share one selection routine.

| Strategy | Needs model | Order |
|---|---|---|
| `RANDOM` | no | seeded shuffle; the seed is recorded on the plan |
| `NEWEST_FIRST` | no | most recently created first |
| `PERIODIC` | no | longest since last verified (or created) first |
| `RULE_BASED` | no | documented pre-test rules, below; then staleness |
| `RISK_ONLY` | yes | `failure_probability / cost`; **no** uncertainty, criticality or urgency. Unscored candidates form a tier after every scored one |
| `UNCERTAINTY_AWARE` | yes | the utility above, per estimated second. **The proposed method.** |

**How cost enters each strategy.** Every strategy is subject to the same
budget and test limit. RISK_ONLY and UNCERTAINTY_AWARE rank by value per
estimated second, so the only difference between them is the extra terms;
the four non-ML baselines rank by their own rule and are filled greedily
under the same budget. These are simple, documented baselines; they do not
represent every commercial backup product.

**RULE_BASED rules** (`scoring.rule_findings`), each fired only when its
input is known:

| Rule | Online plan source | Offline replay source |
|---|---|---|
| `WARNINGS_RECORDED` | `warning_count > 0` | `warning_count` |
| `PREVIOUS_VERIFICATION_UNSUCCESSFUL` | readiness is `VERIFICATION_FAILED` or `INCONCLUSIVE` | not available |
| `LARGE_SIZE_CHANGE` | abs size change ratio at least 50% | `size_change_pct` |
| `OBJECT_COUNT_DECREASED` | `file_count_change < 0` | `file_count_change_pct < 0` |
| `SCHEMA_CHANGED` | schema fingerprint changed | `schema_version_changed` |
| `APPLICATION_RECENT_FAILURE` | application's latest verdict was `FAILED` | `previous_verification_failure_rate > 0` |
| `DETERMINISTIC_PRETEST_FINDING` | not available (needs the manifest) | `rule_any_finding` from `deterministic_rules.csv` |

`rule_score = weighted rules fired / 8`, where a deterministic finding counts
double because it is proof, not a heuristic. If a deterministic check already
establishes a failure, the credit belongs to the rule.

## 11. Budget-constrained selection

Greedy (default): overdue candidates first, then the strategy's order. Each
candidate is selected if it fits, otherwise deferred with a reason, and the
scan continues so a cheaper candidate further down can still use the
remaining budget.

| Deferral reason | Meaning |
|---|---|
| `EXCEEDS_TOTAL_BUDGET` | its estimate alone is larger than the whole budget |
| `INSUFFICIENT_REMAINING_BUDGET` | it does not fit after higher-ranked selections |
| `MAXIMUM_TESTS_REACHED` | the plan already holds its test limit |
| `NOT_IN_OPTIMAL_SUBSET` | knapsack only: the optimum did better without it |

**Guarantee:** the sum of selected *estimated* costs never exceeds the budget.
This is enforced in code and by a database check constraint on the plan.

**Optional 0/1 knapsack** (`selection_method = KNAPSACK`), for RISK_ONLY and
UNCERTAINTY_AWARE only (other strategies have no utility; they fall back to
greedy and the plan says so). It maximises the total *utility* of the
selected set under the budget and test limit, where greedy ranks by that same
utility divided by cost, so the two share one utility definition. Costs are
integerised to units of `ceil(budget / 2000)` seconds, rounding each cost
**up** and the budget **down**, so rounding can never produce a plan over
budget. Beyond 3,000,000 DP operations it falls back to greedy with a note.

Greedy is transparent; it is **not** claimed to be optimal. A test
demonstrates a case where knapsack finds more utility than greedy.

A **deferred backup is not healthy or low risk.** It may simply not fit this
budget window.

## 12. Fallback without a model

No operational model exists today, so this is the path that will run first.

| Situation | Plan `model_status` | `actual_strategy` |
|---|---|---|
| Non-ML strategy requested | `NOT_REQUIRED` | as requested |
| ML strategy, no active compatible research model (or ML disabled) | `MODEL_UNAVAILABLE` | the policy's `fallback_strategy` (default `RULE_BASED`) |
| ML strategy, model active, **no** eligible candidate could be scored | `NO_PREDICTIONS_AVAILABLE` | fallback |
| ML strategy, model active, some candidates scored | `AVAILABLE` | as requested; unscored candidates use the documented policy |

Fallback plans record the requested strategy, the actual strategy and
`fallback_reason`; store **no** probabilities, uncertainty or utility; carry
`ai_assisted: false`; and their explanations include
`FALLBACK_STRATEGY_USED` and never a model-derived reason. The UI and the
report state that the plan is not AI-generated.

**Unscored candidates when the model is partially available.** Under
UNCERTAINTY_AWARE they are treated as maximally uncertain, so they are not
buried. Under RISK_ONLY they rank after scored candidates. Under every
strategy the overdue rule bounds how long they can wait.

## 13. Explainability

`app/scheduling/explanations.py` builds a structured explanation for every
item from fixed templates filled with the decision's actual inputs. No LLM.

```json
{
  "backup_id": "BK-0103",
  "decision": "SELECTED",
  "strategy": "UNCERTAINTY_AWARE",
  "model_used": true,
  "failure_probability": 0.18,
  "uncertainty_score": 0.80,
  "application_criticality": 0.75,
  "estimated_cost_seconds": 240,
  "priority_score": 0.0034,
  "reasons": [
    {"code": "HIGH_UNCERTAINTY", "text": "Model uncertainty is high (0.80); testing would resolve it."},
    {"code": "HIGH_APPLICATION_CRITICALITY", "text": "Business-critical application (criticality high)."},
    {"code": "FITS_REMAINING_BUDGET", "text": "Fits the remaining verification budget."}
  ],
  "disclaimer": "Selection is a reason to test this backup. It is not evidence that the backup is corrupted or unrecoverable."
}
```

The values above are illustrative.

Supported reason codes include high predicted risk, high uncertainty, high
criticality, dependency indicators present, verification overdue, low
estimated cost, fits budget, insufficient budget, exceeds budget, maximum
tests reached, prediction unavailable, unfamiliar input, rule findings,
fallback used, and every eligibility and exclusion reason. Explanation
thresholds (probability 0.5, uncertainty 0.5, criticality 0.75, dependency
0.5) choose which sentences appear; they play no part in ranking. Model
reasons appear only when the actual strategy used the model.

## 14. Plan lifecycle and execution

```mermaid
stateDiagram-v2
    [*] --> DRAFT: generate
    DRAFT --> APPROVED: approve, reserve selected
    DRAFT --> CANCELLED: cancel
    APPROVED --> RUNNING: execute
    APPROVED --> CANCELLED: cancel
    RUNNING --> COMPLETED: all verified, conclusive
    RUNNING --> PARTIALLY_COMPLETED: some skipped or inconclusive
    RUNNING --> FAILED: nothing could be verified
    RUNNING --> CANCELLED: cancel
    RUNNING --> INTERRUPTED: backend restart
    INTERRUPTED --> RUNNING: execute again
    INTERRUPTED --> CANCELLED: cancel
```

### Planning workflow

```mermaid
flowchart TB
    start["Plan request<br/>policy plus overrides"] --> validate["Validate configuration"]
    validate --> discover["Discover candidates<br/>one snapshot"]
    discover --> excluded["Record exclusion reasons"]
    discover --> needml{"ML strategy<br/>requested?"}
    needml -->|No| costs["Estimate costs<br/>history before now"]
    needml -->|Yes| model{"Active research<br/>model?"}
    model -->|No| fallback["Fallback strategy<br/>MODEL_UNAVAILABLE"]
    model -->|Yes| preds["Fresh stored prediction<br/>or Phase 5 inference"]
    preds --> anyscored{"Any candidate<br/>scored?"}
    anyscored -->|No| fallback
    anyscored -->|Yes| costs
    fallback --> costs
    costs --> score["Urgency, dependency,<br/>rules, utility"]
    score --> select["Overdue first, then strategy order<br/>greedy or knapsack"]
    select --> persist["Persist DRAFT plan<br/>items and explanations"]
```

### Execution workflow

Execution is a durable state machine advanced by `execution.tick()`, which the
single `rlab-verification-scheduler` thread calls every
`VERIFICATION_SCHEDULER_POLL_SECONDS`. The existing worker thread executes
the verification jobs exactly as it does for a manual verification.

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant API as Control plane API
    participant SCH as Verification scheduler thread
    participant VS as Phase 3 verification service
    participant W as Existing worker thread
    participant V as Verifier and recovery lab
    Op->>API: POST plans/{id}/approve
    API->>API: reserve selected backups
    Op->>API: POST plans/{id}/execute
    API-->>Op: 202 RUNNING
    loop each tick
        SCH->>SCH: record finished item, release reservation
        SCH->>SCH: check budget, limits, re-check eligibility
        SCH->>VS: request_verification SCHEDULED
        VS-->>SCH: run and job, item linked in same transaction
        W->>V: execute verification job
        V-->>W: PASSED, FAILED or ERROR
        W->>VS: finalise run, backup readiness
    end
    SCH->>API: COMPLETED or PARTIALLY_COMPLETED or FAILED
```

Properties:

- **Reuses Phase 3 entirely.** `request_verification(trigger_type="SCHEDULED")`
  creates the run and job; the existing worker executes it. No second restore
  engine, no production recovery, no new permission.
- **Sequential.** One dispatched item at a time per plan, and the Phase 3
  single-run rule applies across everything: if any verification (manual or
  from another plan) is using the lab, the plan waits
  (`WAITING_FOR_ENVIRONMENT`) instead of skipping.
- **No duplicate dispatch.** The item is linked to its run inside the
  transaction that creates the run. The tick holds a process lock.
  Reservations are backed by a partial unique index
  (`uq_verification_plan_items_active_reservation`), so two plans cannot hold
  the same backup.
- **Single execution owner.** `POST .../execute` and the CLI `execute` only mark
  the plan `RUNNING`; only the backend's scheduler thread dispatches.
- **Restart.** On startup, Phase 3 marks the in-flight run `INTERRUPTED`
  (inconclusive), then every `RUNNING` plan becomes `INTERRUPTED` with its
  pending reservations kept. The next tick records the interrupted outcome.
  The operator resumes with `execute` or releases the reservations with
  `cancel`.
- **Cancellation.** Pending items are cancelled and released immediately. A
  verification already running finishes safely and its outcome is still
  recorded.
- **Manual verification stays compatible.** A manual verify of a reserved
  backup is allowed by Phase 3; the plan's pre-dispatch re-check then skips it
  as `RECENTLY_VERIFIED` (or waits while it runs).

Completion rule: no item verified, `FAILED`; every selected item verified with
a conclusive verdict and nothing skipped, `COMPLETED`; otherwise
`PARTIALLY_COMPLETED`. An `ERROR` or `INTERRUPTED` outcome is inconclusive, not
a failed backup.

## 15. Runtime budget accounting

| Term | Definition |
|---|---|
| Planning budget | `budget_seconds`; bounds the sum of **estimated** costs at selection. Never exceeded. |
| Estimated selected cost | `estimated_total_cost_seconds` |
| Execution budget | the same number of seconds, consumed by **measured** verification durations (`actual_consumed_seconds`) |
| Remaining execution budget | `budget_seconds - actual_consumed_seconds` (negative after an overrun) |
| Overrun | `budget_overrun_seconds = max(0, consumed - budget)` |
| Per-job hard timeout | `VERIFICATION_TIMEOUT_SECONDS` (worker) plus the control plane's 120 s poll margin |

Before each dispatch the scheduler checks that the next item's estimate fits
the remaining execution budget and that the test limit is not reached;
otherwise the item is skipped (`INSUFFICIENT_EXECUTION_BUDGET` or
`MAXIMUM_TESTS_REACHED`) and the scan continues. A verification that is
already running is **never** terminated to honour an estimate; the only hard
limit is the existing per-run timeout, which records `ERROR`/`INFRA_TIMEOUT`
safely through Phase 3. **Strict runtime enforcement is therefore not
claimed: a plan can overrun its budget, and the report shows by how much.**

## 16. Verification policies and periodic scheduling

A verification policy (`verification_policies`, managed at
`/api/v1/verification-policies`) holds every knob above. Policies are created
**disabled** and in **MANUAL_APPROVAL** mode.

| Field | Default | Bounds |
|---|---|---|
| `scheduling_strategy` | `UNCERTAINTY_AWARE` | one of six |
| `fallback_strategy` | `RULE_BASED` | non-ML only |
| `selection_method` | `GREEDY` | `GREEDY`, `KNAPSACK` |
| `execution_mode` | `MANUAL_APPROVAL` | `AUTOMATIC` also needs `SCHEDULING_AUTOMATIC_EXECUTION_ALLOWED=true` |
| `schedule_interval_minutes` | 1440 | 15 to 10,080 |
| `verification_budget_seconds` | 3600 | 60 to `SCHEDULING_MAX_BUDGET_SECONDS` |
| `maximum_tests_per_plan` | 5 | 1 to `SCHEDULING_MAX_TESTS_PER_PLAN` |
| `maximum_candidate_count` | 100 | 1 to `SCHEDULING_MAX_CANDIDATES` |
| `minimum_estimated_test_cost_seconds` | 60 | 1 to 7200, not above the budget |
| `prediction_max_age_minutes` | 1440 | 1 to 10,080 |
| `verified_backup_retest_interval_hours` | 720 | 1 to 8760 |
| `failed_backup_retest_interval_hours` | 24 | 1 to 8760 |
| `inconclusive_retest_interval_hours` | 6 | 1 to 8760 |
| `maximum_deferral_hours` | 168 | 1 to 8760 |
| `include_research_backups` | false | needs research mode |
| `risk_weight`, `uncertainty_weight`, `dependency_weight`, `urgency_weight` | 1.0, 0.5, 0.25, 0.25 | finite, 0 to 10 |
| `random_seed` | 42 | 0 to 2^31-1 |

These are documented development defaults, not empirically optimal values.
The verification budget is independent of the backup schedule.

**Periodic generation** (`execution.generate_scheduled_plans`, in the
scheduler thread): for each **enabled** policy whose interval has elapsed,
skip if it already has a DRAFT, APPROVED, RUNNING or INTERRUPTED plan (no
overlapping plans for one policy); generate a plan with
`trigger_type = SCHEDULED`; create nothing when no backup is eligible. An
AUTOMATIC policy's plan is approved and started only when the deployment
switch allows it; otherwise it waits as a DRAFT. Approval also refuses a
second active plan for the same policy, and refuses a model-based draft whose
predictions have aged past the freshness window. Research fault injection is
never enabled by any of this.

## 17. Research evaluation methodology

`app/scheduling/evaluation.py`, driven by `python -m app.scheduling.cli
evaluate` and `tune`. It exists for Phase 7. **It has not been run on research
data**, because no research dataset or research model exists.

```mermaid
flowchart TB
    ds["Registered Phase 4 dataset<br/>held-out split"] --> split["Split row into two objects"]
    model["Research-trained model<br/>same dataset version"] --> preds["Score held-out rows<br/>features only"]
    split --> cand["Label-free candidate<br/>features, prediction, estimated cost"]
    split --> hidden["Hidden outcome<br/>label, observed cost"]
    preds --> cand
    train["Training split<br/>observed durations"] --> est["Estimated cost<br/>training median"]
    est --> cand
    cand --> pools["Same pools for all strategies<br/>full split or grouped bootstrap"]
    pools --> run["Run six strategies and ablations<br/>equal budgets"]
    run --> sel["Selections"]
    sel --> metrics["Metrics after selection"]
    hidden --> metrics
    metrics --> report["Report with evidence flag"]
```

**Inputs:** a registered dataset version (Phase 4 export), a registered model
id, a split, budget fractions, seeds. No command accepts a filesystem path.

**Leakage prevention.**

- Each held-out row becomes a label-free `SchedulingCandidate` plus a hidden
  `ReplayOutcome`. Strategies only ever receive candidates; there is no label
  field to read. A test permutes labels and checks selections do not change.
- Estimated costs are the **training split's** median observed duration;
  held-out rows' own durations are the evaluation measurement only.
- Budgets are fractions of the pool's total *estimated* cost.
- The model must be research-trained and trained on the same dataset version,
  so its test split is genuinely held out.
- The training split cannot be evaluated. `validation` is allowed but
  flagged optimistic (it selected and calibrated the model); it is the split
  for choosing weights. `tune` refuses any split but validation.

**Fairness.** Every strategy sees the same pool, estimated costs, budget, test
limit and overdue rule. RANDOM is repeated over `--random-repeats` seeds.

**Metrics** per strategy and budget: selected count; actual observed cost;
confirmed failures found and missed; healthy backups verified; recall within
budget; selected-set precision; failures per hour of verification; budget
utilisation; overrun seconds and overrun rate; and criticality-weighted
recall reported separately from unweighted recall. Undefined metrics (for
example recall with no failures) are null, never zero.

**Uncertainty in the comparison.** `--resampling GROUP_BOOTSTRAP` resamples
whole workload groups with replacement and reports 95% percentile intervals,
but only when the split has at least 10 independent groups; otherwise the
whole split is used once and the report says no interval was computed.

**Ablations:** `RISK_ONLY`, `ABLATION_RISK_UNCERTAINTY` (risk plus uncertainty,
no criticality), `ABLATION_RISK_UNCERTAINTY_CONTEXT` (plus criticality and
dependency), and `UNCERTAINTY_AWARE` (plus urgency).

**Output:** `research_data_dir/scheduling_evaluations/<id>/report.json` and
`results.csv`. Each report carries `results_are_research_evidence`, true only
for research data, a research model and a test or holdout split. The Research
evaluation section of the console lists these reports and otherwise shows an
honest empty state.

## 18. API, CLI and configuration

### Endpoints (`/api/v1`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/verification-policies` | List policies |
| POST | `/verification-policies` | Create (201; 409 duplicate name; 422 invalid) |
| GET | `/verification-policies/{policy_id}` | One policy |
| PATCH | `/verification-policies/{policy_id}` | Edit; existing plans keep their snapshot |
| GET | `/scheduling/status` | Model status, scheduler and automation switches, strategies |
| GET | `/scheduling/candidates` | Read-only candidate snapshot (`?policy_id=`, `?application_id=`) |
| POST | `/scheduling/plans` | Generate a DRAFT plan (201) |
| GET | `/scheduling/plans` | Plan history (`?status=`) |
| GET | `/scheduling/plans/{plan_id}` | Plan with configuration snapshot |
| GET | `/scheduling/plans/{plan_id}/items` | Items with inputs and explanations (`?decision=`) |
| POST | `/scheduling/plans/{plan_id}/approve` | Approve and reserve (409 when refused) |
| POST | `/scheduling/plans/{plan_id}/execute` | Start or resume (202) |
| POST | `/scheduling/plans/{plan_id}/cancel` | Cancel (409 from a terminal state) |
| GET | `/scheduling/plans/{plan_id}/report` | Planned versus actual, outcomes, notes |
| GET | `/scheduling/evaluations` | Saved offline evaluation reports, or an empty state |

These follow the verification API's conventions (loopback-only,
single-operator console, no token), because a plan can dispatch nothing a
manual `POST /backups/{id}/verify` could not.

### CLI

```bash
docker compose exec backend python -m app.scheduling.cli status
docker compose exec backend python -m app.scheduling.cli candidates --policy-id VPOL-0001
docker compose exec backend python -m app.scheduling.cli plan --strategy RULE_BASED --budget 1800
docker compose exec backend python -m app.scheduling.cli plans
docker compose exec backend python -m app.scheduling.cli explain --plan-id VP-0001
docker compose exec backend python -m app.scheduling.cli approve --plan-id VP-0001
docker compose exec backend python -m app.scheduling.cli execute --plan-id VP-0001
docker compose exec backend python -m app.scheduling.cli report --plan-id VP-0001
docker compose exec backend python -m app.scheduling.cli cancel --plan-id VP-0001
docker compose exec backend python -m app.scheduling.cli tune --dataset-version v1 --model-id ML-0001
docker compose exec backend python -m app.scheduling.cli evaluate --dataset-version v1 \
    --model-id ML-0001 --split test --evaluation-id eval-v1-test --resampling GROUP_BOOTSTRAP
docker compose exec backend python -m app.scheduling.cli evaluations
```

### Environment

| Variable | Default | Purpose |
|---|---|---|
| `VERIFICATION_SCHEDULER_ENABLED` | `true` | Start the scheduler thread (dispatch and periodic generation) |
| `VERIFICATION_SCHEDULER_POLL_SECONDS` | `15` | Tick interval |
| `SCHEDULING_AUTOMATIC_EXECUTION_ALLOWED` | `false` | Deployment switch for AUTOMATIC mode |
| `SCHEDULING_DEFAULT_COST_SECONDS` | `600` | Conservative default when size is unknown |
| `SCHEDULING_SETUP_OVERHEAD_SECONDS` | `120` | Size-based estimate overhead |
| `SCHEDULING_THROUGHPUT_BYTES_PER_SECOND` | `20000000` | Size-based estimate throughput |
| `SCHEDULING_PER_OBJECT_SECONDS` | `0.25` | Size-based estimate per object |
| `SCHEDULING_MIN_HISTORY_SAMPLES` | `3` | History needed before a median is used |
| `SCHEDULING_HISTORY_WINDOW` | `20` | Newest conclusive runs considered |
| `SCHEDULING_MAX_BUDGET_SECONDS` | `86400` | Ceiling on any budget |
| `SCHEDULING_MAX_TESTS_PER_PLAN` | `50` | Ceiling on any test limit |
| `SCHEDULING_MAX_CANDIDATES` | `500` | Ceiling on any candidate pool |

### Data model (migration `0006`)

`verification_policies`, `verification_plans`, `verification_plan_items`.
Purely additive; no existing table altered; nothing added to `backups`.

## 18a. Phase 7 review changes

- **Online parity in replay.** `EvaluationConfig.feature_availability`
  defaults to `ONLINE_PARITY`: offline replay withholds the
  metadata-mismatch count and deterministic pre-test findings, because the
  live planner does not read manifests. `EXTENDED_OFFLINE` (CLI
  `--feature-availability EXTENDED_OFFLINE`) adds them and its report says the
  results describe an idealised planner.
- **PERIODIC is labelled a proxy offline.** Reports carry
  `strategy_label: "PERIODIC (offline oldest-first proxy)"`: the export has no
  per-backup verification history (each research backup was verified once),
  so replay orders by age.
- **Live-dispatch cost accounting.** Each evaluation row reports *planned*
  metrics (every selection counted as executed) and `dispatch_*` metrics that
  replay the live rule: in selection order, an item starts only if its
  estimate fits the budget left after the observed costs already consumed,
  and a started item always finishes. Overrun rates are reported for both.
- **Exploration heuristic named.** Ranking an unscored candidate as maximally
  uncertain is described everywhere as an exploration heuristic; its stored
  probability and uncertainty stay null.
- **Shared overdue rule.** Every strategy applies the same overdue-untested
  priority; in replay it applies only when `maximum_deferral_hours` is set,
  and then to all strategies equally.
- **Planning time recorded.** Each plan's configuration snapshot carries
  `selection.planning_duration_ms` (discovery, prediction lookup or
  generation, costing and selection) for Experiment 6.
- Every report lists `replay_differences_from_live_scheduling`.

## 19. Known limitations

- **Nothing has executed against a live stack.** Dispatch, the worker
  integration, timing and restart behaviour are covered by tests with real
  Phase 3 code and a test-double verifier client, not by a real restore.
- **No operational model exists**, so every real plan today is a fallback
  plan, and the model-based path has been exercised only with test-only
  registry rows.
- **No scheduling experiment has been run.** No claim is made that the
  proposed method outperforms any baseline.
- **Default weights and cost constants are development defaults.** Size-based
  estimates will be wrong until real verification history accumulates.
- **The online planner does not read manifests**, so metadata-mismatch
  dependency counts and deterministic pre-test findings are unknown online
  and available only in offline replay.
- **Offline replay degenerates some baselines.** Each research backup was
  verified once at snapshot time, so PERIODIC reduces to oldest-first (and is
  labelled as a proxy) and the previous-verification rule cannot fire.
- **Runtime budget is soft.** A running verification is never stopped to
  honour an estimate; overruns are possible and reported.
- **Single scheduler owner.** Like the backup scheduler, it assumes one
  backend replica; there is no leader election.
- **Cancel races are narrow but possible**: a cancel that lands while the
  scheduler is mid-dispatch may let that one dispatch proceed; its outcome is
  still recorded.
- **Sequential only**, matching the single shared recovery environment.
- **One synthetic application** limits any generalisation claim even once
  experiments run.
