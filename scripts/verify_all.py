"""Unified runtime verification: runs verify_phase1-6 in dependency order.

THIS SCRIPT HAS NOT BEEN EXECUTED. Docker Desktop was unavailable while it
was written. It orchestrates the existing per-phase scripts rather than
reimplementing them, and it is meant to be run by the operator once the
stack is up.

Run from the repository root on the Windows host (PowerShell or bash):

    python scripts/verify_all.py                     # core: phases 1, 2, 3, 6 (plan approval only)
    python scripts/verify_all.py --execute-plans      # also execute a fallback plan for real
    python scripts/verify_all.py --include-research   # also phase 4 (needs an existing research run)
    python scripts/verify_all.py --include-ml --allow-model-activation
                                                      # also phase 5 and an ML-ranked phase 6

Safety:

* Core stages create ordinary backups and verifications of the synthetic
  demo application only. Nothing is deleted; existing backup packages are
  never modified.
* Phase 4 exports (and overwrites) only the dataset version named
  ``verify-phase4``. It runs only with ``--include-research``.
* Phase 5 activates a research model. It runs only with both
  ``--include-ml`` and ``--allow-model-activation``.
* No stage trains a model or launches a research run. Those remain explicit
  operator commands (see docs/SETUP_AND_RUN.md).
* A failed critical stage blocks every stage that depends on it.

A JSON summary is written to ``verification-reports/`` (git-ignored).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
REPORT_DIR = ROOT / "verification-reports"
CONTROL_PLANE = os.environ.get("CONTROL_PLANE_BASE_URL", "http://localhost:8000")
DEMO_APP = os.environ.get("DEMO_APP_BASE_URL", "http://localhost:8001")
FRONTEND = os.environ.get("FRONTEND_BASE_URL", "http://localhost:5173")
LINE = re.compile(r"^\[(PASS|FAIL)\]")


@dataclass
class Stage:
    key: str
    title: str
    script: str | None
    args: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    critical: bool = True
    status: str = "PENDING"  # PASSED, FAILED, BLOCKED, SKIPPED, PENDING
    passed_checks: int = 0
    failed_checks: int = 0
    seconds: float | None = None
    detail: str = ""


def preflight(check_compose: bool) -> Stage:
    stage = Stage("preflight", "Prerequisites and service availability", None)
    problems: list[str] = []
    if sys.version_info < (3, 11):
        problems.append(f"Python {sys.version.split()[0]} found; 3.12 is recommended")
    try:
        import httpx
    except ImportError:
        problems.append("httpx is not installed on the host: python -m pip install httpx")
        stage.status, stage.detail = "FAILED", "; ".join(problems)
        return stage

    for name, url in (("control plane", f"{CONTROL_PLANE}/api/v1/health"),
                      ("demo application", f"{DEMO_APP}/health"),
                      ("frontend", FRONTEND)):
        try:
            response = httpx.get(url, timeout=10)
            if response.status_code >= 500:
                problems.append(f"{name} at {url} returned HTTP {response.status_code}")
            else:
                stage.passed_checks += 1
        except httpx.HTTPError as exc:
            problems.append(f"{name} unreachable at {url} ({type(exc).__name__})")
    if check_compose:
        try:
            result = subprocess.run(["docker", "compose", "config", "--quiet"], cwd=ROOT,
                                    capture_output=True, text=True, timeout=60, shell=False)
            if result.returncode == 0:
                stage.passed_checks += 1
            else:
                problems.append("docker compose config failed: " + result.stderr.strip()[:300])
        except (OSError, subprocess.TimeoutExpired) as exc:
            problems.append(f"docker compose config could not run ({type(exc).__name__})")
    stage.failed_checks = len(problems)
    stage.status = "FAILED" if problems else "PASSED"
    stage.detail = "; ".join(problems) or "all services answered"
    return stage


def run_stage(stage: Stage, timeout: int) -> None:
    started = time.monotonic()
    command = [sys.executable, str(SCRIPTS / stage.script), *stage.args]
    print(f"\n=== {stage.title}: {' '.join(command[1:])}", flush=True)
    try:
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                                timeout=timeout, shell=False)
    except subprocess.TimeoutExpired:
        stage.status, stage.detail = "FAILED", f"timed out after {timeout}s"
        stage.seconds = round(time.monotonic() - started, 1)
        return
    output = result.stdout + result.stderr
    print(output, flush=True)
    for line in output.splitlines():
        match = LINE.match(line.strip())
        if match:
            if match.group(1) == "PASS":
                stage.passed_checks += 1
            else:
                stage.failed_checks += 1
    stage.seconds = round(time.monotonic() - started, 1)
    stage.status = "PASSED" if result.returncode == 0 and stage.failed_checks == 0 else "FAILED"
    stage.detail = f"exit code {result.returncode}"


def build_plan(args: argparse.Namespace) -> list[Stage]:
    phase6_core = ["--budget", str(args.budget), "--max-tests", str(args.max_tests),
                   "--timeout", str(args.plan_timeout)]
    if not args.execute_plans:
        phase6_core.append("--no-execute")
    stages = [
        Stage("phase1", "Phase 1: foundation, demo app, registration", "verify_phase1.py",
              depends_on=["preflight"]),
        Stage("phase2", "Phase 2: real backup, manifest, checksums", "verify_phase2.py",
              depends_on=["phase1"]),
        Stage("phase3", "Phase 3: isolated restore and five validation levels", "verify_phase3.py",
              depends_on=["phase2"]),
        Stage("phase6_fallback", "Phase 6: fallback verification plan", "verify_phase6.py",
              phase6_core, depends_on=["phase3"]),
        Stage("phase4", "Phase 4: research dataset export (verify-phase4)", "verify_phase4.py",
              depends_on=["phase3"], critical=False),
        Stage("phase5", "Phase 5: model activation and prediction", "verify_phase5.py",
              depends_on=["phase4"], critical=False),
        Stage("phase6_ml", "Phase 6: ML-ranked verification plan", "verify_phase6.py",
              [*phase6_core, "--expect-model"], depends_on=["phase5"], critical=False),
    ]
    for stage in stages:
        if stage.key == "phase4" and not args.include_research:
            stage.status, stage.detail = "SKIPPED", "not selected (--include-research)"
        if stage.key in ("phase5", "phase6_ml") and not (args.include_ml and args.allow_model_activation):
            stage.status, stage.detail = "SKIPPED", "not selected (--include-ml --allow-model-activation)"
    return stages


def main() -> int:
    parser = argparse.ArgumentParser(description="Run every phase verification in order.")
    parser.add_argument("--execute-plans", action="store_true",
                        help="execute verification plans for real (dispatches restores)")
    parser.add_argument("--include-research", action="store_true",
                        help="run phase 4 (needs a completed research run)")
    parser.add_argument("--include-ml", action="store_true", help="run phase 5 and the ML plan")
    parser.add_argument("--allow-model-activation", action="store_true",
                        help="required with --include-ml: phase 5 activates a research model")
    parser.add_argument("--check-compose", action="store_true",
                        help="also run 'docker compose config --quiet'")
    parser.add_argument("--budget", type=int, default=3600)
    parser.add_argument("--max-tests", type=int, default=2)
    parser.add_argument("--plan-timeout", type=int, default=3600)
    parser.add_argument("--stage-timeout", type=int, default=7200)
    args = parser.parse_args()
    if args.include_ml and not args.allow_model_activation:
        parser.error("--include-ml activates a model; add --allow-model-activation to confirm")

    stages = [preflight(args.check_compose), *build_plan(args)]
    results = {stage.key: stage for stage in stages}
    for stage in stages[1:]:
        if stage.status == "SKIPPED":
            continue
        blockers = [d for d in stage.depends_on
                    if results.get(d) and results[d].status not in ("PASSED",)
                    and not (results[d].status == "SKIPPED" and not results[d].critical)]
        if blockers:
            stage.status = "BLOCKED"
            stage.detail = "blocked by " + ", ".join(f"{b} ({results[b].status})" for b in blockers)
            continue
        run_stage(stage, args.stage_timeout)

    REPORT_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "options": vars(args),
        "stages": [asdict(stage) for stage in stages],
        "totals": {status: sum(1 for s in stages if s.status == status)
                   for status in ("PASSED", "FAILED", "BLOCKED", "SKIPPED", "PENDING")},
        "not_covered_by_scripts": [
            "end-to-end frontend walkthrough (docs/FINAL_CHECKLIST.md item 29)",
            "service restart persistence (item 30): docker compose restart backend, then re-run",
            "research dataset generation, model training and scheduling experiments (operator commands)",
        ],
    }
    path = REPORT_DIR / f"verify_all-{stamp}.json"
    path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    print("\n=== Summary")
    for stage in stages:
        print(f"{stage.status:8} {stage.key:16} {stage.passed_checks:3} pass {stage.failed_checks:3} fail  {stage.detail}")
    print(f"\nWritten to {path}")
    return 0 if all(s.status in ("PASSED", "SKIPPED") for s in stages) else 1


if __name__ == "__main__":
    sys.exit(main())
