# Final checklist

Last updated 2026-12-15, end of Phase 7.

Three different states are tracked separately and must not be merged:

| State | Meaning |
|---|---|
| **Implemented** | Code, configuration and documentation exist and Docker-independent tests pass. |
| **Runtime-verified** | Observed working against the running Compose stack. |
| **Experimentally validated** | Supported by results on a real research dataset. |

**Today the project is implemented. It is neither runtime-verified nor
experimentally validated.**

## 1. Phase 7 acceptance criteria (implementation)

| Criterion | Status | Evidence |
|---|---|---|
| Integration review completed | Done | [progress.md](progress.md), Phase 7 section |
| Confirmed defects fixed | Done | listed in progress.md, Phase 7 |
| Modern frontend implemented | Done | Tailwind design system, new shell, rebuilt pages |
| Existing functional controls preserved | Done | page-to-endpoint contract test (30 bindings) and all 59 frontend calls matched to backend routes |
| Pages connect to actual APIs | Done | live check against a locally running backend (no Docker) |
| Honest loading and unavailable states | Done | resilience tests with the backend unreachable |
| Research evaluation procedures prepared | Done | `app.scheduling.cli tune/evaluate`, `app.experiments report` |
| Research report templates ready | Done | [RESEARCH_METHODOLOGY.md](RESEARCH_METHODOLOGY.md) |
| Complete setup documentation | Done | [SETUP_AND_RUN.md](SETUP_AND_RUN.md) |
| Connections and credentials documented | Done | [CONNECTIONS.md](CONNECTIONS.md) |
| Troubleshooting complete | Done | [TROUBLESHOOTING.md](TROUBLESHOOTING.md) |
| Unified runtime verification available | Done (not executed) | `scripts/verify_all.py` |
| Demonstration guide | Done | [DEMO_GUIDE.md](DEMO_GUIDE.md) |
| Feasible independent tests pass | Done | [TESTING.md](TESTING.md) |
| Frontend production build passes | Done | `pnpm run build` |
| Limitations documented | Done | [PROJECT_LIMITATIONS.md](PROJECT_LIMITATIONS.md) |

## 2. Availability today

| Item | Available? |
|---|---|
| Research dataset | **No** — none generated |
| Operational research model | **No** — none trained on research data, none active |
| Executed verification plan | **No** |
| Scheduling experiment results | **No** |
| Any container built or run | **No** |

## 3. Phase 7 runtime checklist (all pending)

Run in order. `verify_all.py` automates the items marked *script*; the rest are
manual or operator commands from [SETUP_AND_RUN.md](SETUP_AND_RUN.md). Record
the date and outcome in the last column.

| # | Check | How | Status |
|---|---|---|---|
| 1 | Compose configuration validates | `docker compose config --quiet` (also `verify_all.py --check-compose`) | Pending |
| 2 | Images build | `docker compose build` | Pending |
| 3 | Services healthy | `docker compose ps`; script preflight | Pending |
| 4 | Control plane database initialised at `0006` | `docker compose exec backend alembic current` | Pending |
| 5 | Buckets created | `docker compose logs storage-init` | Pending |
| 6 | Demo application serves seeded orders and PDFs | script (phase 1) | Pending |
| 7 | Application registration persists | script (phase 1) | Pending |
| 8 | Real `pg_dump` backup | script (phase 2) | Pending |
| 9 | Real object backup with SHA-256 | script (phase 2) | Pending |
| 10 | Manifest and checksums match the captured artifacts | script (phase 2) | Pending |
| 11 | `pg_restore` restores the archive into the recovery database | script (phase 3) | Pending |
| 12 | Objects restored into an isolated per-run bucket | script (phase 3) | Pending |
| 13 | All five validation levels execute against restored data | script (phase 3) | Pending |
| 14 | Healthy passes; missing-file fails level 4; corruption fails integrity; lab outage is ERROR/INCONCLUSIVE | `scripts/scenarios.py --scenario A`…`D` | Pending |
| 15 | Credential boundaries (verifier cannot write the repository; no demo credentials in verifier or runner) | commands in [REFERENCE.md §14](REFERENCE.md#14-manual-verification-of-docker-dependent-behaviour) steps 21, 22, 27, 28 | Pending |
| 16 | Research workload isolated from demo data | research profile; REFERENCE.md step 34 | Pending |
| 17 | Real dataset generated (smoke, then pilot) | `research.cli generate` | Pending |
| 18 | Dataset quality acceptable | `research.cli validate` | Pending |
| 19 | Grouped splits valid (no group in two splits) | quality report; script (phase 4) | Pending |
| 20 | Model trains on real data | `app.ml.cli train` | Pending |
| 21 | Calibration fitted; out-of-fold estimate recorded | `app.ml.cli evaluate` | Pending |
| 22 | Uncertainty profile shows error rising with disagreement (or not) | `app.experiments report` §3 | Pending |
| 23 | Explicit activation; fixture model refused | script (phase 5, opt-in) | Pending |
| 24 | Risk prediction for a real backup; status unchanged | script (phase 5) | Pending |
| 25 | Fallback plan executes through the real worker | `verify_all.py --execute-plans` | Pending |
| 26 | ML-ranked plan executes | `verify_all.py --execute-plans --include-ml --allow-model-activation` | Pending |
| 27 | Measured durations, overruns and skips reported correctly | plan report | Pending |
| 28 | Scheduling baselines compared on held-out data | `app.scheduling.cli evaluate --split test` | Pending |
| 29 | End-to-end frontend walkthrough on the live stack | [DEMO_GUIDE.md](DEMO_GUIDE.md) extended demo | Pending |
| 30 | Restart and persistence (interrupted work marked, plans resumable, data intact) | `docker compose restart backend`, re-run checks | Pending |

## 4. First steps when Docker is available

From the repository root on the Windows host:

```powershell
docker version
Copy-Item .env.example .env                 # if not already done; set secrets
docker compose config --quiet
docker compose up --build -d
docker compose ps
py -3.12 -m pip install --user httpx==0.28.1
py -3.12 scripts\verify_all.py --check-compose
```

Then work down section 3 and update this file with dates and outcomes.
