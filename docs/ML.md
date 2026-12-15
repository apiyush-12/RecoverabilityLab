# Risk prediction (Phase 5)

This document describes the machine learning pipeline that estimates the
probability a completed backup would fail to restore, using only metadata
available before any restore is attempted.

> **Status.** The pipeline is implemented and tested against synthetic
> fixtures. **No research dataset has been generated, no model has been
> trained on research data, and no operational model has been activated.**
> Every number shown in this document is either a configuration default or
> an illustration of output shape. None of them is a research result.

## Contents

1. [What the model predicts](#what-the-model-predicts)
2. [What a prediction is not](#what-a-prediction-is-not)
3. [Pipeline](#pipeline)
4. [Features and leakage prevention](#features-and-leakage-prevention)
5. [Dataset validation](#dataset-validation)
6. [Preprocessing](#preprocessing)
7. [Models and selection](#models-and-selection)
8. [Calibration](#calibration)
9. [Uncertainty](#uncertainty)
10. [Unfamiliar inputs](#unfamiliar-inputs)
11. [Evaluation](#evaluation)
12. [Explainability](#explainability)
13. [Model registry and activation](#model-registry-and-activation)
14. [Inference](#inference)
15. [API](#api)
16. [Command line](#command-line)
17. [Configuration](#configuration)
18. [Security notes](#security-notes)
19. [Limitations](#limitations)
20. [How the verification scheduler consumes predictions](#how-the-verification-scheduler-consumes-predictions)
21. [Runtime verification still pending](#runtime-verification-still-pending)

## What the model predicts

One number: the probability that a restore of this backup into a clean
isolated environment would fail, estimated from the backup's own metadata
and the workload's prior history, as those stood **before** the restore was
attempted.

The label comes from Phase 4. A sample is labelled 1 when a completed
recovery verification found the backup unrecoverable, and 0 when the
verification restored and validated it. A verification that failed for
infrastructure reasons produces neither label: it is an ERROR, recorded as
inconclusive and excluded from training. That distinction, ERROR against
FAILED, is the same one the rest of the system draws, and it is what keeps
lab breakage out of the training signal.

## What a prediction is not

- **Not a verification.** A prediction never changes a backup's
  `verification_status`. A LOW predicted risk does not mark a backup
  VERIFIED, and nothing in the inference path writes to a backup, a
  verification run or a stored artifact.
- **Not a confidence interval.** The uncertainty score measures how much
  models fitted on resampled workload groups disagree with each other.
  Low disagreement is not evidence that a prediction is correct; models
  trained on similar data agree with each other for reasons that have
  nothing to do with being right.
- **Not causal.** Feature importance describes what the fitted model leans
  on. It does not establish that a feature causes restore failure.
- **Not a reason to skip a restore test.** The only way to know a backup
  restores is to restore it.

## Pipeline

```mermaid
flowchart TD
    A[Phase 4 dataset export<br/>features.csv, outcomes.csv, splits] --> B[Load and validate]
    B -->|invalid| B1[Refuse with a reason<br/>no fallback data]
    B --> C[Build frames from the training split only]
    C --> D[Preprocess<br/>impute + indicator, one-hot, scale]
    D --> E1[Logistic regression]
    D --> E2[Random forest]
    D --> E3[Majority baseline]
    D --> E4[Deterministic rule baseline]
    E1 --> F[Score on validation]
    E2 --> F
    E3 --> F
    E4 --> F
    F --> G[Select by average precision<br/>baselines are not selectable]
    G --> H[Calibrate on validation<br/>base model frozen]
    H --> I[Fit uncertainty ensemble<br/>on resampled training groups]
    I --> J[Explain: coefficients or impurity,<br/>plus permutation on validation]
    J --> K[Read the test split once]
    K --> L[Register as READY<br/>never ACTIVE]
    L --> M{Operator reviews}
    M -->|explicit activation| N[ACTIVE model]
    M -->|fixture origin| O[Refused: cannot be activated]
    N --> P[Inference on completed backups]
    P --> Q[ml_predictions row<br/>backup untouched]
```

## Features and leakage prevention

Predictors come from the Phase 4 allowlist in
`backend/app/research/schema.py`. The matrix is built from
`predictor_names()` and nothing else: a column is included because it is on
the list, not because it happened to be in the file.

The three policy features (`application_criticality`,
`configured_rpo_minutes`, `configured_rto_minutes`) are opt-in. They
describe what a person decided about the workload rather than anything
measured about the backup, so they are left out by default.

The following must never become predictors, and
`app.ml.dataset.assert_feature_columns_clean` raises if any appears:

`backup_id`, `application_id`, `scenario_id`, `workload_group_id`,
`scenario_type`, `fault_type`, `injected_fault`, `fault_severity`,
`expected_outcome`, `actual_outcome`, `restore_failed`,
`verification_status`, `failure_category`, `verification_error_message`,
the current verification's duration, post-restore validation results,
future-looking historical statistics, and dataset split identifiers.

`sample_id` travels with a row as a trace column so a prediction can be
matched back to its source. It is never a feature.

Historical features look only at events strictly before the prediction
timestamp. Where there is no history, the value is a documented null, not
an invented statistic. A blank cell in a CSV loads as `None`, never as `0`:
a missing measurement and a measured zero are different facts.

## Dataset validation

`app.ml.dataset.validate_for_training` refuses, rather than warning, when:

- the dataset was exported under a different feature schema version
- a required file is missing, or `features.csv` is empty
- a feature row has no outcome row, or a label is not 0 or 1
- the training or validation split is missing or empty
- a split references a sample that is not in the dataset
- two splits share a workload group, or a sample appears in both training
  and an evaluation split
- there are fewer than `ML_MIN_TRAINING_ROWS` rows,
  `ML_MIN_TRAINING_GROUPS` workload groups, or `ML_MIN_POSITIVE_ROWS`
  confirmed failures
- the training or validation split contains only one class

It warns, and continues, when the test split is absent, when the class
balance is extreme, when there are fewer than ten workload groups, or when
`deterministic_rules.csv` is missing.

**There is no fallback.** A missing or invalid dataset ends the command.
Nothing is generated to take its place.

## Preprocessing

Fitted on the training partition only. The validation and test splits are
transformed by the fitted preprocessor and never contribute to it.

- **Numeric:** median imputation with `add_indicator=True`, so "this value
  was missing" survives as its own feature. Standardised for logistic
  regression; left on its natural scale for the random forest, which does
  not care.
- **Categorical:** absent values are mapped to an explicit
  `__missing__` category before encoding, then one-hot encoded with
  `handle_unknown="ignore"`. A category never seen in training encodes as
  all zeros rather than raising, and the event is flagged separately at
  inference.
- **Booleans** are treated as categories. A boolean has no meaningful
  scale.

## Models and selection

Four candidates are fitted on every run:

| Candidate | Role | Selectable |
| --- | --- | --- |
| Logistic regression | Interpretable linear baseline, balanced class weights | Yes |
| Random forest | Non-linear comparison, balanced subsample weights | Yes |
| Majority class baseline | What "always predict recoverable" scores | No |
| Deterministic rule baseline | What the Phase 4 manifest and artifact checks alone achieve | No |

Selection is on **average precision** on the validation split. Accuracy is
deliberately absent from the selection metrics: restore failures are the
minority class, so a model that never predicts one can score well on
accuracy while being useless. Ties within 0.01 are broken toward higher
recall of confirmed failures, then toward logistic regression as the
simpler and more inspectable model.

The two baselines are scored and reported but cannot be selected. They
exist so the chosen model has something to have beaten.

**The held-out test split is read exactly once**, at the end of the run,
after selection and calibration are complete. It takes no part in choosing
anything.

## Calibration

The selected model is fitted on the training split, then frozen with
`sklearn.frozen.FrozenEstimator` and wrapped in `CalibratedClassifierCV`
fitted on the **validation** split. Freezing matters: without it the
calibrator would refit the base model on the calibration data.

Sigmoid (Platt) calibration is the default. Isotonic regression is
downgraded to sigmoid below 200 calibration rows, because isotonic is
flexible enough to fit the noise in a small set. The downgrade and its
reason are recorded with the model.

Calibration is skipped, with a stated reason, when it is disabled, when
there are fewer than 20 rows, or when the validation split is single-class.
In each case the uncalibrated model is returned unchanged rather than
replaced by something unreliable.

The before and after Brier scores recorded with the model are measured on
the rows the calibrator was fitted on. They describe the fit; they are not
evidence that calibration improved out-of-sample behaviour, and the stored
metadata says so.

## Uncertainty

An ensemble of `ML_UNCERTAINTY_ENSEMBLE_SIZE` members (default 7) is fitted
on bootstrap resamples of the training split. **Whole workload groups are
resampled, not rows.** Resampling rows would give every member almost the
same lineage data and understate how much the choice of training workloads
matters.

For one prediction the ensemble reports:

- `ensemble_mean`: the mean of the members' probabilities
- `ensemble_std`: their population standard deviation
- `uncertainty_score`: that standard deviation divided by 0.5, clipped to
  [0, 1]. 0.5 is the largest standard deviation two probabilities can have

The calibrated model's probability is what is reported as the prediction.
**The ensemble mean does not replace it.** The ensemble measures spread;
substituting its mean would quietly swap a calibrated estimate for an
uncalibrated average.

Three signals are kept distinct and reported separately:

| Signal | Means |
| --- | --- |
| Disagreement (`uncertainty_score`) | Members fitted on different workloads reached different answers |
| Ambiguity | The probability sits near the decision threshold |
| Unfamiliarity (input quality flags) | This input is unlike the training data |

The ensemble is not fitted at all when fewer than three workload groups are
available, or when fewer than two members can be fitted. The reason is
recorded, and predictions then carry no uncertainty score rather than a
fabricated one.

## Unfamiliar inputs

Recorded with every prediction as `input_quality_flags`:

| Flag | Raised when |
| --- | --- |
| `MANY_MISSING` | More than 40% of predictors are null, so imputed values dominate |
| `NO_HISTORY` | No prior backup or verification history exists for this workload |
| `OUT_OF_RANGE` | A numeric value falls outside the range seen during training |
| `UNSEEN_CATEGORY` | A category value never appeared in the training data |

These are unfamiliarity indicators, not a statistical test for
distribution shift.

## Evaluation

Reported per partition, and `None` wherever a metric is undefined rather
than zero:

- **Classification:** accuracy, precision, recall, F1, balanced accuracy,
  specificity, false positive rate
- **Confusion matrix:** true and false positives and negatives
- **Ranking:** ROC-AUC, average precision, precision@k and recall@k for
  k in {5, 10, 20}
- **Calibration:** Brier score, log loss, expected calibration error, and
  reliability-diagram points

Validation and test metrics are stored and displayed separately. Validation
chose the model and fitted the calibrator, so it is optimistic by
construction. The test split is the honest estimate, and the API says which
is which.

An uncertainty error profile bands predictions by disagreement and reports
the error rate in each band, so the question "are the uncertain predictions
the wrong ones?" can be answered from evidence instead of assumed.

## Explainability

**Global.** Absolute standardised coefficients for logistic regression,
mean decrease in impurity for the random forest. One-hot columns are folded
back onto their source feature, so importance is reported per feature
rather than per encoded level. A model family that exposes nothing
meaningful returns an empty list rather than an invented ranking.

**Permutation importance** is computed on the validation split, scored by
average precision.

**Per prediction**, risk indicators describe this backup's metadata:
observed values for the features the model weighs most, missing history,
values outside the training range, and unseen categories. They are
observations, ordered helpfully. They do not claim causation, and the UI
repeats that.

## Model registry and activation

Artifacts are written to `ML_MODELS_DIR` (the `ml_models` volume) under
`<model-name>-<version>/`:

| File | Contents |
| --- | --- |
| `model.joblib` | Calibrated estimator, base pipeline, feature columns, training distribution |
| `uncertainty_ensemble.joblib` | The fitted ensemble, when one exists |
| `metadata.json` | Identifiers, dataset version and checksum, seed, software versions, artifact checksum |
| `feature_schema.json` | The feature schema the model was trained under |
| `evaluation.json` | The full training report, including the model comparison |
| `model_card.md` | What it predicts, provenance, test performance, limitations |

A newly trained model is registered as **READY**, never ACTIVE. Training a
model does not put it into service.

`activate` refuses unless all four hold:

1. the model's origin is RESEARCH, not FIXTURE
2. its status allows activation
3. its feature schema matches the running build
4. its artifact's SHA-256 still matches what was recorded at training time

At most one model is active. Activating a second archives the first, and a
previously archived model can be reactivated. Nothing activates a model
automatically, however well it scored.

## Inference

On a completed backup:

1. Resolve the active model, or report `MODEL_UNAVAILABLE`
2. Check the feature schema matches, or report `INCOMPATIBLE_SCHEMA`
3. Load and checksum-verify the artifact, caching by model id and checksum
4. Extract features with the Phase 4 extractor, at the current timestamp
5. Build the frame, predict, estimate uncertainty
6. Compute input quality flags and risk indicators
7. Write one `ml_predictions` row and return it

Every failure path produces a status, a reason, and a null probability.

```mermaid
flowchart LR
    A[Completed backup] --> B{ML enabled?}
    B -->|no| Z[MODEL_UNAVAILABLE]
    B -->|yes| C{Active model?}
    C -->|no| Z
    C -->|yes| D{Schema matches?}
    D -->|no| Y[INCOMPATIBLE_SCHEMA]
    D -->|yes| E{Artifact checksum valid?}
    E -->|no| Z
    E -->|yes| F[Extract features]
    F -->|fails| X[INSUFFICIENT_DATA]
    F --> G[Predict + uncertainty]
    G -->|raises| W[ERROR]
    G --> H[AVAILABLE: probability, risk level, flags]
    Z --> R[(ml_predictions<br/>probability = null<br/>risk = UNKNOWN)]
    Y --> R
    X --> R
    W --> R
    H --> R
```

Predictions are appended, never overwritten, so the history of what was
predicted when is preserved.

If a backup workflow ever calls prediction as a side effect, it does so
through `service.predict_for_backup_safely`, which swallows every failure.
A successful backup must never be reported as failed because a model could
not be loaded.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/ml/status` | Availability, active model, thresholds, empty-state message |
| GET | `/api/v1/ml/models` | Registered models |
| GET | `/api/v1/ml/models/compare` | Side by side, ranked by average precision |
| GET | `/api/v1/ml/models/{model_id}` | One model's full detail |
| GET | `/api/v1/ml/models/{model_id}/metrics` | Validation, test, calibration, uncertainty, importance |
| POST | `/api/v1/ml/models/{model_id}/activate` | Make operational. 409 if refused |
| POST | `/api/v1/ml/models/{model_id}/deactivate` | Stand down |
| GET | `/api/v1/ml/predictions` | Recent predictions, filterable |
| POST | `/api/v1/backups/{backup_id}/predict` | Predict for one backup |
| GET | `/api/v1/backups/{backup_id}/predictions` | Latest and history |

**There is no training endpoint.** Training reads a dataset from disk, runs
for minutes, and writes artifacts that execute code when they are later
loaded. That is an operator action, not an HTTP request.

`POST /predict` returns 200 even when no prediction can be made. "We cannot
estimate this, and here is why" is a real answer; the caller should show it
rather than treat it as an error.

## Command line

Run inside the backend container:

```bash
# bash
docker compose exec backend python -m app.ml.cli status
docker compose exec backend python -m app.ml.cli dataset --version v1
docker compose exec backend python -m app.ml.cli train --dataset-version v1
docker compose exec backend python -m app.ml.cli train \
    --config app/ml/configs/default_training.json
docker compose exec backend python -m app.ml.cli models
docker compose exec backend python -m app.ml.cli evaluate --model-id ML-0001
docker compose exec backend python -m app.ml.cli compare
docker compose exec backend python -m app.ml.cli activate --model-id ML-0001
docker compose exec backend python -m app.ml.cli predict --backup-id BK-0001
docker compose exec backend python -m app.ml.cli verify-artifact --model-id ML-0001
```

```powershell
# PowerShell
docker compose exec backend python -m app.ml.cli status
docker compose exec backend python -m app.ml.cli dataset --version v1
docker compose exec backend python -m app.ml.cli train --dataset-version v1
docker compose exec backend python -m app.ml.cli train `
    --config app/ml/configs/default_training.json
docker compose exec backend python -m app.ml.cli models
docker compose exec backend python -m app.ml.cli evaluate --model-id ML-0001
docker compose exec backend python -m app.ml.cli compare
docker compose exec backend python -m app.ml.cli activate --model-id ML-0001
docker compose exec backend python -m app.ml.cli predict --backup-id BK-0001
docker compose exec backend python -m app.ml.cli verify-artifact --model-id ML-0001
```

`train --dry-run` trains and prints the full report without writing
artifacts or registering anything, which is the quickest way to see what a
configuration change does.

## Configuration

`backend/app/ml/configs/default_training.json` is the committed default.
Unknown keys are rejected rather than ignored, so a typo in a configuration
is an error instead of a silently unapplied setting.

Environment variables, all documented in `.env.example`:

| Variable | Default | Meaning |
| --- | --- | --- |
| `ML_ENABLED` | `true` | Whether the inference path runs at all |
| `ML_RISK_THRESHOLD_MEDIUM` | `0.30` | Lower bound of the MEDIUM band |
| `ML_RISK_THRESHOLD_HIGH` | `0.60` | Lower bound of the HIGH band |
| `ML_RISK_THRESHOLD_CRITICAL` | `0.85` | Lower bound of the CRITICAL band |
| `ML_MIN_TRAINING_ROWS` | `40` | Below this, training is refused |
| `ML_MIN_TRAINING_GROUPS` | `6` | Below this, training is refused |
| `ML_MIN_POSITIVE_ROWS` | `8` | Below this, training is refused |
| `ML_UNCERTAINTY_ENSEMBLE_SIZE` | `7` | Ensemble members |
| `ML_MAX_BATCH_SIZE` | `200` | Upper bound on one batch request |

The model directory is fixed at `/var/lib/recoverabilitylab/models` in
`compose.yaml` rather than being configurable from the environment, because
it is also the boundary the artifact loader enforces.

The risk thresholds are development defaults. The API reports them as
`provisional: true`, and the UI says so, until they are chosen from
validation evidence.

## Security notes

- **Joblib executes code on load.** The loader reads only from
  `ML_MODELS_DIR`, resolves the path and verifies it is still inside that
  directory, and re-checks the SHA-256 recorded at training time before
  reading a byte. A tampered artifact is refused, not loaded and then
  questioned.
- **No arbitrary paths.** No API endpoint, request body or query parameter
  accepts a path. A model is addressed by its registered identifier. Model
  names and versions are pattern-checked, not sanitised, so a traversal
  attempt is rejected outright rather than rewritten into something that
  looks acceptable.
- **No model upload.** The only way an artifact enters the registry is
  through this project's own training pipeline.
- **Fixture models cannot be activated.** `is_research_data` flows from the
  dataset to the model's origin, and activation refuses FIXTURE.
- **No credentials in artifacts or responses.** Artifacts carry a model,
  its feature columns and its training distribution. Model responses carry
  no filesystem path.
- **Predictions change nothing.** No column was added to `backups`;
  migration `0005` is purely additive and creates only the two new tables.

## Limitations

- Trained on synthetic workloads from one demonstration application, so the
  distribution is narrower than any real estate.
- Faults come from the fixed Phase 4 catalogue, so the failure modes are
  the ones that catalogue produces.
- Workload groups are the unit of independence. With few groups, both the
  evaluation and the uncertainty estimate are coarse.
- Risk bands are development defaults.
- The uncertainty score measures disagreement between models fitted on
  resampled groups, and nothing more.
- Sample sizes achievable on a development machine are small, so
  differences between models will often be within noise. The comparison
  table reports the numbers; it does not claim significance.

## Calibration boundary (Phase 7 review)

The validation split both selects the model and fits the calibrator, so the
calibrator's "calibrated" figures are in-sample and are labelled
`calibrated_in_sample: true`. Phase 7 adds `calibration.cross_fitted`: each
validation workload group is scored by a calibrator fitted on the other
groups (base model frozen, up to five folds, at least three groups), giving an
independent validation-side estimate of Brier score, log loss and expected
calibration error. The deployed calibrator is unchanged and still fitted on
the whole validation split. The test split is still read once, after
selection, and its calibration metrics remain the final estimate. When there
are too few groups or a fold is single-class, `cross_fitted` is null; nothing
is substituted. Models trained before Phase 7 have no such field.

## How the verification scheduler consumes predictions

Phase 6 is the first consumer of predictions other than a person reading the
UI. It uses the inference service as-is and never trains, retrains or
activates a model. [SCHEDULING.md](SCHEDULING.md) has the full detail.

| Prediction field | How the scheduler uses it |
| --- | --- |
| `failure_probability` (calibrated) | The risk term: `p * criticality` (UNCERTAINTY_AWARE), or `p` alone (RISK_ONLY), divided by estimated cost. Never the ensemble mean. |
| `uncertainty_score` | The uncertainty term, UNCERTAINTY_AWARE only. When absent, treated as maximal (1.0) and flagged. |
| `input_quality_flags` | `UNSEEN_CATEGORY`, `NUMERIC_OUT_OF_TRAINING_RANGE` or `MANY_MISSING_FEATURES` raise effective uncertainty to at least 0.5 and add an `UNFAMILIAR_INPUT` explanation, explicitly not evidence of failure. |
| `model_id`, `model_version`, `feature_schema_version` | Every prediction a plan uses comes from the one active model, under the build's schema. Predictions from any other model are ignored, so one plan never mixes models. |
| `predicted_at` | Freshness: a stored prediction older than the policy's `prediction_max_age_minutes` is not used; a new one is generated through `predict_backup(..., model=<active>)`. |
| `prediction_status` | Kept on the plan item when not `AVAILABLE`. A null probability is never replaced by a number. |

Model eligibility for scheduling is stricter than for display: the active
model must have origin `RESEARCH` (a `FIXTURE` model is refused even if it
somehow were active) and a matching feature schema. Otherwise the plan falls
back to a non-ML strategy, records `MODEL_UNAVAILABLE` and the reason, and
stores no probabilities. If a model is active but no eligible candidate can be
scored, the plan records `NO_PREDICTIONS_AVAILABLE` and falls back too.

The scheduler writes plan rows; the inference service writes its own
prediction rows. Neither writes a backup's verification status.

For offline evaluation, `app.scheduling.evaluation.score_with_model` scores a
dataset's held-out rows with a registered model's artifact using the same
bundle, frame builder and input-quality flags as live inference, and refuses
a model trained on a different dataset version.

## Runtime verification still pending

Docker Desktop was unavailable while Phase 5 was written. The following
have **not** been executed:

- any Docker command, including building the backend image with
  scikit-learn, pandas, numpy, joblib and scipy installed
- generating a research dataset
- training any model on research data
- activating an operational model
- predicting against a real backup through the running API
- `scripts/verify_phase5.py`

What **has** been executed, on the development machine without Docker:

- the full backend test suite, including the Phase 5 tests
- Alembic upgrade, `check`, downgrade to `0004` and re-upgrade through
  `0005`
- the frontend type check and production build
- the full training pipeline end to end on a synthetic fixture dataset,
  which is how the pipeline's behaviour is known to work at all

See [TESTING.md](TESTING.md) for what each of those covers.
