# Demonstration guide (major-project review)

A story in four acts: a backup that looks fine is not proof of recovery;
RecoverabilityLab proves recovery in isolation; it learns which backups are
risky; and it spends a limited test budget on them.

> Use only real system state. If a step's prerequisite is missing (for
> example no trained model), use the fallback path in section 5 and say so
> to the reviewers. Never present a fixture model or an illustrative number
> as a result.

## 1. Preparation (the day before)

From the repository root on the host (commands from
[SETUP_AND_RUN.md](SETUP_AND_RUN.md)):

1. `docker compose up --build -d` and wait until `docker compose ps` is healthy.
2. Register `invoice-management` (runbook step 14) and run
   `py -3.12 scripts\verify_all.py` once; resolve anything that fails.
3. Create three or four backups (step 16) and verify one healthy backup
   (step 19) so the verification history and cost estimator have real data.
4. Prepare the missing-file scenario: `py -3.12 scripts\scenarios.py --scenario B`
   and note its verification id.
5. For the extended demo: generate the smoke dataset (or the pilot if time
   allows), export it, train a model, review it, activate it (steps 22-29),
   and run one scheduling evaluation (step 33). Otherwise use section 5.
6. Open the console at <http://localhost:5173>, choose the theme, and check
   the header reads `Control plane: healthy`.

## 2. Short demonstration (about 10 minutes)

| # | Show | Where | Say |
|---|---|---|---|
| 1 | Overview | Overview | Live health of every service and real counts; nothing is sampled. |
| 2 | The protected company | Demo Company App | A synthetic invoice business: customers, orders, real PDF invoices. This is what we protect, not our product. Download one PDF. |
| 3 | The registration | Applications | Only connection references are stored; credentials stay server-side. Run *Test connection*. |
| 4 | Create a backup | Backups → Create backup | Writes pause briefly, the database is dumped, objects are copied with SHA-256, the manifest is written last. Watch the job in Jobs and Logs. |
| 5 | The package | Backups → backup id | Manifest, checksums, object inventory. Verification status is *Untested*: a completed backup is not a proven one. |
| 6 | Verify a healthy backup | Backups → Verify → Recovery Verification | Restored into a separate PostgreSQL and object store on a recovery-only network; all five levels pass. |
| 7 | The missing-file failure | Recovery Verification → scenario B run | Integrity passes, the database restores, yet level 4 fails: an invoice row points to a PDF the backup never captured. |
| 8 | Why checksums are not enough | same page | Every stored byte matches its checksum. Only a check that joins the database to the object store sees the problem. |
| 9 | Budgeted scheduling | Verification Scheduler → Generate plan | Selected and deferred backups, estimated costs inside the budget, a reason for every decision. Without a model the plan says RULE_BASED fallback, not AI. |

## 3. Extended demonstration (about 25 minutes)

Steps 1-8 above, then:

| # | Show | Where | Say |
|---|---|---|---|
| 10 | The research dataset | Research and Datasets | Seeded scenarios with eight fault types; labels come from executed verifications, never from what we expected; splits are grouped by workload. Show the quality report and class balance. |
| 11 | The trained model | Model Management | Logistic regression and random forest against majority and rule baselines; selection on average precision; calibration; held-out test read once. Show the confusion matrix and reliability diagram. |
| 12 | Probability and uncertainty | AI Risk Analysis | Each backup's failure probability and uncertainty side by side with its actual verification status. A prediction is not proof. |
| 13 | An intelligent plan | Verification Scheduler | UNCERTAINTY_AWARE with the active model: risk × criticality, uncertainty, dependency and urgency per estimated second. |
| 14 | Selected versus deferred | Plan detail | Read two explanations. A deferred backup is not a healthy one; it did not fit this window. |
| 15 | Execute | Plan detail → Approve → Execute | One verification at a time through the same worker as step 6. Refresh to watch progress. |
| 16 | Actual outcomes | Plan detail, Recovery Verification | Measured duration against estimate, verdicts, any overrun shown. |
| 17 | Research comparison | Research Evaluation | Only if an evaluation report exists: recall per strategy across budgets, planned and under the live dispatch rule. State the dataset size, group count and whether the result is positive, negative or inconclusive. |

## 4. Points to make throughout

- *Created*, *restorable* and *application recovered* are three different
  claims; the system records them separately.
- `ERROR` means the lab failed and leaves the backup *Inconclusive*; it is
  never reported as a failed backup.
- Fixture-trained models cannot be activated; predictions never change a
  verification status; automatic plan execution is off by default.

## 5. Fallback demonstration (no dataset or no model)

If the research dataset or the model does not exist yet, demonstrate what is
real and say plainly what is pending:

1. Steps 1-9 of the short demonstration, all of which need no model.
2. **AI Risk Analysis** and **Model Management**: show the
   `MODEL_UNAVAILABLE` state and explain that a model is trained only from
   executed outcomes and activated explicitly.
3. **Verification Scheduler**: generate a plan requesting UNCERTAINTY_AWARE;
   point out `requested UNCERTAINTY_AWARE → actual RULE_BASED` and the
   `MODEL_UNAVAILABLE` fallback reason; approve and execute it.
4. **Research and Datasets** and **Research Evaluation**: show the
   prerequisites and the commands that will produce the data, and the
   offline evaluation design (equal pools, estimated costs for selection,
   observed costs and labels only for scoring).
5. Close with [FINAL_CHECKLIST.md](FINAL_CHECKLIST.md): what is implemented,
   what is pending, and how it will be verified.

Do not show charts from the fixture-based tests; they are tests, not results.
