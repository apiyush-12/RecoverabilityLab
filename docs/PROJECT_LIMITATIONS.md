# Project limitations

What RecoverabilityLab does not claim, and why. Kept current at the end of
Phase 7 (2026-12-15).

## Verification status

- **Nothing has run under Docker.** No image has been built and no container
  started. Every runtime behaviour is a property the code is designed to have,
  not one that has been observed. Highest-risk untested assumptions: that the
  scoped SeaweedFS identities are accepted as configured, that `pg_restore`
  restores the Phase 2 archives as the restricted `recovery_restore` role, and
  that the restored application starts under the `SELECT`-only role.
- **No research dataset exists**, so no model has been trained on research
  data, none is active, no ML-ranked plan has run, and no experiment has been
  conducted. There is no research result in this repository.
- The redesigned frontend has been exercised against a locally run backend on
  a scratch SQLite database (control-plane endpoints only), and with the
  backend unreachable. It has not been exercised against the full stack.

## Scope of the prototype

- One synthetic protected application (invoice management) and one synthetic
  research workload. No cross-application generalisation can be claimed.
- Faults come from a fixed catalogue of eight scenario types; real failures
  are more varied. Class balance is set by configuration, not observed.
- The write pause works because the demo application cooperates. It is not an
  atomic snapshot facility for arbitrary applications.
- Full backups only; no incremental backups; retention is recorded but nothing
  is deleted.
- The recovery environment is a long-lived, separately networked stack with a
  generated per-run database and bucket, not a fresh container per run (that
  would require the Docker socket, which is deliberately not mounted).
- One verification runs at a time; plans execute sequentially.
- Level 2 deeply validates PDFs only; level 5 exercises read paths only.
- A `VERIFIED` result describes one backup at one time under one set of checks.

## Machine learning

- Sample sizes achievable on a development machine are small; group count,
  not row count, bounds every split.
- Validation selects and calibrates the model, so its metrics are optimistic;
  the grouped out-of-fold calibration estimate is the independent validation
  figure and the test split the final one.
- Uncertainty is ensemble disagreement, not a confidence interval; its value
  must be shown by Experiment 3.
- Risk thresholds are development defaults until chosen from validation
  evidence.
- Feature importance describes the model, not causation.

## Scheduling

- Default weights and cost constants are development defaults, not tuned.
- The live planner does not read manifests, so metadata-mismatch counts and
  deterministic pre-test findings are unavailable online. Offline replay
  defaults to `ONLINE_PARITY` to match; `EXTENDED_OFFLINE` results describe an
  idealised planner.
- Offline PERIODIC is an oldest-first proxy; the "previous verification
  unsuccessful" rule cannot fire in replay.
- Unscored candidates are ranked as maximally uncertain: an exploration
  heuristic, not a model estimate.
- The execution budget is soft: a running verification is never stopped to
  honour an estimate, so overruns are possible (and reported).
- A cancel arriving during a dispatch may let that one dispatch proceed.
- One scheduler owner per backend; no leader election, so run one replica.

## Security and operations

- No authentication beyond loopback binding; a trusted single-operator lab,
  not a multi-user deployment. Research mutations alone require a token.
- Checksums establish integrity, not authenticity; manifests are not signed;
  the repository bucket is not immutable or off-site storage.
- Credentials have development defaults in `.env.example`; they must be
  replaced on any non-disposable machine.
- Probes of unreachable hosts can take several seconds (observed when running
  the backend outside Docker); inside the Compose network hosts resolve.

## Out of scope (future work)

AWS or other cloud storage integration, production recovery, multi-tenancy,
advanced authentication, additional workload types, Kubernetes, distributed
queues, and parallel verification.
