# Research methodology

This document describes how RecoverabilityLab's research question will be
tested, and provides the results template. **No experiment has been run.**
Every results section below is marked PENDING and must be filled only from
recorded outputs (`python -m app.experiments report`,
`python -m app.scheduling.cli evaluate`). No citation, finding, novelty claim
or accuracy figure appears here, and none should be added without evidence.

## 1. Research problem

Backup systems can create and store backups without establishing that a
recovery point restores a working application. Full restore testing of every
recovery point is expensive. Conventional verification schedules may not
spend a limited testing budget on the recovery points most likely to be
unrecoverable.

## 2. Research questions

- **RQ1.** Can application-level verification (database, objects and their
  cross-references, and the restored application) detect recovery failures
  that artifact checksums do not?
- **RQ2.** Can restore failure be predicted from metadata available before
  restoration better than a majority-class baseline and a deterministic
  metadata-rule baseline?
- **RQ3.** Does model uncertainty (disagreement across group-resampled models)
  carry information about prediction error beyond the predicted probability?
- **RQ4.** Under equal verification budgets, does a scheduler that combines
  predicted risk, uncertainty, application criticality, dependency indicators
  and estimated cost detect more confirmed failures than random, newest-first,
  periodic (proxy), rule-based and risk-only selection?
- **RQ5.** Which components of that scheduler contribute (ablation)?
- **RQ6.** What do backup, restoration, validation, inference and scheduling
  cost on this prototype, across small, medium and large synthetic workloads?

## 3. Proposed contribution (to be tested)

Uncertainty-aware, budget-constrained restore-test selection for multi-service
application backups, evaluated against fair baselines on executed recovery
outcomes. Automated restore testing, backup storage, dependency mapping and
AI-assisted recovery exist individually; novelty must be established by a
prior-art review the authors perform, not asserted here.

## 4. System architecture

See [ARCHITECTURE.md](ARCHITECTURE.md). In brief: a control plane coordinates
backups of a protected application (PostgreSQL plus S3-compatible storage)
into a separate repository; a verification worker restores selected backups
into an isolated recovery environment and runs five validation levels; a
research runner generates labelled scenarios through the same paths; the
control plane trains and serves risk models and schedules verification.

## 5. Dataset generation

[DATASET.md](DATASET.md) is the reference.

- **Unit of observation:** one backup, described as it was before restoration,
  paired with the verdict of its executed verification.
- **Workload groups:** each group regenerates one seeded synthetic workload;
  rows in a group share lineage and are never split apart.
- **Execution strategy:** smoke run (16 scenarios, 6 groups) to check the
  pipeline; pilot (120 scenarios, 30 groups) for initial analysis; a larger
  run only after inspecting the pilot's class balance, workload diversity,
  coverage, expected-versus-actual mismatches and storage use.
- **Sample size:** at least 10 independent groups for grouped analysis. Ten
  groups is a floor for computing intervals, not proof of adequacy.

## 6. Controlled failure scenarios

HEALTHY; UNUSUAL_BUT_HEALTHY (alarming metadata, valid backup);
MISSING_REFERENCED_OBJECT; CORRUPTED_BACKUP_ARTIFACT; TEMPORAL_MISMATCH;
SCHEMA_INCOMPATIBILITY; INVALID_PDF; VERIFICATION_INFRASTRUCTURE_ERROR (a real
lab error, excluded from labels). Faults are injected only into research
copies and research infrastructure.

## 7. Feature engineering

Twenty-four predictors available before restoration (backup measurements and
deltas, history strictly before the snapshot, dependency indicators) plus
three policy columns. Unknown values stay null. Deterministic pre-restore
findings are recorded separately and never used as predictors.

## 8. Ground-truth labelling

PASSED → 0, FAILED (non-infrastructure) → 1. ERROR, INTERRUPTED, incomplete
and contradictory runs are excluded with a recorded reason. Expected outcomes
are assertions about the experiment and never become labels; mismatches are
reported.

## 9. Machine learning methodology

[ML.md](ML.md) is the reference. Group-aware train, validation and test splits;
preprocessing fitted on training rows only; logistic regression and random
forest against majority-class and rule baselines; model selection on
validation average precision (not accuracy); the held-out test split read
exactly once, after selection.

## 10. Probability calibration

Sigmoid or isotonic calibration fitted on the validation split with the base
model frozen. Because validation also selects the model, in-sample
calibration figures are not independent; a **grouped out-of-fold estimate**
(each validation workload group scored by a calibrator fitted on the other
groups) is recorded, and the test split's calibration metrics (Brier score,
log loss, expected calibration error, reliability diagram) are the final
estimate.

## 11. Uncertainty estimation

An ensemble fitted on bootstrap resamples of whole workload groups; the
uncertainty score is member disagreement. It is not a confidence interval.
Its usefulness is a research question (RQ3), not an assumption.

## 12. Scheduling utility

[SCHEDULING.md](SCHEDULING.md) is the reference.

```text
utility  = w_r · p · criticality + w_u · uncertainty + w_d · dependency + w_g · urgency
priority = utility / estimated_cost_seconds
```

All components lie in [0, 1]. A candidate without a prediction is ranked as
maximally uncertain: an exploration heuristic, not a model estimate. Weights
are chosen on validation data only.

## 13. Baseline algorithms

RANDOM (seeded, repeated), NEWEST_FIRST, PERIODIC, RULE_BASED, RISK_ONLY.
Offline, PERIODIC is an **oldest-first proxy** because each research backup
was verified once and the export has no per-backup verification history. All
strategies share one candidate pool, one estimated-cost model, one budget,
one test limit and one overdue rule.

## 14. Experimental design

| Experiment | Question | Inputs | Procedure |
|---|---|---|---|
| 1. Recovery verification | RQ1 | research scenarios and their executed verdicts | outcome counts per scenario type; failure categories; mismatches |
| 2. Model comparison | RQ2 | exported dataset; trained models | validation (selection) and test (read once) metrics for both models and both baselines |
| 3. Uncertainty | RQ3 | the uncertainty error profile; held-out scenario types or profiles if configured | error by uncertainty band; coverage versus error; RISK_ONLY versus risk + uncertainty (Experiment 5) |
| 4. Scheduling comparison | RQ4 | held-out split; model scores; training-split cost estimates | six strategies at budget fractions 0.1, 0.2, 0.3, 0.5; RANDOM over 20 seeds; grouped bootstrap when groups allow |
| 5. Ablation | RQ5 | as Experiment 4 | RISK_ONLY; + uncertainty; + criticality and dependency; + urgency (full) |
| 6. Performance | RQ6 | measured durations | backup, database restore, object restore, validation, total verification, inference and planning times by workload profile |

The central configuration is `backend/app/experiment_configs/default.json`
(dataset version, model id, seeds, groups, weights, candidate pools, budgets,
evaluation options). Software versions are recorded in every report.

**Leakage controls.** Strategies see only label-free candidates; estimated
costs come from the training split; observed costs and labels are used only to
score selections; default feature availability is `ONLINE_PARITY` (what the
live planner can see); the training split cannot be evaluated; the test split
is used once, after weights are fixed on validation.

## 15. Evaluation metrics

- **Classification:** precision, recall, F1, balanced accuracy, confusion
  matrix (at the documented threshold).
- **Ranking:** ROC-AUC, average precision, precision and recall at k.
- **Calibration:** Brier score, log loss, expected calibration error,
  reliability diagram.
- **Scheduling (planned):** selected count, confirmed failures found and
  missed, healthy backups verified, recall within budget, selection precision,
  observed cost, failures per hour, budget utilisation, overrun,
  criticality-weighted recall (separately).
- **Scheduling (live dispatch rule):** the same, after replaying the live rule
  that starts an item only if its estimate fits the budget left after
  observed costs.

Undefined metrics are reported as undefined, never as zero.

## 16. Ablation methodology

Weights are selected with `app.scheduling.cli tune` on the validation split,
then frozen. Each ablation removes one family of terms from the full utility,
keeping cost and the shared overdue rule. Results on the test split are read
once; the scheduler is not modified afterwards in response to them.

## 17. Threats to validity

- **External:** one synthetic application and a fixed fault catalogue; class
  balance is a configuration choice, not a real base rate.
- **Construct:** synthetic faults may be easier or harder to detect than real
  ones; sandbox recovery time is not production RTO.
- **Internal:** few independent workload groups limit statistical power;
  validation is optimistic; replay differs from live scheduling in documented
  ways (PERIODIC proxy, unavailable rules, `ONLINE_PARITY` versus
  `EXTENDED_OFFLINE`).
- **Conclusion:** small samples put many differences inside the noise; report
  intervals and group counts with every comparison.

## 18. Known limitations

[PROJECT_LIMITATIONS.md](PROJECT_LIMITATIONS.md).

---

## Results template

Fill each section only from recorded outputs. Keep the PENDING marker until
then. Report negative and inconclusive results as such.

### R0. Data provenance — PENDING

Dataset version, run ids, scenario counts, included and excluded rows (with
reasons), workload groups per split, class balance per split, model id and
version, configuration digest, software versions, dates.

### R1. Recovery verification (Experiment 1) — PENDING

Table of outcomes per scenario type; failure categories; expected-versus-actual
mismatches and their explanation.

### R2. Model comparison (Experiment 2) — PENDING

Validation and test metrics for logistic regression, random forest, majority
and rule baselines; confusion matrices; reliability diagrams; selection
rationale.

### R3. Uncertainty (Experiment 3) — PENDING

Error rate by uncertainty band; behaviour on held-out scenario types or
profiles; whether uncertainty adds information beyond risk.

### R4. Scheduling comparison (Experiment 4) — PENDING

Planned and live-dispatch recall, precision, failures per hour, utilisation
and overrun per strategy per budget, with intervals where groups allow.

### R5. Ablation (Experiment 5) — PENDING

The four ablation variants at each budget.

### R6. Performance (Experiment 6) — PENDING

Duration summaries by workload profile; inference and planning time. State
that this concerns the controlled prototype only.

### R7. Discussion — PENDING

Answer each research question as supported, not supported, or inconclusive,
with the evidence and its limits.
